#!/usr/bin/env python3
"""Fact-check the Collaterals_Format-*.csv market reports through Google AI Mode.

Follows GOOGLE_AI_MODE_AND_FACTCHECK.md (sections 3-5), adapted from chart
companies to market-report collaterals. It reuses the Coherent-Quadrant AI Mode
client (browser, CAPTCHA solver, block handling, shared IP pause) unchanged.

Steps
  check    Local consistency checks, no Google: CAGR maths, headline figures vs
           meta description and scope table, stale forecast years, encoding damage.
  claims   List the specific, checkable sentences that 'run' would send.
  run      Send those sentences to AI Mode, 5 per query, over N browsers.
           Every answer is saved as it arrives; a re-run only asks what is missing.
  review   Rebuild factcheck/factcheck_review.json and factcheck/findings.md
           from the saved answers (no queries).
  apply    Write corrected copies of the CSVs to corrected/ (originals untouched).

Market-size / CAGR / share figures are the publisher's own estimates, so they are
never sent to AI Mode (no source can confirm them); 'check' tests them for
internal consistency instead.

Usage (run/worker need the Coherent-Quadrant venv, which has patchright):
  set PY=C:\\Users\\aman.kumar\\Coherent-Quadrant\\.venv\\Scripts\\python.exe
  %PY% factcheck_collaterals.py check
  %PY% factcheck_collaterals.py claims --reports F3-6
  %PY% factcheck_collaterals.py run --reports F3-6 --browsers 1 --max-batches 1   (smoke test)
  %PY% factcheck_collaterals.py run --browsers 3
  %PY% factcheck_collaterals.py apply
"""
from __future__ import annotations

