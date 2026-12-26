#!/usr/bin/env python3
"""
FSD Advisor Directory pipeline  (https://www.financialservicedirectory.com/united-states)

Stages
  1. discover : collect every profile URL (robots.txt/sitemap first, then a polite crawl
                of state/category/paginated pages as fallback)
  2. extract  : visit each profile once, parse the 14 required fields, validate, dedupe
  3. export   : write rows into the 'FSD directory' sheet of the submission workbook

Rules honoured (from the task brief)
  - one row per profile_url, no duplicates
  - address split at source (street / city / state / country / zip)
  - nothing guessed: a missing field stays blank
  - only the 14 listed fields
  - rate limited; on 403/429/CAPTCHA/login wall it STOPS and logs a blocker (no bypass)
  - resumable: state lives in ./fsd_state/ (queue, done list, rows.jsonl, blockers.log)

Usage
  pip install requests beautifulsoup4 lxml openpyxl
  python fsd_scraper.py discover
  python fsd_scraper.py extract            # resumable, Ctrl+C safe
  python fsd_scraper.py export --template Submission_File_Jay.xlsx --out Submission_File_Jay_filled.xlsx
  python fsd_scraper.py all --template Submission_File_Jay.xlsx

If the real site's profile URLs are not under /profile/, pass --profile-pattern.
If the site is JS-rendered, add --browser (needs: pip install playwright && playwright install chromium).
"""
import argparse, json, random, re, sys, time, unicodedata
from pathlib import Path
from urllib.parse import urljoin, urlparse, urldefrag
from urllib import robotparser

import requests
from bs4 import BeautifulSoup

BASE = "https://www.financialservicedirectory.com"
START = BASE + "/united-states"
SCRAPED_BY = "Jay Sompura"
UA = "Mozilla/5.0 (compatible; FSD-intern-research-bot; contact: Jay Sompura)"
DELAY = (1.5, 3.0)              # seconds between requests (polite)
STATE_DIR = Path("fsd_state")
SHEET = "FSD directory"
HEADERS = ["profile url", "firm", "position", "street_address", "city", "state", "country",
           "zip", "phone", "website", "facebook", "linkedin", "pdf_profile_link", "scraped by"]
FIELDS = ["profile_url", "firm", "position", "street_address", "city", "state", "country",
          "zip", "phone", "website", "facebook", "linkedin", "pdf_profile_link", "scraped_by"]

US_STATES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "district of columbia": "DC",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA",
    "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
    "puerto rico": "PR", "guam": "GU", "virgin islands": "VI",
}
STATE_CODES = set(US_STATES.values())


class Blocked(Exception):
    """Site refused automated access. Log as blocker; do NOT try to defeat it."""


