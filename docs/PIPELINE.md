# Event check pipeline: full guide

This guide records how the collateral event check was built and run end to end: how to run it, how searches are made, how events are found, how the corrected database is built and verified, and what went wrong along the way.

All commands assume Windows, run from `C:\Users\aman.kumar\Desktop\CMI`.

---

## 1. Requirements

| What | Where / note |
|---|---|
| PostgreSQL 18 | `C:\Program Files\PostgreSQL\18\bin`, database `collaterals`, user `postgres` |
| Python with patchright | This repo's `.venv` (`pip install -r requirements.txt`, then `python -m patchright install chromium`). `run_events.bat` falls back to the Coherent-Quadrant venv when there is none. |
| Google AI Mode client | `runall/google_ai_mode.py`, a copy of Coherent-Quadrant's client (browser, CAPTCHA solver, block handling). The source-filter lists are in `config/`. Coherent-Quadrant itself is optional. |
| Browser profiles | `AI_MODE_DATA\ai_mode_batch_NN_chromium`, one per slot (default `Coherent-Quadrant\data` when it exists, else this repo's `data\`). This pipeline uses **slots 81–100**. Never copy another person's profile folders: they hold Google sign-in cookies. |
| Proton VPN + guard | The guard lives in **distributor-intelligence** (`scripts/vpn_guard.py`, `scripts/vpn_switch.py`). See section 7. |
| Settings | This repo's `.env` (copy `.env.example`), then Coherent-Quadrant's `.env` for any `GOOGLE_AI_MODE_*` not set. See `docs/GOOGLE_AI_MODE_SETUP.md`. `.env` is never committed. |
| CAPTCHA solver | `extensions/captcha-raptor` (loaded through `GOOGLE_AI_MODE_EXTENSIONS`) |
| DB password | `PGPASSWORD` in `.env`, the environment, or `%APPDATA%\postgresql\pgpass.conf`. It is not stored in any script. |

---

## 2. Source data → PostgreSQL → pipeline input

1. **Load the exports.** The source exports are INSERT-only SQL files. `db/prepare_tables.py <export.sql> ...` writes `db/<table>.sql`:
   - DROP + CREATE TABLE, with every column as TEXT;
   - a `row_no serial` column that keeps the export order;
   - the original INSERTs.

   Load each file with `psql -d collaterals -f db\<table>.sql`. `db/load_db.bat` + `db/prepare_sql.py` are the older loader for the first `format1/2/3_reports` exports.
2. **Export for the pipeline.** Run `psql -d collaterals -f runall\all.sql`, which writes `runall\raw_f1.csv`, `raw_f2.csv` and `raw_f3.csv`. `cmi_report_dynamic` is exported with `DISTINCT ON (rid)`, so the duplicated rid 8799 is checked once.
3. **Build the input.** Run `python runall\build_input.py` to write `runall\Collaterals_Format-1/2/3.csv`.
   - Format 1 uses only `summary`. Formats 2 and 3 use every non-null text column.
   - Format 1 has no ID column, so its key is `F1-R<row_no>`. Format 2 is keyed `F2-<nid>` and Format 3 `F3-<rid>`.
   - The market name of Formats 2 and 3 is read from the report's own opening text.

`build_collaterals_html.py` holds the section layout of the three formats: which column is which section. `event_check.py` also scans any text column that is **not** mapped, so a new column is never silently skipped.

---

## 3. How events are found (`event_check.py`, extract step)

For every collateral, every section and column is turned into plain text. HTML positions are kept so a sentence can later be put back into the HTML. The text is split into sentences, and **one rule**, `classify()`, decides each sentence. The extract step, the coverage audit and the self-test all use that same rule, so they cannot drift apart.

1. **Find a checkable date.** `DATE_RX` matches:
   - `Month D, YYYY` and `D Month YYYY`;
   - `Month YYYY`;
   - quarters, halves and `early / mid / late YYYY`;
   - a bare `YYYY`.

   A bare year is ignored when it is part of a range or forecast: "2026-2033", "by 2033", "from 2021 to 2025".
2. **Skip what is not an event:**
   - **Skipped sections:** segmentation, report scope, sources, stakeholders. A news-style sentence inside a skipped section ("In August 2025, KSB SE introduced …") is still checked.
   - **Short text:** under 30 characters (headings, table cells).
   - **No event and no name:** no event word and no named company or body.
   - **Estimates:** forecasts and market-share estimates (`_ESTIMATE`), unless a strong event verb and a name are present.
3. **Event or vague.** An event needs a **named** company, organisation, product or country: one capitalised word that is not filler, a region, a month or the market's own name. A dated sentence without one is listed as *too vague to check* and is not searched.
4. **Record each event** with:
   - its ID (a hash of the collateral and sentence), field and section;
   - the parsed dates;
   - a **masked** copy ("In [DATE1], Merck announced …");
   - the masked previous sentence of the same paragraph, as context.

`run_events.bat extract --reports F2-203` lists the events of one collateral without any search.

**Self-test.** Every run starts with `selftest()`, 18 rule cases. If any fails, the run stops before sending a single query (exit 3).

**Coverage audit.** Every run ends with `coverage()`, which writes `events/coverage.md`. It lists every sentence with a year in every column of every collateral, with what happened to it. A sentence with a date, a name and an event word that was *not* checked is a **POSSIBLE MISS**, and the run exits with code 2.

Final run results:
- 154,860 dated sentences in 6,254 collaterals;
- 49,670 checked;
- 5 possible misses, all known non-events: "E-Plan 2026", the Nutriad list, "Vision 2030", and a "(2025)" heading.

Exit code 2 from that run is therefore expected.

---

## 4. How the searches are made (Google AI Mode)

Each search is one Google AI Mode question with a system instruction. The answer must be compact JSON, `{"results":[{"n":1,...}]}`, so numbered items map back to events. See `docs/GOOGLE_AI_MODE_AND_FACTCHECK.md` for the browser, CAPTCHA and block handling.

- **Packing.** `pack()` puts several items into one search, up to a maximum per search. The whole question must fit the URL budget: 6,800 characters, URL-encoded.
- **Browsers.** `dispatch()` writes `events/jobs_N.json` for N browsers. Each browser is a `worker` subprocess on its own slot (81, 82, …), started 10 seconds apart.
  - Every answer is saved to `events/out_N.json` as it arrives.
  - When the browsers finish, `merge_leftovers()` merges the answers into `events/results.json`.
  - A run therefore never loses answers, and a re-run asks only for what is missing.
- **Internet drops.** A worker waits for the connection (up to 30 minutes) instead of skipping the job.

### Stages of `run`

| Stage | What is asked | Batching |
|---|---|---|
| 1. Blind search (`BLIND_SYS`) | The date is **hidden** ([DATE1]); AI Mode is asked **when** the event happened, with a source and URL. Hiding the date stops it simply agreeing with the report. | Up to 4 events per search, one market per search; the market name is in the header so the right company or product is found. |
| 2. Compare (local, no search) | Year, then month, then day (±2 days). Quarters and "early/mid/late" count as month ranges. A *related* date of the same event (announced vs completed) also counts as a match. | n/a |
| 3. Second check (`CONFIRM_SYS`) | Every mismatch, not-found or bad-source date is asked again, showing the report date and the proposed date: `report / proposed / other / not_found`. | Up to 4 per search, one market per search |
| 4. Source links (`LINK_SYS`) | The exact page URL for every cited source (publisher, title, date). | **12 per search, mixing markets** (the market is in brackets on each line). A homepage-only answer is asked again in **4 per search, one market**, in pass 2 of the same run. |
| 5. Rewrites (`REWRITE_SYS`) | "To be replaced by": a minimal correct rewrite of a WRONG DETAILS sentence, or of a NOT FOUND sentence where the check said what differs. Same structure, wording, tone and date style; only the wrong parts change. An empty rewrite is asked once more. | **3 per search, mixing markets** |
| 6. Link test (`check_links`) | Every URL is opened. Open pages are kept, robots-refusing pages are kept, and dead links are replaced. | Local |
| 7. Report | `events/event_check.html / .csv / .json`, then `build_collaterals_html.py --events` writes `Collaterals_Event_Check.html` and one HTML + CSV per collateral in `events/collaterals/`. | n/a |
| 8. Coverage | Section 3 | n/a |

**Batch sizes and why.**
- Grouping sources by market gave only about 2.8 sources per search, because most markets cite 2–3 sources. Mixing markets at 12 per search is about 4× fewer searches.
- At 12 per search, about 21% of answers were homepage-only, against about 4% at 6 per market. Those are re-asked 4 at a time, which gives 94–98% real pages.
- Rewrites grouped by market averaged 1.9 per search. Mixing markets at 3 per search cut the searches from 5,177 to 3,296.

All prompts tell AI Mode to use primary sources (company press releases, regulators such as FDA, EMA, NMPA, PMDA and CDSCO, filings, reputable news), **never market-research publishers**, and never to guess.

### Verdicts (`final()`)

Each date of an event gets its own verdict. The event takes the worst one, in this order: WRONG DATE > WRONG DETAILS > NOT FOUND > NEEDS REVIEW > PENDING > CORRECT.

- **CORRECT:** the blind date matches, or the second check says the report is right.
- **WRONG DATE:** both checks agree on the same other date. The corrected sentence swaps **only the date**, in the report's own style (`restyle()`): "In March 2021," becomes "In <Month Year>,", and a year-only date stays year-only.
- **WRONG DETAILS:** the date is right, but the company, product, regulator, action or country differs (found = partly, or `differs` is set). It gets a rewrite.
- **NOT FOUND:** no source describes the event. It is left unchanged unless the check said what differs and a rewrite was verified.
- **PENDING:** the second check had no answer, so it is asked again on the next run.

---

## 5. Running, stopping, resuming

```bat
rem all collaterals, 20 browsers on slots 81-100 (background, logged)
cmd /s /c '""C:\Users\aman.kumar\Desktop\CMI\runall\run_events.bat" run --browsers 20 --slot-start 81 > "C:\Users\aman.kumar\Desktop\CMI\runall\runNN.log" 2>&1"'

rem one collateral
runall\run_events.bat run --reports F2-203

rem rebuild the reports from saved answers (no searches)
runall\run_events.bat report

rem coverage audit only
runall\run_events.bat coverage
```

Watch the progress in `runall\runNN.log` (stage lines start with `[events]`) and `runall\events\browser_N.log` (one `saved …` line per answer).

**To stop:** end the `event_check.py` processes and the Chromium windows of slots 81–100. Every answer already received is on disk in `out_N.json`.

**To resume:** run the same command again, with any number of browsers. The run merges the leftover `out_N.json` files first and only asks what has no answer yet. During this project the run was stopped and resumed many times, with 10, 20 and 25 browsers.

---

## 6. Corrected database and SQL files

```bat
set PGPASSWORD=...
"%PY%" runall\build_corrected_db.py      -> schema corrected_all + runall\corrected_sql\*
"%PY%" runall\verify_corrected_db.py     -> independent check, "PROBLEMS: 0" expected
```

### `build_corrected_db.py`

1. **Read the source rows** from the database (public schema) as JSON through a byte-safe `psql`. Rows are keyed `F1-R<row_no>`, `F2-<nid>` and `F3-<rid>`.
2. **Patch the HTML** for every event with a "To be replaced by" sentence (`replace_by`). Only the differing words change and every tag stays where it was.
   - It proves, for every changed field, that the HTML tags are identical and the visible text equals the original with only the listed sentences swapped. A whitespace-only difference next to a tag is allowed and listed. Anything else stops the build.
3. **Create schema `corrected_all`** as an in-database copy of the three tables, so untouched values are bit-for-bit identical. It then applies the changes with UPDATEs, sending each value base64-encoded, in batches of 300.
   - **Duplicate rows** (F3-8799, row_no 2512 and 2520) get the same fix when their field is identical.
4. **Write the outputs:**
   - `corrected_sql/Format-{1,2,3}-reports_corrected_all.sql`: `INSERT INTO public.<table> (...) VALUES ...`, 10 rows per INSERT. Values containing CR, LF, tab or backslash are written as `E'...\r\n...'`, so the file imports byte-for-byte with psql or pgAdmin.
   - `corrected_sql/changes.md`: every was/now sentence.

### `verify_corrected_db.py`

This script is independent: it does not reuse the build's patch code. It checks:

1. Every row of every table is present exactly once, matched on all never-edited columns.
2. Every unchanged column and row is byte-identical.
3. In every changed field:
   - the HTML tags and attributes are the same, in the same order;
   - the counts of `\r` and `\n` are the same;
   - the visible text equals the original with only the listed sentences swapped. Entities are decoded until stable, since one source holds `&amp;amp`.
4. Every new sentence is present and every wrong sentence is gone. Every unreplaced sentence (CORRECT / NOT FOUND) is still there unchanged.
5. Each SQL file is reloaded into a temporary schema, in chunks of 200 statements, and compared with `corrected_all` using EXCEPT ALL in both directions.

Last result:
- **PROBLEMS: 0**;
- 16,886 replacements checked;
- 32,741 unreplaced sentences unchanged, plus 2 that sit inside a replaced sentence;
- all three SQL files are identical to the database.

### `changes_pdf.py`

`changes.md` becomes `changes.pdf`: a summary page, then one block per collateral headed **Format · ID · market name**, with each sentence's field, verdict, *was* (red) and *now* (green).

```bat
python runall\changes_pdf.py runall\corrected_sql\changes.md runall\corrected_sql\changes.pdf runall\events\event_check.json
```

It needs `reportlab`, and it uses Arial with Arial Unicode as fallback, so ₹ and NOₓ print correctly.

---

## 7. VPN (Proton) and Google blocks

Google blocks a machine that sends many searches. The workers log every block (sign-in, verify, CAPTCHA, no answer) to `distributor-intelligence\data\vpn\blocks.log`.

The guard scripts are copied in [`vpn/`](../vpn/README.md): the Coherent-Quadrant version and the distributor-intelligence version that ran this pipeline.

**One guard for the whole PC** is `distributor-intelligence\scripts\vpn_guard.py`, launched with:

```
conhost.exe --headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\Users\aman.kumar\distributor-intelligence\logs\run_vpn_guard.ps1
```

1. It scores the blocks of the last 10 minutes: sign-in 3, verify 2, no answer 1, CAPTCHA 0.5.
2. At a score of 30, if the last switch was at least 15 minutes ago, it pauses the pipelines with a PAUSE file. All browsers close.
3. It switches the server, checks the new IP, and resumes.

**Low-load server choice** was added to `vpn_switch.py` during this project. A backup of the earlier version is `vpn_switch.py.bak_20261125_lowload`.
- Server load is read from the Proton app's own cache, `%LOCALAPPDATA%\Proton\Proton VPN\Storage\Servers.*.bin`, a protobuf file. Inside each record, field 3 is the server, with:
  - 5 = entry country;
  - 6 = exit country;
  - 12 = status (1 = online);
  - 14 = features (Secure Core and Tor are skipped);
  - 15 = load %.
- `_low_load_country()` picks the country with the lowest average load among 45 countries. It skips:
  - the current country;
  - countries already tried in this switch;
  - countries used in the last `REUSE_HOURS` (2), taken from the state file and the `SWITCHED:` lines in the log.
- Each choice is logged as "lowest-load choice: …". The first two choices after the change were South Africa at 16% and Slovenia at 17%.

Restart the guard only when no PAUSE file exists, and only one guard may run.

---

## 8. Problems hit and how they were fixed

| Problem | Fix |
|---|---|
| Launching the background run with `cmd /c "\"...\""` failed ("'\' is not recognized") | `cmd /s /c '""...bat" args > "log" 2>&1"'` |
| Only about 2.8 sources and 1.9 rewrites per search (grouped by market) | Mix markets, with the market in brackets on each line (section 4) |
| Homepage-only links went up to 21% at 12 per search | Re-ask them 4 per search, one market, in pass 2 |
| Empty or unanswered rewrites after the main run (812 empty, about 760 unanswered) | A follow-up run re-asks them. Left at the end: 392 empty after two tries and about 205 never answered. Those sentences stay unchanged. |
| **CR/LF corruption on Windows.** Text-mode pipes turn `\n` into `\r\n`, psql's text-mode stdin turns `\r\n` into `\n`, and pg_dump output also gets `\r\n`. This doubled 73 CRs in the DB, and the SQL files lost every CR. | Bytes in and out of psql; values sent base64-encoded (`convert_from(decode('..','base64'),'UTF8')`); SQL files written by the script with `E''` literals; source rows read from the DB as JSON |
| "Server closed the connection" on one huge transaction (106 MB) | UPDATEs in batches of 300 plus a `row_no` index; SQL reloads in chunks of 200 statements |
| Duplicate rid 8799 in `cmi_report_dynamic`: the second copy was not corrected | The same fix is applied to the duplicate row when its field is identical; otherwise the build stops |
| F3-1943 "J. Crew" vs "J.Crew": a space inside an `<a>` tag | A whitespace-only difference next to a tag is accepted and listed; the tag is not moved |
| A tag inside a sentence (`Therapeutics<b>-a</b>`) gave verifier false alarms | Compare the visible text with whitespace removed |
| `&amp;amp` in F1-R1260 decoded to different depths | Decode entities until stable (`unesc`) |
| F1-R547 has "January 32, 2023" in the source | Only the month and year are checked |

---

## 9. Files

| File | Purpose |
|---|---|
| `runall/event_check.py` | Event extraction, searches, verdicts, rewrites, links, reports, coverage, self-test |
| `runall/google_ai_mode.py`, `config/*.txt` | Google AI Mode client and the source-filter lists (copied from Coherent-Quadrant) |
| `runall/run_events.bat` | Runs `event_check.py` with this repo's `.venv` (or the Coherent-Quadrant venv); after `run` it builds the per-collateral HTML |
| `runall/factcheck_collaterals.py` | Shared helpers (text map, sentences, report loading, AI Mode env) and the earlier claim fact-check |
| `runall/build_collaterals_html.py` + `collaterals_template.html` | Section layout of the three formats; HTML viewers (`--events` for the event pages) |
| `runall/build_input.py`, `runall/all.sql` | DB export → `Collaterals_Format-*.csv` |
| `runall/build_corrected_db.py` | Schema `corrected_all`, corrected SQL files, `changes.md` |
| `runall/verify_corrected_db.py` | Independent verification of the corrected DB and SQL files |
| `runall/changes_pdf.py` | `changes.md` → `changes.pdf` with market names |
| `db/prepare_tables.py`, `db/prepare_sql.py`, `db/load_db.bat` | Load the source exports into PostgreSQL |

Outputs, kept locally and not in git:
- `runall/events/`: `results.json`, `event_check.html/.csv/.json`, `coverage.md`, and `collaterals/` with 6,129 HTML + CSV pages and `index.html`;
- `runall/Collaterals_Event_Check.html`;
- `runall/corrected_sql/`;
- the logs: `runNN.log`, `build_db.log`, `verify_db.log`.