import argparse
import csv
import difflib
import glob
import html as htmllib
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _dotenv(path: Path, keys: str) -> None:
    """Set the KEY=value lines of a .env file whose key matches `keys`, unless already set."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(rf"\s*({keys})\s*=\s*(.*?)\s*(?:\s#.*)?$", line)
        if m and m.group(1) not in os.environ:
            os.environ[m.group(1)] = m.group(2).strip().strip('"').strip("'")


# this repo's own .env first (see .env.example); it is never committed
_dotenv(HERE.parent / ".env", r"CQ_ROOT|AI_MODE_DATA|VPN_DIR|GOOGLE_AI_MODE_\w+")
CQ_ROOT = Path(os.getenv("CQ_ROOT", r"C:\Users\aman.kumar\Coherent-Quadrant"))
# The Google AI Mode client is runall/google_ai_mode.py (a copy of Coherent-Quadrant's), so Coherent-Quadrant
# is optional. Browser profiles (Google cookies) live in AI_MODE_DATA: Coherent-Quadrant\data when it exists
# (the profiles used so far), else this repo's data\ folder.
AI_MODE_DATA = Path(os.getenv("AI_MODE_DATA") or (CQ_ROOT / "data" if (CQ_ROOT / "data").is_dir()
                                                  else HERE.parent / "data"))
CONFIG = HERE.parent / "config" if (HERE.parent / "config").is_dir() else CQ_ROOT / "config"
WORK = HERE / "factcheck"
CORRECTED = HERE / "corrected"
BATCH = 5
URL_BUDGET = 7000          # google_ai_mode.MAX_URL_CHARS is 7800; keep headroom
SOURCE = "Collaterals fact-check (Google AI Mode)"

csv.field_size_limit(10**9)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(HERE))
import build_collaterals_html as bch  # noqa: E402  (section layout of the 3 formats)

CLAIM_SYS = (
    "You are a fact-checker auditing a published market research report. For EACH numbered claim, check it "
    "against published sources (company sites, press releases, regulator announcements such as FDA/EMA, "
    "filings, government or WHO statistics, reputable news). Do not use other market research publishers as "
    "a source. verdict = correct (a source states it) | incorrect (a source contradicts a fact: date, number, "
    "name, product, approval, company, or the event belongs to another company) | unverified (no source "
    "states that detail). For incorrect, give corrected = the same sentence with only the wrong detail fixed; "
    "for unverified, name the unconfirmed detail in note. source = the publisher and date of the source you "
    "checked. Never guess. Compact JSON only: "
    '{"results":[{"n":1,"verdict":"correct|incorrect|unverified","corrected":"","note":"","source":""}]}')

# ---------------------------------------------------------------- loading ----

def load_reports() -> list[dict]:
    out = []
    for f in sorted(glob.glob(str(HERE / "Collaterals_Format-*.csv"))):
        n = int(re.search(r"Format-(\d+)", f).group(1))
        fn = bch.formatter(n)
        with open(f, encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                r = fn(row, f)
                r["key"] = f"F{n}-{r['id']}"
                r["raw"] = row
                out.append(r)
    return out


def pick(reports: list[dict], spec: str) -> list[dict]:
    if not spec:
        return reports
    want = {s.strip().upper() for s in spec.split(",") if s.strip()}
    got = [r for r in reports if r["key"].upper() in want or r["id"] in want]
    missing = want - {r["key"].upper() for r in got} - {r["id"] for r in got}
    if missing:
        sys.exit(f"unknown report(s): {sorted(missing)}  (use keys like F3-6, F2-203)")
    return got


# ------------------------------------------------- HTML text with offsets ----
_TOKEN = re.compile(r"<[^>]*>|&#?\w+;|[^<&]+|&", re.S)
_BLOCK = re.compile(r"^</?(p|li|ul|ol|br|div|tr|td|th|h\d|table|tbody|thead)\b", re.I)


def text_map(h: str) -> tuple[str, list[tuple[int, int]]]:
    """Visible text of an HTML field with whitespace collapsed, plus, for every
    text character, the (start, end) span of the HTML that produced it. Block
    tags become a newline, so sentences never run across list items."""
    chars: list[str] = []
    spans: list[tuple[int, int]] = []

    def put(c: str, s: int, e: int) -> None:
        if c in " \t\r\xa0":
            c = " "
        if c in " \n":
            if not chars or chars[-1] in " \n":
                if c == "\n" and chars and chars[-1] == " ":
                    chars[-1] = "\n"
                return
        chars.append(c)
        spans.append((s, e))

    for m in _TOKEN.finditer(h or ""):
        tok, s = m.group(), m.start()
        if tok.startswith("<"):
            if _BLOCK.match(tok):
                put("\n", s, s)
        elif tok.startswith("&") and len(tok) > 1:
            for c in htmllib.unescape(tok):
                put(c, s, m.end())
        else:
            for i, c in enumerate(tok):
                put(c, s + i, s + i + 1)
    return "".join(chars), spans


_ABBR = {"u.s", "u.k", "inc", "ltd", "co", "corp", "e.g", "i.e", "vs", "dr", "no", "approx", "st", "mr", "ms",
         "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "est", "fig"}


def sentences(text: str):
    """(start, sentence) pairs; start is an offset into ``text``."""
    for line in re.finditer(r"[^\n]+", text):
        seg, base, last = line.group(), line.start(), 0
        for m in re.finditer(r"(?<=[.!?])\s+(?=[A-Z\"“(\d])", seg):
            word = re.findall(r"([\w.]+)[.!?]$", seg[last:m.start()])
            if word and word[-1].lower().rstrip(".") in _ABBR:
                continue
            yield base + last, seg[last:m.start()]
            last = m.end()
        yield base + last, seg[last:].rstrip()


# ------------------------------------------------------ claim selection ----
_SKIP_SECTION = re.compile(r"segmentation|report scope|^sources|stakeholder|segmental insights$", re.I)
_BOILER = re.compile(r"this (?:study|report)|report caters|elucidates|Revenue, USD|^Description:?$", re.I)
_ESTIMATE = re.compile(r"CAGR|estimated (?:to|at)|expected to|projected|forecast|market share|\bshares?\b|"
                       r"accounts? for|accounted for|fastest[- ]growing|dominat|valued at|will (?:reach|grow)|"
                       r"anticipated to|is likely to|largest (?:share|revenue)|\bhold(?:s|ing)?\b", re.I)
_YEAR = re.compile(r"\b(?:19[89]\d|20[0-4]\d)\b")
_EVENT = re.compile(r"\b(?:launch|announc|introduc|acquir|approv|clear(?:ed|ance)|receiv|signed|"
                    r"partner(?:ed|ship) with|collaborat\w* with|agreement with|merg|award|unveil|"
                    r"publish|according to|data from|survey|reported)", re.I)
_FIGURE = re.compile(r"\b\d[\d,.]*\+?\s*(?:million|billion|thousand|lakh|crore|people|patients|adults|children|"
                     r"cases|deaths|births|units|procedures|hospitals|beds|users|devices|aircraft|trials)\b", re.I)
_GENERIC_CAPS = re.compile(r"^(?:The|In|However|Moreover|Furthermore|Additionally|For|As|This|These|Also|On|By|"
                           r"North|South|Latin|Asia|Pacific|Europe|America|Middle|East|Africa|Global|Market|"
                           r"January|February|March|April|May|June|July|August|September|October|November|"
                           r"December|AI|Bn|Mn|USD|U\.S\.?)$")


def _named(s: str) -> bool:
    """A named organisation, product or programme (not a region / filler word)."""
    for m in re.finditer(r"(?<![.!?]\s)(?<!^)\b([A-Z][A-Za-z0-9&\-]*(?:\s+[A-Z][A-Za-z0-9&\-]*)*)", s):
        words = [w for w in m.group(1).split() if not _GENERIC_CAPS.match(w)]
        for w in words:
            if re.match(r"[A-Z]{2,}|[A-Z][a-z]+[A-Z]|\w*\d", w) or len(words) >= 2:
                return True
    return False


def checkable(sentence: str, section: str) -> bool:
    s = sentence.strip()
    if not 40 <= len(s) <= 500 or _SKIP_SECTION.search(section) or _BOILER.search(s):
        return False
    if _ESTIMATE.search(s) and not re.search(r"according to|data from", s, re.I):
        return False                       # the publisher's own estimate
    named = _named(s)
    return bool((_YEAR.search(s) and (_EVENT.search(s) or named))
                or (_EVENT.search(s) and named)
                or (_FIGURE.search(s) and named))


def report_claims(r: dict) -> list[dict]:
    out, seen = [], set()
    for s in r["sections"]:
        text, _ = text_map(r["raw"].get(s["field"]) or "")
        for _, sent in sentences(text):
            sent = sent.strip()
            if sent not in seen and checkable(sent, s["title"]):
                seen.add(sent)
                out.append({"field": s["field"], "section": s["title"], "claim": sent})
    return out


# ------------------------------------------------- local consistency ----
_UNIT = {"bn": 1e9, "billion": 1e9, "mn": 1e6, "million": 1e6, "tn": 1e12, "trillion": 1e12}
_USD = re.compile(r"(?:USD|US\$)\s*([\d,]+(?:\.\d+)?)\s*(Bn|billion|Mn|million|Tn|trillion)", re.I)


def _usd(v: str) -> float | None:
    m = _USD.search(v or "")
    return float(m.group(1).replace(",", "")) * _UNIT[m.group(2).lower()] if m else None


def consistency(r: dict) -> list[dict]:
    issues = []
    add = lambda kind, msg, field="": issues.append({"type": kind, "field": field, "detail": msg})
    k, fy = r.get("kpi") or {}, r.get("forecast", "")
    years = re.findall(r"20\d{2}", fy)
    y0, y1 = (int(years[0]), int(years[1])) if len(years) == 2 else (None, None)
    start, end = _usd(k.get("start", "")), _usd(k.get("end", ""))
    cagr = float(k["cagr"].rstrip("%")) if k.get("cagr") else None
    if start and end and cagr is not None and y0:
        implied = ((end / start) ** (1 / (y1 - y0)) - 1) * 100
        if abs(implied - cagr) > 0.5:
            add("cagr_math", f"{k['start']} -> {k['end']} over {y0}-{y1} implies a CAGR of {implied:.1f}%, "
                             f"the text states {cagr}%")
    body = " ".join(text_map(r["raw"].get(s["field"]) or "")[0] for s in r["sections"])
    nums = lambda t: {f"{float(a.replace(',', '')):g}{u[0].lower()}" for a, u in _USD.findall(t)}
    meta_only = nums(r.get("metaDesc", "")) - nums(body)
    if meta_only:
        add("meta_mismatch", f"meta_description figure(s) {sorted(meta_only)} not found in the report body: "
                             f"{r['metaDesc']}", "meta_description")
    if cagr is not None:
        meta_cagr = re.findall(r"CAGR[^%]{0,40}?([\d.]+)\s*%|([\d.]+)\s*%\s*CAGR", r.get("metaDesc", ""))
        for a, b in meta_cagr:
            v = a or b
            if abs(float(v) - (round(cagr) if "." not in v else cagr)) > 0.05:   # "61%" for 61.4% is rounding
                add("meta_mismatch", f"meta_description CAGR {a or b}% vs report {cagr}%", "meta_description")
    for s in r["sections"]:
        if not re.search(r"scope", s["title"], re.I):
            continue
        t = text_map(r["raw"].get(s["field"]) or "")[0]
        for label, name, want, shown in ((r"Market Size in 20\d\d", "market size", start, k.get("start")),
                                         (r"20\d\d Value Projection", "value projection", end, k.get("end"))):
            m = re.search(label + r"[:\s]*\n?\s*(?:[^\n]*\n)?\s*((?:USD|US\$)\s*[\d,.]+\s*\w+)", t)
            got = _usd(m.group(1)) if m else None
            if got and want and abs(got - want) / want > 0.005:
                add("scope_mismatch", f"scope table {name} = {m.group(1)} vs headline {shown}", s["field"])
        m = re.search(r"CAGR:?\s*\n?\s*([\d.]+)\s*%", t)
        if m and cagr is not None and abs(float(m.group(1)) - cagr) > 0.05:
            add("scope_mismatch", f"scope table CAGR {m.group(1)}% vs headline {cagr}%", s["field"])
    for s in r["sections"]:
        t = text_map(r["raw"].get(s["field"]) or "")[0]
        for m in re.finditer(r"(?i)(?:forecast|projection|prediction|CAGR)[^.\n]{0,60}?\b(20\d\d)\s*(?:-|–|to)\s*(20\d\d)\b", t):
            if y0 and (int(m.group(1)), int(m.group(2))) != (y0, y1):
                add("stale_years", f"'{m.group(0).strip()[:120]}' but the forecast period is {fy}", s["field"])
        bad = t.count("\ufffd")
        if bad:
            ex = re.search(r".{0,30}\ufffd.{0,30}", t).group(0).replace("\n", " ")
            add("encoding", f"{bad} broken character(s) (\ufffd), e.g. '{ex}'", s["field"])
    return issues


# ------------------------------------------------------ findings files ----

def _read(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {}


def _write(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    for attempt in range(20):            # Windows: antivirus / an editor can hold the file for a moment
        try:
            os.replace(tmp, p)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.5)


def merged_findings() -> dict:
    """Union of every browser's verdicts, per report (first verdict wins)."""
    merged: dict = {}
    for f in sorted(WORK.glob("findings*.json")):
        for rk, rec in _read(f).items():
            claims = merged.setdefault(rk, {"claims": []})["claims"]
            seen = {c["claim"] for c in claims}
            for c in (rec or {}).get("claims") or []:
                if isinstance(c, dict) and c.get("verdict") and c.get("claim") not in seen:
                    claims.append(c)
                    seen.add(c["claim"])
    return merged