# ----------------------------------------------------------------------------- fetching
class Fetcher:
    def __init__(self, use_browser=False, delay=DELAY):
        self.delay, self.use_browser, self._last = delay, use_browser, 0.0
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
        self.pw = self.page = None
        self.rp = self._load_robots()

    def _load_robots(self):
        """Fetch robots.txt with OUR user-agent via requests and parse the text.
        (urllib's RobotFileParser.read() uses its own default UA; if the server answers that
        with 401/403 it silently sets disallow_all=True, which gave a false 'robots disallows'.)"""
        try:
            r = self.s.get(BASE + "/robots.txt", timeout=30)
        except requests.RequestException as e:
            print(f"[robots] could not fetch robots.txt ({e}); continuing cautiously")
            return None
        # evidence for the documentation: exactly what this client was served
        STATE_DIR.mkdir(exist_ok=True)
        (STATE_DIR / "robots_seen.txt").write_text(
            f"status={r.status_code} server={r.headers.get('server')} "
            f"content-type={r.headers.get('content-type')} len={len(r.text)}\n"
            f"user-agent-sent={UA}\n----\n{r.text[:4000]}\n")
        if r.status_code == 200:
            rp = robotparser.RobotFileParser()
            rp.parse(r.text.splitlines())
            return rp
        if r.status_code in (401, 403, 429):
            raise Blocked(f"HTTP {r.status_code} fetching robots.txt - the server is refusing "
                          f"this client/IP at HTTP level (not a robots.txt rule)")
        return None          # 404 etc.: no robots.txt = no restrictions

    def allowed(self, url):
        return True if self.rp is None else self.rp.can_fetch(UA, url)

    def _sleep(self):
        wait = self._last + random.uniform(*self.delay) - time.time()
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()

    def get(self, url, tries=3):
        if not self.allowed(url):
            raise Blocked(f"robots.txt disallows {url} for this user-agent")
        for attempt in range(tries):
            self._sleep()
            try:
                html = self._browser_get(url) if self.use_browser else self._http_get(url)
            except requests.RequestException as e:
                time.sleep(5 * (attempt + 1)); last = e; continue
            return html
        raise RuntimeError(f"failed {url}: {last}")

    def _http_get(self, url):
        r = self.s.get(url, timeout=30)
        if r.status_code in (401, 403, 429):
            raise Blocked(f"HTTP {r.status_code} on {url}")
        if r.status_code == 404:
            return ""
        r.raise_for_status()
        self._check_wall(r.text, url)
        return r.text

    def _browser_get(self, url):
        if self.page is None:
            from playwright.sync_api import sync_playwright
            self.pw = sync_playwright().start()
            self.page = self.pw.chromium.launch(headless=True).new_page(user_agent=UA)
        resp = self.page.goto(url, wait_until="networkidle", timeout=45000)
        if resp and resp.status in (401, 403, 429):
            raise Blocked(f"HTTP {resp.status} on {url}")
        html = self.page.content()
        self._check_wall(html, url)
        return html

    @staticmethod
    def _check_wall(html, url):
        low = html[:6000].lower()
        if any(k in low for k in ("captcha", "are you a robot", "verify you are human",
                                  "cf-challenge", "access denied")):
            raise Blocked(f"CAPTCHA / bot wall on {url}")


# ----------------------------------------------------------------------------- discovery
def same_site(u):
    return urlparse(u).netloc.replace("www.", "") == urlparse(BASE).netloc.replace("www.", "")


def discover(f, profile_re, deadline=None):
    """Returns (sorted profile URLs, complete: bool). State is saved so a later run resumes."""
    STATE_DIR.mkdir(exist_ok=True)
    qfile, sfile = STATE_DIR / "profile_urls.txt", STATE_DIR / "discover_state.json"
    profiles = set(qfile.read_text().split()) if qfile.exists() else set()
    st = json.loads(sfile.read_text()) if sfile.exists() else {}
    if st.get("done"):
        print(f"[discover] already complete: {len(profiles)} profile URLs")
        return sorted(profiles), True
    visited = set(st.get("visited", []))
    frontier = list(st.get("frontier", [START]))
    queued = set(frontier) | visited

    def save(done=False):
        qfile.write_text("\n".join(sorted(profiles)))
        sfile.write_text(json.dumps({"visited": sorted(visited), "frontier": frontier,
                                     "sitemap_done": st.get("sitemap_done", False), "done": done}))

    def push(u):
        if u not in queued:
            queued.add(u); frontier.append(u)

    try:
        # (a) sitemap(s) - skipped silently if the site has none
        if not st.get("sitemap_done"):
            sm = list(f.rp.site_maps()) if (f.rp and f.rp.site_maps()) else [BASE + "/sitemap.xml"]
            seen, stack = set(), list(sm)
            while stack:
                u = stack.pop()
                if u in seen: continue
                seen.add(u)
                xml = f.get(u)
                for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml):
                    if loc.endswith(".xml") or "sitemap" in loc.lower().split("/")[-1]:
                        stack.append(loc)
                    elif profile_re.search(loc):
                        profiles.add(loc)
            st["sitemap_done"] = True
            print(f"[discover] sitemap profile URLs: {len(profiles)}")

        # (b) crawl state/category/pagination pages (sitemap may be incomplete)
        while frontier:
            if deadline and time.time() > deadline:
                save(); print(f"[discover] time budget reached; saved ({len(visited)} pages, "
                              f"{len(profiles)} profiles, {len(frontier)} queued)")
                return sorted(profiles), False
            url = frontier.pop(0)
            if url in visited: continue
            visited.add(url)
            html = f.get(url)
            if not html: continue
            soup = BeautifulSoup(html, "lxml")
            for a in soup.find_all("a", href=True):
                link = urldefrag(urljoin(url, a["href"]))[0]
                if not same_site(link): continue
                if profile_re.search(link):
                    profiles.add(link)
                elif "/united-states" in link:
                    push(link)                  # state / city / category / ?page=N
            nxt = soup.find("link", rel="next")
            if nxt and nxt.get("href"):
                push(urljoin(url, nxt["href"]))
            if len(visited) % 25 == 0:
                save()
                print(f"[discover] pages={len(visited)} queue={len(frontier)} profiles={len(profiles)}")
    except BaseException:
        save(); raise
    save(done=True)
    print(f"[discover] done: {len(visited)} listing pages, {len(profiles)} unique profile URLs")
    return sorted(profiles), True


