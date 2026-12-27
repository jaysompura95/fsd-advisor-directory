<div align="center">

# FSD Advisor Directory Pipeline

**A polite, resumable web-data pipeline for the US financial-advisor directory, with built-in guardrails.**

![Status](https://img.shields.io/badge/status-INCOMPLETE%20(blocked)-orange)
![Python](https://img.shields.io/badge/python-3.12-blue)
![Runs on](https://img.shields.io/badge/runs%20on-GitHub%20Actions%20%7C%20Colab%20%7C%20local-lightgrey)

</div>

---

## 👋 About me

Hi, I'm **Jay Sompura**, a B.Sc. Data Science student at Uttaranchal University, Dehradun (graduating 2027), aiming for data analyst and data engineering roles.

- **Toolkit:** Python · Pandas · NumPy · SQL · Power BI · Tableau · Excel · Scikit-learn
- **Experience:** data analytics and data engineering internships, plus Forage job simulations (BCG X, Quantium, Deloitte)
- **Projects:** F1 race analytics dashboard, hackathon builds, data-quality work. See my other repos.
- **GitHub:** [@jaysompura95](https://github.com/jaysompura95)

---

## 📌 The task

Build a clean, filterable Excel dataset of every advisor firm in the US directory at
`financialservicedirectory.com/united-states`, then a dashboard on top of it.

| Part | Deliverable | Status |
|---|---|---|
| 1 | Scrape the full directory into the `FSD directory` sheet (14 fields) + process documentation | ⛔ **Blocked** (see below) |
| 2 | Interactive dashboard (location + digital-presence filters, KPIs, advisor table) | 🛠 Built ([`dashboard/index.html`](dashboard/index.html)); load the Part 1 workbook into it. Needs real data from Part 1 |

---

## ⚙️ How the pipeline works

```
 discover ──▶ extract ──▶ validate ──▶ dedupe ──▶ export
 (profile     (visit each   (skip &      (1 row per   (fill the
  URLs via     profile,      log odd      profile_url) submission
  sitemap +    parse 14      rows)                     workbook)
  pagination)  fields)
```

**Design rules (from the brief), all implemented**

- ✅ One row per `profile_url`, with no duplicates
- ✅ Address split at source: street / city / state / country / zip in separate columns
- ✅ Nothing guessed: a missing field stays a blank cell
- ✅ Only the 14 required fields, headers checked against the template before writing
- ✅ Zip stored as text, so leading zeros survive (`02108`)
- ✅ Validation before saving: phone-in-website, bad social links, truncated addresses, odd characters
- ✅ Rate limited (1.5–3 s between requests) and **robots.txt-aware**
- ✅ **Stops, never bypasses**, on 403 / 429 / CAPTCHA / robots.txt disallow
- ✅ Resumable: progress is saved to `fsd_state/` and picked up on the next run

---

## 🚧 Blocker (why Part 1 is incomplete)

The site's `robots.txt` allows only named search and social bots (Googlebot, Bing, Yahoo, Twitterbot…) and ends with:

```
User-agent: *
Disallow: /
```

So generic automated access, including `/api/`, is disallowed. The pipeline checked this before its first request and stopped, as the task rules require.

**Evidence in this repo**

| File | What it shows |
|---|---|
| [`fsd_state/robots_seen.txt`](fsd_state/robots_seen.txt) | The exact robots.txt served to the GitHub runner (HTTP 200) |
| [`fsd_state/blockers.log`](fsd_state/blockers.log) | Timestamped blocker entries |
| [`fsd_state/last_run.log`](fsd_state/last_run.log) | Last run output |

**What was done about it**

1. Built and tested the pipeline against a local mock site (pagination, duplicates, 3 address formats, leading-zero zips, missing socials, CAPTCHA page, resume after stop).
2. Ran it from Google Colab and from GitHub Actions. Same result: blocked by robots.txt.
3. Did **not** spoof a search-engine user-agent or crawl disallowed paths.
4. Raised the blocker with the supervisor, asking for an approved route (official export/API, another source, or limited manual collection).

**A script bug, found and fixed:** while diagnosing the block I found that Python's robots parser treats an HTTP 403 on the robots.txt fetch as "disallow everything", which can report a block that isn't in the file. The script now fetches robots.txt with its own user-agent, parses the text and saves the raw response. The later GitHub Actions run used the fixed script, got HTTP 200 and the `Disallow: /` rule above, so the block is the site's real rule.

---

## ✅ Completion status

**Status: INCOMPLETE**

| Pending item | Owner |
|---|---|
| Decision on an approved data route (official export / API / alternative source) | Supervisor |
| Full scrape and fill `FSD directory` sheet | Me, once route approved |
| Process documentation with final screenshots | Me |
| Part 2 dashboard | Me, after Part 1 data |

---

## ▶️ Run it

**Local / Colab**
```bash
pip install -r requirements.txt
python fsd_scraper.py discover
python fsd_scraper.py extract
python fsd_scraper.py export --template Submission_File_Jay.xlsx --out Submission_File_Jay_filled.xlsx
# or everything:  python fsd_scraper.py all --template Submission_File_Jay.xlsx
```
Options: `--profile-pattern` (if profile URLs aren't under `/profile/`), `--browser` (JS-rendered pages, needs Playwright), `--max-minutes N` (stop gracefully).

**GitHub Actions**: `Actions → FSD scrape → Run workflow`. Each run works up to ~5 h 20 m, commits progress, and chains the next run (max 5) until `fsd_state/DONE` exists. It stops by itself if `fsd_state/BLOCKED` appears.

---

## 🗂 Repo map

```
fsd_scraper.py                  pipeline (discover / extract / export)
Submission_File_Jay.xlsx        submission template ("FSD directory" sheet)
requirements.txt                dependencies
.github/workflows/scrape.yml    time-boxed, self-continuing CI run
fsd_state/                      progress, logs, blocker evidence
```

---

## 🔭 Next: Part 2 dashboard (planned)

Filters for Country · State · City · ZIP and Website / LinkedIn / Facebook availability, live KPIs (total, filtered, unique states / cities / ZIPs, coverage counts) and a sortable advisor table, all driven only by the final Part 1 workbook.

---

<sub>Only use this pipeline on sources whose rules permit it. The pipeline respects robots.txt by design.</sub>