def was_checked(claim: str, checked) -> bool:
    if claim in checked:
        return True
    for c in checked:
        m = difflib.SequenceMatcher(None, claim, c)
        if m.real_quick_ratio() >= 0.8 and m.quick_ratio() >= 0.8 and m.ratio() >= 0.8:
            return True
    return False


def applied_replacements() -> set[str]:
    return {c["replace"] for f in ("factcheck_review.json", "analyst_review.json")
            for c in _read(WORK / f).get("corrections") or [] if c.get("replace")}


def todo_claims(r: dict, merged: dict, skip: set[str]) -> list[dict]:
    have = {c["claim"] for c in (merged.get(r["key"]) or {}).get("claims") or []}
    return [c for c in report_claims(r) if c["claim"] not in skip and not was_checked(c["claim"], have)]


# ------------------------------------------------------- AI Mode worker ----

def _load_cq_env() -> None:
    """The AI Mode client reads GOOGLE_AI_MODE_* (and VPN_DIR) from the environment: this repo's
    .env wins (loaded at import), anything not set there comes from Coherent-Quadrant's .env."""
    _dotenv(CQ_ROOT / ".env", r"VPN_DIR|GOOGLE_AI_MODE_\w+")


def _prompt_fits(user: str) -> bool:
    return len("https://www.google.com/search?q=&udm=50&hl=en")\
        + len(urllib.parse.quote_plus(CLAIM_SYS + "\n\n" + user)) + 400 <= URL_BUDGET