# ----------------------------------------------------------------------------- cleaning
def clean(s):
    if s is None: return ""
    s = unicodedata.normalize("NFKC", str(s))
    s = re.sub(r"[\x00-\x1f\x7f​-‏﻿]", " ", s)
    return re.sub(r"\s+", " ", s).strip(" ,;|")


def norm_state(s):
    s = clean(s)
    if not s: return ""
    if s.upper() in STATE_CODES: return s.upper()
    return US_STATES.get(s.lower(), s)           # unknown region: keep as listed


def norm_country(s):
    s = clean(s)
    return "United States" if s.upper().replace(".", "") in ("US", "USA", "UNITED STATES",
                                                             "UNITED STATES OF AMERICA") else s


def strip_trailing(street, city, state, zip_, country):
    """Street line only: remove city/state/zip/country if they were glued onto it."""
    out = street
    for tail in (country, zip_, state, city):
        if tail:
            out = re.sub(rf"[,\s]*\b{re.escape(tail)}\b\s*$", "", out, flags=re.I)
    return out.strip(" ,")


ADDR_TAIL = re.compile(r"^(?P<street>.*?),\s*(?P<city>[^,]+?),\s*(?P<state>[A-Za-z .]{2,})\s+"
                       r"(?P<zip>\d{5}(?:-\d{4})?)(?:,?\s*(?P<country>[A-Za-z .]+))?$")


def split_address_text(text):
    """Fallback only when the page exposes one address block (no structured parts)."""
    m = ADDR_TAIL.match(clean(text))
    return {k: (v or "") for k, v in m.groupdict().items()} if m else {}


SOCIAL_HOSTS = ("facebook.com", "linkedin.com", "twitter.com", "x.com", "instagram.com",
                "youtube.com", "tiktok.com")


def is_social(u):
    host = urlparse(u).netloc.lower().replace("www.", "")
    return any(host == h or host.endswith("." + h) for h in SOCIAL_HOSTS)


# ----------------------------------------------------------------------------- parsing
def jsonld_blocks(soup):
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop()
            if isinstance(d, dict):
                if "@graph" in d: stack.extend(d["@graph"])
                yield d


