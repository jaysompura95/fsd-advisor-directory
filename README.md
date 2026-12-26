# FSD Advisor Directory pipeline

`fsd_scraper.py` collects listings from financialservicedirectory.com/united-states into the
`FSD directory` sheet of `Submission_File_Jay.xlsx` (14 fields, no duplicates, split address,
blank when not listed). Rate limited, respects robots.txt, stops (does not bypass) on 403 / 429 / CAPTCHA.

Runs on GitHub Actions (`.github/workflows/scrape.yml`): each run works for up to ~5h20m, commits
progress to `fsd_state/`, and starts the next run until `fsd_state/DONE` exists.

- Output: `Submission_File_Jay_filled.xlsx`
- Progress: `fsd_state/rows.jsonl`, `done.txt`, `skipped.log`, `last_run.log`
- Blockers: `fsd_state/blockers.log` / `BLOCKED`