def _user_prompt(r: dict, chunk: list[dict]) -> str:
    return (f"Report: {r['name']} (forecast {r['forecast']}).\nClaims:\n"
            + "\n".join(f"{i}. {c['claim']}" for i, c in enumerate(chunk, 1)))


def batches(r: dict, claims: list[dict]) -> list[list[dict]]:
    out, cur = [], []
    for c in claims:
        if cur and (len(cur) == BATCH or not _prompt_fits(_user_prompt(r, cur + [c]))):
            out.append(cur)
            cur = []
        cur.append(c)
    if cur:
        out.append(cur)
    return out


def worker(args) -> int:
    _load_cq_env()
    os.environ["GOOGLE_AI_MODE_PROFILE_DIR"] = str(AI_MODE_DATA / f"ai_mode_batch_{args.slot:02d}")
    os.environ["GOOGLE_AI_MODE_BROWSER"] = "chromium"
    os.environ["GOOGLE_AI_MODE_ENABLED"] = "true"
    import google_ai_mode as aim  # noqa: PLC0415  (runall/google_ai_mode.py)

    jobs = json.loads(Path(args.jobs).read_text(encoding="utf-8"))
    by = {r["key"]: r for r in load_reports()}
    out = Path(args.out)
    done = _read(out)
    try:
        for j in jobs:
            r, chunk = by[j["report"]], j["claims"]
            try:
                res = aim.chat_json(CLAIM_SYS, _user_prompt(r, chunk), require_key="results")
                got = [x for x in (res or {}).get("results") or [] if isinstance(x, dict)]
            except Exception as err:  # noqa: BLE001 -- one failed query must not stop the rest
                print("failed", r["key"], err, flush=True)
                continue
            byn = {int(x["n"]): x for x in got if str(x.get("n") or "").strip().isdigit()}
            rec = done.setdefault(r["key"], {"claims": []})
            for i, c in enumerate(chunk, 1):
                x = byn.get(i) or {}
                if str(x.get("verdict") or "").lower() in ("correct", "incorrect", "unverified"):
                    rec["claims"].append({**c, "verdict": x["verdict"].lower(),
                                          **{f: str(x.get(f) or "") for f in ("corrected", "note", "source")}})
            _write(out, done)
            print("saved", r["key"], len(rec["claims"]), flush=True)
    finally:
        try:
            aim.close_session()
        except Exception:  # noqa: BLE001
            pass
    print("finished", flush=True)
    return 0