def parse_profile(html, url):
    soup = BeautifulSoup(html, "lxml")
    r = dict.fromkeys(FIELDS, "")
    r["profile_url"], r["scraped_by"] = url, SCRAPED_BY
    ld = next((d for d in jsonld_blocks(soup)
               if d.get("address") or str(d.get("@type", "")).lower() in
               ("localbusiness", "organization", "financialservice", "professionalservice")), {})

    # firm
    r["firm"] = clean(ld.get("name")) or clean((soup.find("h1") or {}).get_text(" ") if soup.find("h1") else "")

    # address: structured first (JSON-LD, then schema.org microdata), text block last
    addr = ld.get("address") if isinstance(ld.get("address"), dict) else {}
    if not addr:
        node = soup.find(attrs={"itemprop": "address"})
        if node:
            g = lambda p: clean((node.find(attrs={"itemprop": p}) or {}).get_text(" ")) if node.find(attrs={"itemprop": p}) else ""
            addr = {"streetAddress": g("streetAddress"), "addressLocality": g("addressLocality"),
                    "addressRegion": g("addressRegion"), "postalCode": g("postalCode"),
                    "addressCountry": g("addressCountry")}
    if addr:
        c = addr.get("addressCountry")
        c = c.get("name") if isinstance(c, dict) else c
        r.update(street_address=clean(addr.get("streetAddress")), city=clean(addr.get("addressLocality")),
                 state=norm_state(addr.get("addressRegion")), zip=clean(addr.get("postalCode")),
                 country=norm_country(c))
    else:
        node = soup.find("address")
        if node:
            parts = split_address_text(node.get_text(", "))
            if parts:
                r.update(street_address=clean(parts["street"]), city=clean(parts["city"]),
                         state=norm_state(parts["state"]), zip=parts["zip"],
                         country=norm_country(parts["country"]))
    r["street_address"] = strip_trailing(r["street_address"], r["city"], r["state"], r["zip"], r["country"])

    # phone (keep page formatting)
    tel = soup.find("a", href=re.compile(r"^tel:", re.I))
    r["phone"] = clean(ld.get("telephone")) or (clean(tel.get_text()) if tel else "")

    # links
    own_host = urlparse(BASE).netloc.replace("www.", "")
    for a in soup.find_all("a", href=True):
        h = a["href"].strip()
        if not h.lower().startswith("http"):
            h = urljoin(url, h)
        low = h.lower()
        if "facebook.com" in low and not r["facebook"]:
            r["facebook"] = h
        elif "linkedin.com" in low and not r["linkedin"]:
            r["linkedin"] = h
        elif urlparse(low).path.endswith(".pdf") and not r["pdf_profile_link"]:
            r["pdf_profile_link"] = h
        elif not r["website"] and low.startswith("http") and own_host not in urlparse(low).netloc \
                and not is_social(low):
            hint = a.get_text(" ") + " " + " ".join(a.get("class", [])) + " " + (a.get("title") or "")
            if re.search(r"website|visit|www|homepage|web site", hint, re.I):
                r["website"] = h
    if not r["website"] and isinstance(ld.get("url"), str) and own_host not in ld["url"]:
        r["website"] = ld["url"]

    # position: only when the profile labels it; otherwise blank (never guess)
    pos = soup.find(attrs={"itemprop": "jobTitle"}) or soup.find(class_=re.compile(r"\b(position|job-?title|role)\b", re.I))
    r["position"] = clean(pos.get_text(" ")) if pos else ""
    return r


def validate(r):
    """Returns (ok, reasons). Row is skipped + logged when not ok."""
    bad = []
    if not r["profile_url"].startswith(BASE + "/"):
        bad.append("profile_url not on FSD")
    if not r["firm"]: bad.append("no firm name")
    if r["website"] and not re.match(r"^https?://[^\s]+\.[^\s]+$", r["website"]): bad.append("bad website")
    if r["website"] and re.fullmatch(r"[\d\s()+.\-]{7,}", r["website"]): bad.append("phone in website")
    if r["facebook"] and "facebook.com" not in r["facebook"].lower(): bad.append("bad facebook")
    if r["linkedin"] and "linkedin.com" not in r["linkedin"].lower(): bad.append("bad linkedin")
    if r["pdf_profile_link"] and not urlparse(r["pdf_profile_link"]).path.lower().endswith(".pdf"):
        bad.append("pdf link is not a file")
    if r["street_address"] and (r["street_address"].endswith("...") or r["street_address"].endswith("…")):
        bad.append("truncated address")
    if r["zip"] and not re.fullmatch(r"[A-Za-z0-9 \-]{3,10}", r["zip"]): bad.append("odd zip")
    if r["city"] and r["city"].lower() in r["street_address"].lower().split(",")[-1:]: bad.append("city repeated in street")
    if re.search(r"[�]", "".join(r.values())): bad.append("odd characters")
    return (not bad), bad


