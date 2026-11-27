# CMI Collateral event check

This project fact-checks every dated event in the CMI market-report collaterals: launches, approvals, acquisitions, partnerships, announcements and so on. It checks all three database formats. Wrong sentences are corrected and written into a copy of the database. Only the sentence text changes; no HTML tag, attribute or line break is touched.

| Format | Table | Collaterals |
|---|---|---|
| Format 1 | `cmi_reports` (`summary` column) | 1,836 |
| Format 2 | `cmi_reportsummery` (every text column) | 1,241 |
| Format 3 | `cmi_report_dynamic` (every text column) | 3,177 (3,178 rows; rid 8799 appears twice) |

## Results of the full run (November 2026)

- **Sentences scanned:** every sentence with a year in every column, 154,860 in all.
- **Events checked:** 49,626 events in 6,129 collaterals. The other 125 collaterals have no dated event.
- **Verdicts:**

  | Verdict | Events |
  |---|---|
  | CORRECT | 24,463 |
  | WRONG DATE | 7,671 |
  | WRONG DETAILS | 9,129 |
  | NOT FOUND | 8,361 |
  | PENDING | 2 |

- **Replaced:** 16,883 sentences in 5,237 collaterals, written into schema `corrected_all`. That is all 7,671 wrong-date events, 8,798 wrong-details events and 414 not-found events where a correct version was verified.
- **Verified:** the independent check (`verify_corrected_db.py`) found **0 problems**:
  - tags and line breaks are identical;
  - only the listed sentences differ;
  - every unreplaced sentence is unchanged;
  - all three SQL files reload exactly into the database.

## Quick start

```bat
rem 0. one-time setup (Coherent-Quadrant is not needed)
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m patchright install chromium
copy .env.example .env
rem    then fill in .env

rem 1. load the source tables into PostgreSQL database "collaterals" (see docs/PIPELINE.md section 2)
rem 2. export them and build the pipeline input
psql -d collaterals -f runall\all.sql
python runall\build_input.py

rem 3. check every event (resumable; 20 browsers on slots 81-100)
runall\run_events.bat run --browsers 20 --slot-start 81

rem 4. corrected database, independent verification, PDF of the changes
rem PGPASSWORD is read from .env (copy .env.example)
python runall\build_corrected_db.py
python runall\verify_corrected_db.py
python runall\changes_pdf.py runall\corrected_sql\changes.md runall\corrected_sql\changes.pdf runall\events\event_check.json
```

[docs/PIPELINE.md](docs/PIPELINE.md) is the full guide. It covers how events are found, how the Google AI Mode searches are made and batched, the verdict rules, VPN handling, stop and resume, the corrected-database build and verification, and the problems hit along the way with their fixes.

[docs/GOOGLE_AI_MODE_SETUP.md](docs/GOOGLE_AI_MODE_SETUP.md) explains how Google AI Mode is used through the bundled client `runall/google_ai_mode.py`, where its settings come from (this repo's `.env`, then Coherent-Quadrant's if present), and the CAPTCHA solver extension in `extensions/captcha-raptor/`. Copy [.env.example](.env.example) to `.env` to configure a PC.

[vpn/README.md](vpn/README.md) covers the Proton VPN guard that switches servers when Google blocks the browsers, including the low-load server choice.

[docs/GOOGLE_AI_MODE_AND_FACTCHECK.md](docs/GOOGLE_AI_MODE_AND_FACTCHECK.md) explains the browser client, CAPTCHA handling and the earlier claim fact-check.

## What is not in this repository

This repository is public, so the report data is kept on the local machine and not committed. That covers the database exports, `Collaterals_Format-*.csv`, `events/` results, `corrected_sql/` (SQL files, `changes.md`, `changes.pdf`), the HTML reports and the logs. The `.gitignore` is a whitelist: only code and docs can be added.

The DB password is never stored in code. Put `PGPASSWORD` in your local `.env`, or put it in `%APPDATA%\postgresql\pgpass.conf`.