def run(args) -> int:
    WORK.mkdir(exist_ok=True)
    reports = pick(load_reports(), args.reports)
    merged, skip = merged_findings(), applied_replacements()
    jobs = []
    for r in reports:
        for chunk in batches(r, todo_claims(r, merged, skip)):
            jobs.append({"report": r["key"], "claims": chunk})
    if args.max_batches:
        jobs = jobs[:args.max_batches]
    total = sum(len(j["claims"]) for j in jobs)
    print(f"[factcheck] {len(reports)} report(s): {total} claim(s) in {len(jobs)} quer(ies) "
          f"on up to {args.browsers} browser(s)", flush=True)
    if not jobs:
        review(args)
        return 0
    _write(WORK / "findings_all.json", merged)
    for old in WORK.glob("findings_[0-9]*.json"):
        old.unlink()
    n = min(args.browsers, len(jobs))
    procs = []
    for i in range(n):
        part = jobs[i::n]
        jf, of = WORK / f"jobs_{i + 1}.json", WORK / f"findings_{i + 1}.json"
        _write(jf, part)
        log = (WORK / f"browser_{i + 1}.log").open("a", encoding="utf-8")
        procs.append(subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "worker", "--slot", str(args.slot_start + i),
             "--jobs", str(jf), "--out", str(of)],
            cwd=str(HERE.parent), stdout=log, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"}))
        print(f"browser {i + 1}: slot {args.slot_start + i}, {len(part)} quer(ies) -> log {WORK / f'browser_{i + 1}.log'}",
              flush=True)
        if i < n - 1:
            time.sleep(args.stagger)
    for p in procs:
        p.wait()
    _write(WORK / "findings_all.json", merged_findings())
    for old in WORK.glob("findings_[0-9]*.json"):
        old.unlink()
    review(args)
    left = sum(len(todo_claims(r, merged_findings(), skip)) for r in reports)
    print(f"[factcheck] done; {left} claim(s) still unchecked" + (" (re-run to resume)" if left else ""))
    return 0 if not left else 1