# ----------------------------------------------------------------------------- extract
def extract(f, urls, deadline=None):
    """Returns True when every URL has been processed."""
    STATE_DIR.mkdir(exist_ok=True)
    rows_f, done_f, log_f = STATE_DIR / "rows.jsonl", STATE_DIR / "done.txt", STATE_DIR / "skipped.log"
    done = set(done_f.read_text().split()) if done_f.exists() else set()
    have = {json.loads(l)["profile_url"] for l in rows_f.open()} if rows_f.exists() else set()
    todo = [u for u in urls if u not in done]
    print(f"[extract] {len(todo)} to do, {len(done)} already done")
    for i, u in enumerate(todo, 1):
        if deadline and time.time() > deadline:
            print(f"[extract] time budget reached at {i-1}/{len(todo)}; progress saved")
            return False
        try:
            html = f.get(u)
        except Blocked as e:
            print(f"[BLOCKER] {e}\nStopping. Log it in the documentation and raise it - not bypassing.")
            raise
        row = parse_profile(html, u) if html else None
        if row:
            ok, why = validate(row)
            if ok and u not in have:
                rows_f.open("a").write(json.dumps(row, ensure_ascii=False) + "\n"); have.add(u)
            elif not ok:
                log_f.open("a").write(f"{u}\t{'; '.join(why)}\n")
        else:
            log_f.open("a").write(f"{u}\tempty/404\n")
        done_f.open("a").write(u + "\n")
        if i % 50 == 0: print(f"[extract] {i}/{len(todo)}  rows={len(have)}")
    print(f"[extract] finished, rows={len(have)}")
    return True


# ----------------------------------------------------------------------------- export
def export(template, out):
    from openpyxl import load_workbook
    rows_f = STATE_DIR / "rows.jsonl"
    rows, seen = [], set()
    for line in rows_f.open():
        d = json.loads(line)
        if d["profile_url"] in seen: continue
        seen.add(d["profile_url"]); rows.append(d)
    wb = load_workbook(template)
    ws = wb[SHEET]
    hdr = [c.value for c in ws[2]][:len(HEADERS)]
    assert hdr == HEADERS, f"template headers differ from expected:\n{hdr}\n{HEADERS}"
    for r_i, d in enumerate(rows, start=3):
        for c_i, k in enumerate(FIELDS, start=1):
            cell = ws.cell(row=r_i, column=c_i)
            cell.value = d[k] or None                 # blank, never a placeholder
            if k in ("zip", "phone"): cell.number_format = "@"   # keep leading zeros
    wb.save(out)
    print(f"[export] {len(rows)} rows -> {out}")


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["discover", "extract", "export", "all"])
    ap.add_argument("--profile-pattern", default=r"/profile/")
    ap.add_argument("--browser", action="store_true")
    ap.add_argument("--template", default="Submission_File_Jay.xlsx")
    ap.add_argument("--out", default="Submission_File_Jay_filled.xlsx")
    ap.add_argument("--max-minutes", type=float, default=0, help="stop gracefully after N minutes (CI)")
    a = ap.parse_args()
    deadline = time.time() + a.max_minutes * 60 if a.max_minutes else None
    pat = re.compile(a.profile_pattern)
    STATE_DIR.mkdir(exist_ok=True)
    try:
        f = Fetcher(use_browser=a.browser)
        complete = True
        if a.stage in ("discover", "all"):
            urls, complete = discover(f, pat, deadline)
        if a.stage in ("extract", "all") and complete:
            if a.stage == "extract":
                urls = (STATE_DIR / "profile_urls.txt").read_text().split()
            if extract(f, urls, deadline):
                (STATE_DIR / "DONE").write_text(time.ctime())
        if a.stage in ("export", "all") and (STATE_DIR / "rows.jsonl").exists():
            export(a.template, a.out)
    except Blocked as e:
        (STATE_DIR / "blockers.log").open("a").write(f"{time.ctime()}  {e}\n")
        (STATE_DIR / "BLOCKED").write_text(str(e))
        sys.exit(f"[BLOCKER] {e}")


if __name__ == "__main__":
    main()