# ------------------------------------------------- decisions & review ----
_OTHER = re.compile(r"\bbelongs? to\b|\banother (?:company|firm|manufacturer)\b|\bdifferent (?:company|firm)\b|"
                    r"\bnot (?:a|the) (?:product|claim) of\b", re.I)
_NUM = re.compile(r"\d[\d,.]*")


def _lines(p: Path) -> list[str]:
    try:
        return [x.strip() for x in p.read_text(encoding="utf-8").splitlines() if x.strip() and not x.strip().startswith("#")]
    except OSError:
        return []


def bad_source_rx() -> re.Pattern[str]:
    """Directories, modelled estimates, employee reviews and research publishers
    (config/ lists, copied from Coherent-Quadrant) are not evidence."""
    cfg = CONFIG
    pats = [p for n in ("estimate_sites.txt", "employee_review_sites.txt", "directory_sites.txt")
            for p in _lines(cfg / n)]
    pats += [r"\s*".join(map(re.escape, p.split())) for p in _lines(cfg / "research_publishers.txt") if p.split()]
    pats.append(r"coherent\s*market\s*insights|coherentmi")   # the report itself is not a source
    return re.compile("|".join(f"(?:{p})" for p in pats), re.I)


def _clean(s: str) -> str:
    s = re.sub(r"\s*\[\d+(?:\.\d+)*\]", "", s)                 # footnote markers
    s = re.sub(r"\s*\(https?://[^)]*\)", "", s)                # raw links
    return re.sub(r"\s+", " ", s).strip()


def decide(rk: str, c: dict, others: list[dict], bad) -> tuple[str, dict | None]:
    """('apply'|'remove'|'reject:<why>'|'' , correction) -- section 5.1 gate."""
    if c.get("verdict") != "incorrect":
        return "", None
    claim, src, note = c["claim"], c.get("source", "").strip(), c.get("note", "")
    fixed = _clean(c.get("corrected", ""))
    if not src:
        return "reject:no source", None
    if bad.search(src) or bad.search(fixed):
        return "reject:banned source", None
    base = {"report": rk, "field": c["field"], "find": claim, "source": f"{SOURCE}: {src[:200]}"}
    if _OTHER.search(note) or _OTHER.search(src):
        return "remove", {**base, "replace": "", "reason": f"Belongs to another company: {note[:200]}"}
    if not fixed or fixed == claim:
        return "reject:no change", None
    if difflib.SequenceMatcher(None, claim, fixed).ratio() < 0.75:
        return "reject:rewrite, not a fix", None
    removed = set(_NUM.findall(claim)) - set(_NUM.findall(fixed))
    for o in others:
        if o is not c and any(n in (o["claim"] if o.get("verdict") == "correct" else o.get("corrected", ""))
                              for n in removed):
            return "reject:another check backs the old figure", None
    return "apply", {**base, "replace": fixed, "reason": f"Fact-check: {note[:200]}".rstrip(": ")}


def review(args=None) -> int:
    reports = load_reports()
    merged, bad = merged_findings(), bad_source_rx()
    corrections, removals, md = [], [], ["# Collaterals fact-check -- leads for review", "",
                                         "AI Mode verdicts are leads, not facts. Only corrections that pass the "
                                         "gate (incorrect + allowed source + small edit + not contradicted) are "
                                         "applied by `apply`; edit `factcheck/analyst_review.json` to override.", ""]
    totals = {"correct": 0, "incorrect": 0, "unverified": 0}
    for r in reports:
        issues = consistency(r)
        claims = (merged.get(r["key"]) or {}).get("claims") or []
        if not issues and not claims:
            continue
        cnt = {v: sum(1 for c in claims if c["verdict"] == v) for v in totals}
        for v in totals:
            totals[v] += cnt[v]
        left = len(todo_claims(r, merged, applied_replacements()))
        md += [f"## {r['key']} -- {r['name']}",
               f"claims checked: {len(claims)} (correct {cnt['correct']}, incorrect {cnt['incorrect']}, "
               f"unverified {cnt['unverified']}); not yet checked: {left}", ""]
        for i in issues:
            md.append(f"- CONSISTENCY [{i['type']}] {i['field']}: {i['detail']}")
        for c in claims:
            what, d = decide(r["key"], c, claims, bad)
            if not what:
                continue
            if what == "apply":
                corrections.append(d)
            elif what == "remove":
                removals.append(d)
            md += [f"- INCORRECT ({'AUTO-FIX' if what == 'apply' else what.upper()}) [{c['section']}]: {c['claim']}",
                   f"  - suggested: {c.get('corrected') or '(remove)'}",
                   f"  - note: {c.get('note', '')}", f"  - source: {c.get('source', '')}"]
        unv = [c for c in claims if c["verdict"] == "unverified"]
        if unv:
            md.append(f"- unverified ({len(unv)}, never changed automatically):")
            md += [f"  - [{c['section']}] {c['claim'][:200]} -- {c.get('note', '')[:150]}" for c in unv]
        md.append("")
    md[4:4] = [f"**Totals:** correct {totals['correct']}, incorrect {totals['incorrect']}, unverified "
               f"{totals['unverified']}; auto-fixes {len(corrections)}; removals for review {len(removals)}", ""]
    WORK.mkdir(exist_ok=True)
    _write(WORK / "factcheck_review.json", {"corrections": corrections, "removals_for_review": removals})
    (WORK / "findings.md").write_text("\n".join(md), encoding="utf-8")
    if not (WORK / "analyst_review.json").exists():
        _write(WORK / "analyst_review.json", {"corrections": [], "reject": []})
    print(f"[review] {len(corrections)} auto-fix(es), {len(removals)} removal(s) for review -> {WORK / 'findings.md'}")
    return 0


# ---------------------------------------------------------------- apply ----

def patch_field(h: str, find: str, replace: str) -> tuple[str, str]:
    """Replace the sentence ``find`` (visible text) with ``replace`` inside the
    HTML, changing only the differing words so tags around them survive."""
    text, spans = text_map(h)
    pos = text.find(find)
    if pos < 0:
        return h, "not found (already applied or text changed)"
    if text.find(find, pos + 1) >= 0:
        return h, "found more than once"
    tok = re.compile(r"\s+|\w+|[^\w\s]")      # words and punctuation apart: "2026," must not span "</strong>,"
    a, b = tok.findall(find), tok.findall(replace)
    off = [0]
    for t in a:
        off.append(off[-1] + len(t))
    edits = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        new = htmllib.escape("".join(b[j1:j2]), quote=False)
        if i1 == i2:                                   # insertion
            at = spans[pos + off[i1] - 1][1] if off[i1] else spans[pos][0]
            edits.append((at, at, new))
        else:
            s, e = spans[pos + off[i1]][0], spans[pos + off[i2] - 1][1]
            if "<" in h[s:e]:
                return h, "edit crosses HTML formatting -- fix by hand"
            edits.append((s, e, new))
    for s, e, new in sorted(edits, reverse=True):
        h = h[:s] + new + h[e:]
    return h, "applied"


def apply(args) -> int:
    review()
    auto = _read(WORK / "factcheck_review.json").get("corrections") or []
    analyst = _read(WORK / "analyst_review.json")
    rejected = {(x.get("report"), x.get("find")) for x in analyst.get("reject") or []}
    mine = analyst.get("corrections") or []
    override = {(c["report"], c["find"]) for c in mine}
    events = _read(HERE / "events" / "event_review.json").get("corrections") or []   # event_check.py
    todo = mine + [c for c in auto + events if (c["report"], c["find"]) not in override | rejected]
    CORRECTED.mkdir(exist_ok=True)
    log = ["# Applied corrections", ""]
    by_file: dict[str, list[dict]] = {}
    for f in sorted(glob.glob(str(HERE / "Collaterals_Format-*.csv"))):
        with open(f, encoding="utf-8-sig", newline="") as fh:
            rd = csv.DictReader(fh)
            by_file[f] = [rd.fieldnames, list(rd)]
    for c in todo:
        fmt, rid = c["report"][1:].split("-", 1)
        f = next((k for k in by_file if re.search(rf"Format-{fmt}(?!\d)", k)), None)
        row = next((x for x in by_file[f][1] if x["newsId"] == rid), None) if f else None
        if row is None or c.get("field") not in row:
            log.append(f"- SKIP {c['report']}: report/field not found")
            continue
        if not c.get("replace"):
            log.append(f"- SKIP removal {c['report']} [{c['field']}]: removals are listed for a person, not applied")
            continue
        row[c["field"]], status = patch_field(row[c["field"]], c["find"], c["replace"])
        log += [f"- {status.upper()} {c['report']} [{c['field']}]", f"  - was: {c['find']}", f"  - now: {c['replace']}"]
    for f, (names, rows) in by_file.items():
        out = CORRECTED / Path(f).name
        with open(out, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=names, quoting=csv.QUOTE_ALL)
            w.writeheader()
            w.writerows(rows)
    (CORRECTED / "apply_log.md").write_text("\n".join(log), encoding="utf-8")
    print(f"[apply] {sum('APPLIED' in l for l in log)} correction(s) applied -> {CORRECTED}")
    print("        rebuild the viewer from them with:  python build_collaterals_html.py --src corrected")
    return 0


# ----------------------------------------------------------------- main ----

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["check", "claims", "run", "review", "apply", "worker"])
    ap.add_argument("--reports", default="", help="comma list of keys, e.g. F3-6,F2-203 (default: all)")
    ap.add_argument("--browsers", type=int, default=3)
    ap.add_argument("--slot-start", type=int, default=71, help="profile slots (41-50 are used by factcheck_chart)")
    ap.add_argument("--stagger", type=float, default=10.0)
    ap.add_argument("--max-batches", type=int, default=0, help="stop after N queries (smoke test)")
    ap.add_argument("--slot", type=int, default=0, help=argparse.SUPPRESS)
    ap.add_argument("--jobs", default="", help=argparse.SUPPRESS)
    ap.add_argument("--out", default="", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.step == "worker":
        return worker(a)
    if a.step == "run":
        return run(a)
    if a.step == "review":
        return review(a)
    if a.step == "apply":
        return apply(a)
    reports = pick(load_reports(), a.reports)
    if a.step == "check":
        n = 0
        for r in reports:
            for i in consistency(r):
                n += 1
                print(f"{r['key']:>8}  {i['type']:<14} {i['field']:<22} {i['detail'][:220]}")
        print(f"[check] {n} issue(s) in {len(reports)} report(s)")
        return 0
    total = 0
    for r in reports:
        cl = report_claims(r)
        total += len(cl)
        print(f"\n== {r['key']} {r['name']}: {len(cl)} claim(s), {len(batches(r, cl))} quer(ies)")
        for c in cl:
            print(f"   [{c['section'][:28]}] {c['claim'][:230]}")
    print(f"\n[claims] {total} claim(s) in {len(reports)} report(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
