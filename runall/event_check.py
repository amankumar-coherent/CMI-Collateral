#!/usr/bin/env python3
"""Event-date fact-check for the Collaterals_Format-*.csv reports (Google AI Mode).

For every event mentioned in a collateral (launch, approval, acquisition,
partnership, announcement ... with a date), check whether the event happened and
whether the year / month / day in the report is right. If not, give the correct
date and the corrected sentence.

Pipeline
  1. EXTRACT  every sentence with a date expression + an event verb + a named
              company/product/body. Dated but anonymous sentences are listed as
              "too vague to check" and not searched.
  2. BLIND    the date is hidden ("In [DATE1], Merck announced ...") and AI Mode
              is asked WHEN it happened, with a source. Hiding the date stops
              it from simply agreeing with the report.
  3. COMPARE  locally: year, then month, then day (+-2 days), quarters/"early"
              as month ranges; related dates (announced vs completed) also count.
  4. CONFIRM  every mismatch / not-found event is asked a second time, showing
              both dates. WRONG only when both answers agree; else NEEDS REVIEW.
  5. FIX      the corrected sentence swaps only the date, in the report's style.
  6. REPORT   events/event_check.html (+ .csv, .json).

Usage (Coherent-Quadrant venv, which has patchright):
  set PY=C:\\Users\\aman.kumar\\Coherent-Quadrant\\.venv\\Scripts\\python.exe
  %PY% event_check.py extract --reports F2-203        list the events found (no Google)
  %PY% event_check.py run --reports F2-203            check them (resumable)
  %PY% event_check.py report                          rebuild the HTML/CSV from saved answers
"""
from __future__ import annotations

import argparse
import calendar
import csv
import datetime as dt
import hashlib
import html as H
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import build_collaterals_html as bch
import factcheck_collaterals as fc

HERE = Path(__file__).resolve().parent
WORK = HERE / "events"
RESULTS = WORK / "results.json"
TODAY = dt.date.today()
URL_BUDGET = 6800
MAX_PER_QUERY = 4

# ------------------------------------------------------------- dates ----
_MON = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
        r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?")
_YR = r"(?:199\d|20[0-3]\d)"
_QUAL = (r"(?:Q[1-4]|H[12]|(?:first|second|third|fourth|1st|2nd|3rd|4th) quarter(?: of)?|"
         r"(?:first|second) half(?: of)?|early|mid|late|end of|beginning of|start of)")
DATE_RX = re.compile(
    rf"(?P<mdy>\b{_MON}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+{_YR}\b)"
    rf"|(?P<dmy>\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MON},?\s+{_YR}\b)"
    rf"|(?P<my>\b{_MON},?\s+{_YR}\b)"
    rf"|(?P<qy>\b{_QUAL}[\s-]+{_YR}\b)"
    rf"|(?P<y>\b{_YR}\b)", re.I)
_RANGE_CTX = re.compile(r"(?:\b(?:by|till|until|through|to|from|between|and|forecast|period)|[-–])\s*$", re.I)
_RANGE_AFTER = re.compile(r"^\s*(?:-|–|to|and)\s*(?:19|20)\d\d", re.I)
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
MONTHS["sept"] = 9
QUAL_RANGE = {"q1": (1, 3), "q2": (4, 6), "q3": (7, 9), "q4": (10, 12), "h1": (1, 6), "h2": (7, 12),
              "first quarter": (1, 3), "second quarter": (4, 6), "third quarter": (7, 9), "fourth quarter": (10, 12),
              "1st quarter": (1, 3), "2nd quarter": (4, 6), "3rd quarter": (7, 9), "4th quarter": (10, 12),
              "first half": (1, 6), "second half": (7, 12), "early": (1, 4), "beginning of": (1, 3),
              "start of": (1, 3), "mid": (5, 8), "late": (9, 12), "end of": (10, 12)}


def parse_date(text: str) -> dict:
    """{'y','m','d','range','style'} from a date expression in the report."""
    t = text.strip()
    y = int(re.search(r"(?:19|20)\d\d", t).group())
    m = d = None
    rng = None
    mm = re.search(_MON, t, re.I)
    if mm and not re.match(_QUAL, t, re.I):
        m = MONTHS[mm.group().rstrip(".").lower()]
    dd = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b(?!\d)", t.replace(str(y), ""))
    if m and dd:
        d = int(dd.group(1))
        if not 1 <= d <= calendar.monthrange(y, m)[1]:   # 'January 32, 2023' typo in a report: keep month + year
            d = None
    q = re.match(_QUAL, t, re.I)
    if q:
        key = re.sub(r"\s+of$", "", q.group().lower())
        rng = QUAL_RANGE.get(key) or QUAL_RANGE.get(q.group().lower())
    style = "dmy" if (d and re.match(r"\d", t)) else "mdy" if d else "my" if m else "q" if rng else "y"
    return {"y": y, "m": m, "d": d, "range": rng, "style": style, "text": t}


def parse_found(s: str) -> dict | None:
    """'YYYY-MM-DD' | 'YYYY-MM' | 'YYYY' (or a loose 'March 2024') from AI Mode."""
    s = str(s or "").strip()
    m = re.match(r"^((?:19|20)\d\d)(?:-(\d{1,2}))?(?:-(\d{1,2}))?", s)
    if m:
        mo = int(m.group(2)) if m.group(2) else None
        dy = int(m.group(3)) if m.group(3) else None
        if not mo or not 1 <= mo <= 12:            # e.g. '2024-00' or '2024-13' from AI Mode: keep the year only
            mo, dy = None, None
        if dy and not 1 <= dy <= calendar.monthrange(int(m.group(1)), mo)[1]:
            dy = None
        return {"y": int(m.group(1)), "m": mo, "d": dy}
    if DATE_RX.search(s):
        p = parse_date(DATE_RX.search(s).group())
        return {"y": p["y"], "m": p["m"], "d": p["d"]}
    return None


def fmt_found(f: dict) -> str:
    if not f:
        return ""
    if f.get("d") and f.get("m"):
        return f"{calendar.month_name[f['m']]} {f['d']}, {f['y']}"
    if f.get("m"):
        return f"{calendar.month_name[f['m']]} {f['y']}"
    return str(f["y"])


def restyle(claimed: dict, f: dict) -> str:
    """The correct date written the way the report wrote the wrong one."""
    mon = calendar.month_name[f["m"]] if f.get("m") else ""
    st = claimed["style"]
    if st == "mdy" and f.get("d"):
        return f"{mon} {f['d']}, {f['y']}"
    if st == "dmy" and f.get("d"):
        return f"{f['d']} {mon} {f['y']}"
    if st in ("mdy", "dmy", "my", "q") and mon:
        return f"{mon} {f['y']}"
    return str(f["y"])


def compare(c: dict, f: dict | None) -> tuple[str, str]:
    """('match'|'year'|'month'|'day'|'unknown', note)."""
    if not f or not f.get("y"):
        return "unknown", "no date found"
    if c["y"] != f["y"]:
        return "year", f"year {c['y']} vs {f['y']}"
    if c["range"] and f.get("m"):
        lo, hi = c["range"]
        return ("match", "") if lo <= f["m"] <= hi else ("month", f"{c['text']} vs {fmt_found(f)}")
    if c["m"] and f.get("m") and c["m"] != f["m"]:
        return "month", f"{calendar.month_name[c['m']]} vs {calendar.month_name[f['m']]}"
    if c["d"] and f.get("d") and abs(c["d"] - f["d"]) > 2:
        return "day", f"day {c['d']} vs {f['d']}"
    if c["m"] and not f.get("m"):
        return "match", "year confirmed; the source gives no month"
    return "match", ""


# --------------------------------------------------------- extraction ----
_EVENT = re.compile(
    r"\b(?:launch|introduc|unveil|releas|rolled out|debut|approv|clear(?:ed|ance)|authori[sz]|grant|"
    r"designat|receiv|acquir|acquisition|merg|bought|purchas|invest|raised|funding|partner|collaborat|"
    r"alliance|agreement|signed|contract|award|announc|open(?:ed|s)|inaugurat|expand|establish|founded|"
    r"submit|filed|recall|complet|present(?:ed|s)|publish|entered|divest|spun off|IPO|won|selected|"
    r"certif|showcas|exhibit|hosted|upgraded|added|deployed|introduced|began|started|initiat|"
    r"report|noted|stated|statement|announce|extend|develop|implant|adopt|install|participat|took place|"
    r"held|showed|shows|reveal|found|according to|as per|data (?:by|from)|survey|study|achiev|secur|obtain|"
    r"gain|enter|join|formed|appoint|commission|deliver|conduct|organi[sz]|celebrat|positioned|effective|"
    r"integrat|upgrad|expan|provided|subsid|first)", re.I)
# Strong event words: a sentence with one of these and a named actor is an event
# even when it also uses forecast / share wording ("... launched X in 2025,
# increasing its market share").
_STRONG = re.compile(r"\b(?:launch|introduc|unveil|announc|acquir|approv|clear(?:ed|ance)|receiv|signed|"
                     r"partner(?:ed|ship)|collaborat|agreement|MoU|implant|install|adopt|opened|develop|"
                     r"reported|according to|as per|participat)", re.I)
_GENERIC_WORD = re.compile(
    r"^(?:The|In|On|At|By|For|As|Of|To|From|With|However|Moreover|Furthermore|Additionally|Also|Similarly|"
    r"Meanwhile|Notably|Recent|Recently|Based|These|This|That|Such|Its|Their|Our|Global|Market|Markets|Industry|"
    r"Report|Description|Impact|Insights|North|South|East|West|Latin|Asia|Pacific|Europe|European|America|"
    r"American|Americas|Middle|Africa|Gulf|APAC|EMEA|Region|Country|U\.S\.?|US|USA|UK|U\.K\.?|AI|IoT|USD|Bn|Mn|"
    r"CAGR|Q[1-4]|H[12]|January|February|March|April|May|June|July|August|September|October|November|"
    r"December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec|Phase|I|II|III|IV)$")


def named(sentence: str, market: str = "") -> bool:
    """A named company / organisation / product / country -- one capitalised
    word is enough (Castrol, Oura, Fujitsu, India), as long as it is not a
    filler, region, month or the market's own name."""
    own = {w.lower() for w in re.findall(r"[A-Za-z]+", market)}
    words = re.findall(r"(?<![\w.])([A-Z][\w&.\-]*[A-Za-z0-9])", sentence)
    first = re.match(r"\s*\W*([A-Z][\w&.\-]*)", sentence)
    for i, w in enumerate(words):
        if i == 0 and first and first.group(1).rstrip(".") == w.rstrip("."):
            continue                                   # the sentence's first word
        if _GENERIC_WORD.match(w) or w.lower() in own or len(w) < 2:
            continue
        return True
    return False


_SKIP_SECTION = re.compile(r"segmentation|report scope|^sources|stakeholder", re.I)
# a news item placed inside a skipped section is still checked: "(For instance,) in August 2025, KSB SE ... introduced"
_NEWS_LEAD = re.compile(r"^(?:for (?:instance|example),\s*)?(?:in|on)\s+(?:(?:early|late|mid)[- ])?"
                        r"(?:(?:January|February|March|April|May|June|July|August|September|October|November|December)"
                        r"\s+(?:\d{1,2},\s+)?)?\d{4},\s+[A-Z]", re.I)


def date_spans(sentence: str) -> list[re.Match]:
    out = []
    for m in DATE_RX.finditer(sentence):
        before, after = sentence[:m.start()], sentence[m.end():]
        if m.lastgroup == "y" and (_RANGE_CTX.search(before) or _RANGE_AFTER.match(after)):
            continue                                 # "2026-2033", "by 2033", "from 2021 to 2025"
        out.append(m)
    return out


def mask(sentence: str, spans: list[re.Match], tag="DATE") -> str:
    s, k = sentence, len(spans)
    for i, m in reversed(list(enumerate(spans, 1))):
        s = s[:m.start()] + f"[{tag}{i if tag == 'DATE' else ''}]" + s[m.end():]
    return s


def classify(sent: str, context: str, market: str, section: str = "") -> tuple[str | None, str]:
    """The single rule deciding what is checked: ('event' | 'vague' | None, reason).
    Used by extract(), the coverage audit and the self-test, so they never drift apart."""
    if section and _SKIP_SECTION.search(section) and not (
            _NEWS_LEAD.search(sent) and _EVENT.search(sent) and not re.search(r"^sources|stakeholder", section, re.I)):
        return None, f"skipped section ({section})"
    spans = date_spans(sent)
    if not spans:
        return None, "no checkable date (range / forecast year / no year)"
    if len(sent) < 30:
        return None, "too short (heading or table cell)"
    is_named = named(sent, market) or named(context, market)
    if not (_EVENT.search(sent) or is_named):
        return None, "no event word and no named company / body"
    dates = [parse_date(m.group()) for m in spans]
    if fc._ESTIMATE.search(sent) and not any(d["m"] for d in dates) and not (_STRONG.search(sent) and is_named):
        return None, "forecast / market-share estimate"
    return ("event", "checked") if is_named else ("vague", "dated, but no named company / body to search for")


def sections_for(r: dict) -> list[dict]:
    """The report's sections plus any other text column (a new or unmapped
    column is scanned too, never silently ignored)."""
    mapped = {s["field"] for s in r["sections"]}
    extra = [{"title": k.replace("_", " ").strip(), "field": k, "extra": True}
             for k in bch.text_columns(r["raw"]) if k not in mapped]
    return list(r["sections"]) + extra


def extract(r: dict) -> tuple[list[dict], list[dict]]:
    """(events to check, dated sentences too vague to check)."""
    events, vague, seen = [], [], set()
    for sec in sections_for(r):
        text, _ = fc.text_map(r["raw"].get(sec["field"]) or "")
        prev_end, prev = -1, ""
        for start, sent in fc.sentences(text):
            sent = sent.strip()
            same_par = prev_end >= 0 and "\n" not in text[prev_end:start]
            context = prev if same_par else ""
            prev, prev_end = sent, start + len(sent)
            if sent in seen:
                continue
            kind, _ = classify(sent, context, r["name"], sec["title"])
            if not kind:
                continue
            seen.add(sent)
            spans = date_spans(sent)
            rec = {"id": hashlib.sha1(f"{r['key']}|{sent}".encode()).hexdigest()[:12], "report": r["key"],
                   "field": sec["field"], "section": sec["title"], "sentence": sent,
                   "dates": [parse_date(m.group()) for m in spans], "masked": mask(sent, spans),
                   "context": mask(context, date_spans(context), tag="D") if context else ""}
            (events if kind == "event" else vague).append(rec)
    return events, vague


# ------------------------------------------------------ coverage audit ----
_ANY_DATE = re.compile(r"\b(?:19[5-9]\d|20[0-4]\d)\b|\b(?:recently|earlier this year|last year|this year)\b", re.I)


def coverage(reports: list[dict] | None = None, quiet: bool = False) -> int:
    """Every dated sentence in EVERY column of every collateral -> checked, or
    excluded with a reason. A sentence with a date + a named company/body + an
    event word that is not checked is a POSSIBLE MISS. Writes events/coverage.md;
    returns the number of possible misses (0 = nothing left out)."""
    reports = reports if reports is not None else fc.load_reports()
    rows, misses, undated = [], [], []
    for r in reports:
        ev_, vg = extract(r)
        done = {e["sentence"] for e in ev_}
        vague = {v["sentence"] for v in vg}
        titles = {s["field"]: s["title"] for s in sections_for(r)}
        for col, val in r["raw"].items():
            if not col or col in bch.META_COLS or not val or not val.strip():
                continue
            text, _ = fc.text_map(val)
            prev_end, prev = -1, ""
            for start, sent in fc.sentences(text):
                sent = sent.strip()
                same_par = prev_end >= 0 and "\n" not in text[prev_end:start]
                context = prev if same_par else ""
                prev, prev_end = sent, start + len(sent)
                if not _ANY_DATE.search(sent):
                    continue
                if sent in done:
                    status, why = "checked", "checked"
                elif sent in vague:
                    status, why = "vague", "dated, but no named company / body to search for"
                elif col in bch.NON_EVENT_COLS:
                    status, why = "excluded", f"non-event column ({col})"
                else:
                    kind, why = classify(sent, context, r["name"], titles.get(col, col))
                    status = "excluded" if not kind else "checked"
                    if kind and sent not in done:            # classify says event, extract did not take it
                        status, why = "excluded", "BUG: classified as event but not extracted"
                if status == "excluded" and not date_spans(sent) and re.search(
                        r"\b(?:recently|earlier this year|last year|this year)\b", sent, re.I) \
                        and _EVENT.search(sent) and named(sent, r["name"]):
                    undated.append((r["key"], col, sent))
                miss = (status == "excluded" and date_spans(sent) and len(sent) >= 30
                        and named(sent, r["name"]) and (_STRONG.search(sent) or _EVENT.search(sent))
                        and not why.startswith(("forecast", "non-event column"))
                        and not re.search(r"\((?:Revenue|Volume)\b[^)]*\)\s*$", sent)     # a table heading
                        and not re.search(r"skipped section \((?:sources|references)", why, re.I))                     or why.startswith("BUG")            # a Sources list cites events; it is not one
                rows.append((r["key"], col, status, why, sent))
                if miss:
                    misses.append((r["key"], col, why, sent))
    count = {}
    for _, _, status, why, _ in rows:
        k = "checked" if status == "checked" else why if status == "vague" else re.sub(r" \(.*", "", why)
        count[k] = count.get(k, 0) + 1
    md = ["# Event coverage audit", "",
          f"Every sentence with a year in every column of {len(reports)} collateral(s): {len(rows)}.", "",
          "| Status | Sentences |", "|---|---|"] + [f"| {k} | {v} |" for k, v in sorted(count.items(), key=lambda x: -x[1])]
    md += ["", f"## POSSIBLE MISSES: {len(misses)}",
           "Dated sentences that name a company / body and use an event word but are NOT checked. "
           "Should be 0; otherwise extend the rules in event_check.classify() and add the sentence to SELFTEST.", ""]
    md += [f"- **{k}** [{c}] ({w}) {s}" for k, c, w, s in misses]
    md += ["", f"## Undated events ({len(undated)}) -- no year to verify", ""]
    md += [f"- **{k}** [{c}] {s}" for k, c, s in undated]
    WORK.mkdir(exist_ok=True)
    (WORK / "coverage.md").write_text("\n".join(md), encoding="utf-8")
    if not quiet:
        print(f"[coverage] {len(rows)} dated sentence(s): " + ", ".join(f"{k} {v}" for k, v in
              sorted(count.items(), key=lambda x: -x[1])) + f" -> {WORK / 'coverage.md'}")
        if misses:
            print(f"[coverage] WARNING: {len(misses)} POSSIBLE MISSED EVENT(S) -- see events/coverage.md", flush=True)
            for k, c, w, s in misses[:10]:
                print(f"   {k} [{c}] {s[:150]}")
        else:
            print("[coverage] OK: no dated event with a named company / body is left unchecked")
    return len(misses)


# ----------------------------------------------------------- self-test ----
# Sentences that MUST be checked (each was once missed) / MUST NOT be (estimates).
# Add every newly found miss here so a later code change can never drop it again.
SELFTEST = [
    ("event", "Diabetic Retinopathy Market", "In February 2022, REGENXBIO Inc., a pioneer in gene therapy utilizing its "
     "NAV Technology Platform, reported additional positive interim data from the Phase II ALTITUDE trial of RGX-314."),
    ("event", "Drilling Chemicals Market", "In 2022, Castrol, a leading global lubricant brand, launched a new hydraulic "
     "control fluid designed to meet the evolving needs of the oil and gas industry."),
    ("event", "Stun Gun Market", "For instance, GuardTech Innovations introduced an enhanced rechargeable stun gun model "
     "in 2025, increasing their market share by 8%."),
    ("event", "Air Ambulance Services Market", "For example, during Aero India 2023, Hindustan Aeronautics Limited (HAL) "
     "and U.A.E-based Response Plus Holding PJSC signed an MoU to collaborate on helicopter emergency medical services."),
    ("event", "Deep Brain Stimulation Devices Market", "In November 2022, the NHS adopted new DBS systems with enhanced "
     "MRI compatibility, improving treatment accessibility and patient safety."),
    ("event", "Diabetic Retinopathy Market", "For instance, in October 2022, according to WHO, diabetic retinopathy "
     "causes 4.8% of global blindness cases."),
    ("event", "Cardiovascular Information System Market", "In May 2024, Oura, the smart ring manufacturer, launched two "
     "new features focused on heart health."),
    ("event", "Prosthetic Heart Valve Market", "In June 2025, India launched its first domestically developed artificial "
     "aortic valve system."),
    ("event", "Electrically Erasable Programmable Read Only Memory Market", "In January 2016, STMicroelectronics, "
     "French-Italian multinational electronics and semiconductor manufacturer, extended its M24 serial EEPROM family."),
    ("event", "Defibrillators Market", "In March 2024, Stryker, a global leader in medical technologies, participated at "
     "the Criticare National Conference (2024), held from March 1st to 3rd at the ITC Royal Bengal in Kolkata, India."),
    ("event", "Pulmonary Arterial Hypertension Drug Market", "In March 2024, Merck, a leading science and technology "
     "company, announced the U.S. FDA approval of WINREVAIR (sotatercept-csrk)."),
    ("event", "Air Ambulance Services Market", "On May 15, 2025, RapidSOS, an intelligent safety technology company, "
     "announced a new agreement with Global Medical Response (GMR) to streamline air ambulance requests."),
    ("event", "Homogeneous Charge Compression Ignition (HCCI) Market", "In 2026, Cummins Inc. announced a strategic "
     "initiative focused on integrating HCCI modules into medium-duty commercial vehicles, which are projected to "
     "reduce fuel consumption by 18%."),
    ("vague", "Hutchinson Gilford Progeria Treatment Market", "For instance, a leading biotechnology firm reported a 41% "
     "increase in manufacturing capacity for lonafarnib in 2026, optimizing supply chain robustness."),
    (None, "Pulmonary Arterial Hypertension Drug Market", "North America is expected to lead the pulmonary arterial "
     "hypertension drug market with a 40.8% share in 2026."),
    (None, "Prosthetic Heart Valve Market", "The prosthetic heart valve market is estimated to be valued at USD 16.52 Bn "
     "in 2026 and is expected to reach USD 36.28 Bn by 2033, growing at a CAGR of 11.9% from 2026 to 2033."),
    (None, "Pulmonary Arterial Hypertension Drug Market", "Based on drug class, the Prostacyclin and Prostacyclin Analogs "
     "segment is expected to contribute the highest share of the market with 36.6% in 2026"),
    (None, "Air Ambulance Services Market", "Service Type Insights (Revenue, USD Bn, 2021 - 2033)"),
]


def selftest(verbose: bool = False) -> bool:
    bad = []
    for want, market, sent in SELFTEST:
        got, why = classify(sent, "", market, "Regional Insights")
        if got != want:
            bad.append((want, got, why, sent))
    for want, got, why, sent in bad:
        print(f"[selftest] FAIL expected {want}, got {got} ({why}): {sent[:120]}")
    if verbose or bad:
        print(f"[selftest] {len(SELFTEST) - len(bad)}/{len(SELFTEST)} rule checks passed")
    return not bad


# --------------------------------------------------------------- prompts ----
BLIND_SYS = (
    "You verify the dates of events cited in a market research report on the market named at the top. Use the "
    "market name to identify the right company, product, approval or deal (e.g. a drug approval for that "
    "disease, a device launch in that industry). In each numbered event the date is "
    "hidden as [DATE1], [DATE2] ... (context sentences may hide dates as [D]). Using primary sources -- company "
    "press releases, regulators (FDA, EMA, NMPA, PMDA, CDSCO ...), filings, reputable news -- find when each "
    "event actually happened. Never use market research publishers as a source. For each event: found = yes "
    "(it happened as described) | partly (a similar event happened but a detail differs: company, product, "
    "action, regulator, country) | no (no source describes it). dates = the real date for each placeholder as "
    "YYYY-MM-DD, YYYY-MM or YYYY, only as precise as the source states. related = other dates of the same event "
    "(announced, completed, effective, published), as 'YYYY-MM-DD announced; YYYY-MM-DD completed'. differs = "
    "for partly, what is different. source = publisher, title and date. url = the link to that source page, "
    "only a URL you actually found. Leave a date empty if no source states it; never guess. Compact JSON only: "
    '{"results":[{"n":1,"found":"yes|partly|no","dates":{"DATE1":""},"related":"","differs":"","source":"","url":""}]}')

CONFIRM_SYS = (
    "You settle date disputes about events cited in a market research report on the market named at the top; "
    "use the market name to identify the right company, product or deal. For each numbered item, the "
    "report's sentence and a date proposed by another check are given. Using primary sources (company press "
    "releases, regulators, filings, reputable news; never market research publishers) say when the event "
    "happened. verdict = report (the report's date is right) | proposed (the proposed date is right) | other "
    "(both wrong; give the right one) | not_found (no source describes the event). date = the correct date as "
    "YYYY-MM-DD, YYYY-MM or YYYY. differs = anything else in the sentence that is wrong (company, product, "
    "regulator). source = publisher, title, date. url = the link to that source page, only a URL you actually "
    "found. Never guess. Compact JSON only: "
    '{"results":[{"n":1,"verdict":"report|proposed|other|not_found","date":"","differs":"","source":"","url":""}]}')

LINK_SYS = (
    "You find source links. For each numbered source (publisher, title, date) cited for an event in a market "
    "research report on the market named in its brackets, search for that exact page and give its URL: the "
    "publisher's own page (press release, regulator notice, filing, journal article) or a reputable news "
    "report of it. Give the full URL of that specific page, with its path -- never just the website's homepage "
    "or domain. Only give a URL that appears in your search results; never build one from a pattern. "
    "Leave url empty if you cannot find the page. Compact JSON only: "
    '{"results":[{"n":1,"url":""}]}')
REWRITE_SYS = (
    "You correct sentences of market research reports, each on the market named in its brackets. Each numbered item gives "
    "a sentence from the report, what a fact-check found to be wrong with it, and the source of the real event. "
    "Using primary sources (company press releases, regulators, filings, reputable news; never market research "
    "publishers), rewrite the sentence so every fact in it is right, changing as little as possible: keep the "
    "same sentence structure, wording, tone and length, and write any date in the same style as the original "
    "(e.g. 'In March 2021,' stays 'In <Month Year>,'; a year-only date stays year-only). Change only the wrong "
    "parts (date, company, product, regulator, action, country, number). rewrite = the whole corrected sentence. "
    "changed = a short list of what you changed. If the event did not happen as written, rewrite the sentence "
    "around the closest verified fact instead (the real date, company, product or status -- e.g. 'X launched Y "
    "in 2021' -> 'X has offered Y since at least 2013'), still in the same style. Leave rewrite empty only if "
    "nothing in the sentence can be verified, and say why in changed. Never guess. Compact JSON only: "
    '{"results":[{"n":1,"rewrite":"","changed":""}]}')
SYSTEMS = {"blind": BLIND_SYS, "confirm": CONFIRM_SYS, "link": LINK_SYS, "rewrite": REWRITE_SYS}
_NONE = re.compile(r"^\s*(?:none|n/?a|no|-|nothing)?\.?\s*$", re.I)


def needs_rewrite(x: dict) -> bool:
    """WRONG DETAILS always; NOT FOUND only when the check said what differs."""
    if x["verdict"] == "WRONG DETAILS":
        return True
    return x["verdict"] == "NOT FOUND" and any(not _NONE.match(d["differs"] or "") for d in x["dates"])


def rewrite_item(x: dict) -> str:
    wrong = "; ".join(dict.fromkeys(
        t for d in x["dates"] for t in (d["differs"], d["note"]) if t and not _NONE.match(t)))
    src = "; ".join(dict.fromkeys(d["source"] for d in x["dates"] if d["source"]))
    return f'Sentence: "{x["sentence"]}" | Wrong: {wrong[:500]}' + (f" | Source: {src[:200]}" if src else "")


def blind_item(e: dict) -> str:
    return (f"Context: {e['context']}\n   Event: {e['masked']}" if e["context"] else e["masked"])


def confirm_item(e: dict, slot: dict) -> str:
    return f"Report: \"{e['sentence']}\" | Proposed: {slot['proposed']} for \"{slot['text']}\""


def _fits(system: str, body: str) -> bool:
    return len(urllib.parse.quote_plus(system + "\n\n" + body)) + 450 <= URL_BUDGET


def pack(system: str, header: str, items: list[tuple[str, str]],
         most: int = MAX_PER_QUERY) -> list[list[tuple[str, str]]]:
    """Group (key, text) items into queries that fit the URL budget."""
    out, cur = [], []
    body = lambda xs: header + "\n" + "\n".join(f"{i}. {t}" for i, (_, t) in enumerate(xs, 1))
    for it in items:
        if cur and (len(cur) >= most or not _fits(system, body(cur + [it]))):
            out.append(cur)
            cur = []
        cur.append(it)
    if cur:
        out.append(cur)
    return [[*q] for q in out]


# --------------------------------------------------------------- worker ----

_OFFLINE = re.compile(r"ERR_INTERNET_DISCONNECTED|ERR_NAME_NOT_RESOLVED|ERR_NETWORK_CHANGED|ERR_CONNECTION_RESET|"
                      r"ERR_ADDRESS_UNREACHABLE|ERR_PROXY_CONNECTION_FAILED|getaddrinfo failed")


def worker(args) -> int:
    fc._load_cq_env()
    os.environ["GOOGLE_AI_MODE_PROFILE_DIR"] = str(fc.CQ_ROOT / "data" / f"ai_mode_batch_{args.slot:02d}")
    os.environ["GOOGLE_AI_MODE_BROWSER"] = "chromium"
    os.environ["GOOGLE_AI_MODE_ENABLED"] = "true"
    sys.path.insert(0, str(fc.CQ_ROOT / "src"))
    from vendor_intel.scraping import google_ai_mode as aim

    jobs = json.loads(Path(args.jobs).read_text(encoding="utf-8"))
    out = Path(args.out)
    done = fc._read(out)
    try:
        for j in jobs:
            system = SYSTEMS[j["kind"]]
            user = j["header"] + "\n" + "\n".join(f"{i}. {t}" for i, (_, t) in enumerate(j["items"], 1))
            for wait in range(31):                # internet down: wait for it (up to 30 min), never skip the job
                try:
                    res = aim.chat_json(system, user, require_key="results")
                    got = [x for x in (res or {}).get("results") or [] if isinstance(x, dict)]
                    err = None
                    break
                except Exception as e:  # noqa: BLE001
                    err = e
                    if not _OFFLINE.search(str(e)) or wait == 30:
                        break
                    print("internet down, waiting 60 s", flush=True)
                    time.sleep(60)
            if err is not None:
                print("failed", j["kind"], err, flush=True)
                continue
            byn = {}
            for k, x in enumerate(got, 1):
                n = str(x.get("n") or k).strip()
                byn[int(n) if n.isdigit() else k] = x
            for i, (key, _) in enumerate(j["items"], 1):
                if i in byn:
                    done.setdefault(key, {})[j["kind"]] = byn[i]
            fc._write(out, done)
            print("saved", j["kind"], len(j["items"]), flush=True)
    finally:
        try:
            aim.close_session()
        except Exception:  # noqa: BLE001
            pass
    return 0


def merge_leftovers() -> None:
    """Move every browser's saved answers (out_N.json) into RESULTS -- also those
    of an interrupted run -- and file second-check answers under their event."""
    res = fc._read(RESULTS)
    outs = sorted(WORK.glob("out_*.json"))
    for of in outs:
        for k, v in fc._read(of).items():
            res.setdefault(k, {}).update(v)
    for key in [k for k in res if "|" in k]:          # "id|confirmN" / "id|linkN" -> res[id][slot]
        eid, slot = key.split("|", 1)
        v = res[key]
        res.setdefault(eid, {})[slot] = next(iter(v.values())) if isinstance(v, dict) and len(v) == 1 else v
        del res[key]
    fc._write(RESULTS, res)
    for of in outs:                                    # only once the merge is safely on disk
        of.unlink()


def dispatch(jobs: list[dict], browsers: int, slot_start: int, stagger: float) -> None:
    """Run jobs on N browsers (subprocesses), then merge their answers into RESULTS."""
    merge_leftovers()
    if not jobs:
        return
    n = min(browsers, len(jobs))
    procs, outs = [], []
    for i in range(n):
        jf, of = WORK / f"jobs_{i + 1}.json", WORK / f"out_{i + 1}.json"
        fc._write(jf, jobs[i::n])
        outs.append(of)
        log = (WORK / f"browser_{i + 1}.log").open("a", encoding="utf-8")
        procs.append(subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "worker", "--slot", str(slot_start + i),
             "--jobs", str(jf), "--out", str(of)], cwd=str(fc.CQ_ROOT), stdout=log, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(HERE)}))
        print(f"  browser {i + 1} (slot {slot_start + i}): {len(jobs[i::n])} quer(ies)", flush=True)
        if i < n - 1:
            time.sleep(stagger)
    for p in procs:
        p.wait()
    merge_leftovers()


# ------------------------------------------------------------- verdicts ----

def slot_key(e: dict, i: int) -> str:
    return f"{e['id']}#{i}"


def first_pass(e: dict, res: dict) -> list[dict]:
    """Per date in the sentence: comparison against the blind answer."""
    b = (res.get(e["id"]) or {}).get("blind") or {}
    found = str(b.get("found") or "").lower()
    dates = b.get("dates") if isinstance(b.get("dates"), dict) else {}
    related = [parse_found(x) for x in re.findall(r"(?:19|20)\d\d(?:-\d{1,2}){0,2}", str(b.get("related") or ""))]
    bad_src = fc.bad_source_rx().search(str(b.get("source") or ""))
    out = []
    for i, c in enumerate(e["dates"], 1):
        f = parse_found(dates.get(f"DATE{i}") or (dates.get("DATE1") if len(e["dates"]) == 1 else ""))
        kind, note = compare(c, f)
        if kind != "match" and any(compare(c, r)[0] == "match" for r in related if r):
            kind, note = "match", "matches a related date of the event: " + str(b.get("related"))[:120]
        out.append({"i": i, "claimed": c, "found": f, "kind": kind, "note": note,
                    "status": found or "no answer", "bad_source": bool(bad_src)})
    return out


def needs_confirm(e: dict, slots: list[dict]) -> list[dict]:
    return [s for s in slots if s["status"] in ("no", "partly", "no answer") or s["kind"] != "match" or s["bad_source"]]


def final(e: dict, res: dict) -> dict:
    """The verdict for one event (worst of its dates)."""
    rec = res.get(e["id"]) or {}
    b = rec.get("blind") or {}
    slots = first_pass(e, res)
    rows = []
    for s in slots:
        conf = rec.get(f"confirm{s['i']}") or {}
        cv = str(conf.get("verdict") or "").lower()
        cf = parse_found(conf.get("date"))
        c, f = s["claimed"], s["found"]
        verdict, correct, note, single = "", None, s["note"], False
        differs = str(conf.get("differs") or b.get("differs") or "").strip()
        if s["status"] == "partly" and conf:
            # The source describes a DIFFERENT event (other company / product /
            # outcome): its date belongs to that event, so the date is not
            # swapped -- the sentence needs an analyst.
            rows.append({"claimed": c["text"], "verdict": "WRONG DETAILS", "correct_date": "", "correct_obj": None,
                         "note": "the event as written does not match the source"
                                 + (f"; the closest real event is dated {fmt_found(f)}" if f else ""),
                         "differs": differs, "source": str(conf.get("source") or b.get("source") or "")})
            continue
        if s["kind"] == "match" and s["status"] == "yes" and not s["bad_source"]:
            verdict = "CORRECT"
        elif not conf:
            verdict = "PENDING"                            # second check had no answer: asked again next run
        elif cv == "report" or (cf and compare(c, cf)[0] == "match" and cv != "not_found"):
            verdict = "CORRECT"
            note = "confirmed on second check" + (f" (first check said {fmt_found(f)})" if f and s["kind"] != "match" else "")
        elif cv == "not_found" and (s["status"] in ("no", "no answer") or not f):
            verdict = "NOT FOUND"
            note = "no source found for this event in two searches"
        elif cv in ("proposed", "other") and cf and f and compare({**c, "range": None, "y": f["y"], "m": f.get("m"),
                                                                   "d": f.get("d")}, cf)[0] == "match":
            verdict, correct = "WRONG DATE", cf            # both checks agree on the same other date
        # The checks disagree: the second check (it saw the report's date and the
        # first answer, and searched again) decides.
        elif cv == "not_found" or not (cf or (cv == "proposed" and f)):
            verdict = "NOT FOUND"
            note = ("second check found no source for this event"
                    + (f" (first check said {fmt_found(f)})" if f else ""))
        else:
            verdict, correct = "WRONG DATE", cf or f
            single = True
            note = ("date from the second check" + (f" (first check said {fmt_found(f)})" if f and cf else
                                                    " (first check found no date)" if cf else ""))
        if verdict == "CORRECT" and (s["status"] == "partly" or differs) and differs.lower() not in ("", "none", "n/a"):
            verdict = "WRONG DETAILS"
        rows.append({"claimed": c["text"], "verdict": verdict,
                     "correct_date": fmt_found(correct) if correct else "", "correct_obj": correct,
                     "note": note, "differs": differs, "single_check": single,
                     "source": str(conf.get("source") or b.get("source") or "")})
    srcs = rec.get("link_sources") or []
    for s, r in zip(slots, rows):
        conf = rec.get(f"confirm{s['i']}") or {}
        url = str(conf.get("url") or b.get("url") or "").strip() if r["source"] else ""
        if r["source"] in srcs:
            k = srcs.index(r["source"])
            url = str((rec.get(f"link{k}") or {}).get("url") or url).strip()
        r["url"] = url if url.startswith("http") else ""
        r["url_status"] = (rec.get("url_status") or {}).get(r["url"], "") if r["url"] else ""
    order = ["WRONG DATE", "WRONG DETAILS", "NOT FOUND", "NEEDS REVIEW", "PENDING", "CORRECT"]
    worst = min((r["verdict"] for r in rows), key=order.index)
    corrected = e["sentence"]
    spans = date_spans(e["sentence"])
    for s, r, m in sorted(zip(slots, rows, spans), key=lambda t: -t[2].start()):
        if r["verdict"] == "WRONG DATE" and r["correct_obj"]:
            new = restyle(s["claimed"], r["correct_obj"])
            corrected = corrected[:m.start()] + new + corrected[m.end():]
    if corrected != e["sentence"]:                 # 'late 2025 / early 2026' -> 'January 2025 / January 2025' -> one
        corrected = re.sub(r"\b((?:[A-Z][a-z]+ )?(?:\d{1,2}, )?(?:19|20)\d\d)\s*(?:/|-|–|to|or)\s*\1\b", r"\1",
                           corrected)
    if worst == "WRONG DATE":
        corrected = re.sub(r"\bOn ((?:January|February|March|April|May|June|July|August|September|October|"
                           r"November|December) \d{4})", r"In \1", corrected)
    future = [d["text"] for d in e["dates"]
              if dt.date(d["y"], d["m"] or 1, d["d"] or 1) > TODAY]
    corrected = corrected if corrected != e["sentence"] else ""
    out = {**{k: e[k] for k in ("id", "report", "field", "section", "sentence")}, "verdict": worst,
           "dates": rows, "corrected": corrected, "future_date": future, "replace_by": "", "replace_note": ""}
    # "To be replaced by": wrong date -> the same sentence with only the date fixed;
    # wrong details / not found with a 'differs' -> the minimal rewrite from the rewrite stage.
    if worst == "WRONG DATE":
        out["replace_by"], out["replace_note"] = corrected, "date corrected" if corrected else ""
    elif needs_rewrite(out):
        rw = rec.get("rewrite") or {}
        new = re.sub(r"\s+", " ", str(rw.get("rewrite") or "")).strip().strip('"')
        out["replace_by"] = new if new and new != e["sentence"] else ""
        ch = rw.get("changed") or ""
        out["replace_note"] = ("; ".join(map(str, ch)) if isinstance(ch, list) else str(ch)).strip()
    return out


# ----------------------------------------------------------------- run ----

def run(args) -> int:
    WORK.mkdir(exist_ok=True)
    if not selftest():
        print("[events] STOPPED: the event rules fail their self-test (see above) -- no query was sent")
        return 3
    reports = fc.pick(fc.load_reports(), args.reports)
    events = [e for r in reports for e in extract(r)[0]]
    merge_leftovers()                              # resume: keep answers of an interrupted run
    res = fc._read(RESULTS)
    names = {r["key"]: r["name"] for r in reports}
    # Stage 2: blind date search
    todo = [e for e in events if "blind" not in (res.get(e["id"]) or {})]
    jobs = []
    for rk in dict.fromkeys(e["report"] for e in todo):
        items = [(e["id"], blind_item(e)) for e in todo if e["report"] == rk]
        hdr = f"Market: {names[rk]}. Events cited in a report on this market:"
        jobs += [{"kind": "blind", "header": hdr, "items": q} for q in pack(BLIND_SYS, hdr, items)]
    print(f"[events] {len(events)} event(s) in {len(reports)} report(s); blind search: {len(todo)} event(s), "
          f"{len(jobs)} quer(ies)", flush=True)
    dispatch(jobs, args.browsers, args.slot_start, args.stagger)
    res = fc._read(RESULTS)
    # Stage 4: second check for every mismatch / not-found date
    items = []
    for e in events:
        if "blind" not in (res.get(e["id"]) or {}):
            continue
        for s in needs_confirm(e, first_pass(e, res)):
            if f"confirm{s['i']}" in (res.get(e["id"]) or {}):
                continue
            proposed = fmt_found(s["found"]) or "no date found"
            items.append((e["report"], (f"{e['id']}|confirm{s['i']}",
                                        confirm_item(e, {"proposed": proposed, "text": s["claimed"]["text"]}))))
    jobs = []
    for rk in dict.fromkeys(rk for rk, _ in items):
        hdr = f"Market: {names[rk]}. Events cited in a report on this market:"
        jobs += [{"kind": "confirm", "header": hdr, "items": q}
                 for q in pack(CONFIRM_SYS, hdr, [it for k, it in items if k == rk])]
    print(f"[events] second check: {len(items)} date(s), {len(jobs)} quer(ies)", flush=True)
    if jobs:
        dispatch(jobs, args.browsers, args.slot_start, args.stagger)
    # Stage 6: a link for every source shown in the report, then test each link.
    # user 2026-11-25 "search 10 or 15 at a time, faster": a NEW source goes in a search of
    # args.link_batch (12) mixing markets (most markets have only 2-3 sources; the market is on each
    # line). 12 at once gave a homepage for ~21% (vs ~4% at 6 per market), so a homepage-only answer
    # is asked once more in a small search (4, one market) -- in pass 2 of this same run.
    for _pass in (1, 2):
        again = drop_homepage_links()
        if again:
            print(f"[events] {again} homepage-only link(s): asking again for the exact page "
                  f"(4 per search)", flush=True)
        res = fc._read(RESULTS)
        new, retry = [], []
        for e in events:
            rec = res.get(e["id"]) or {}
            if "blind" not in rec:
                continue
            srcs = [d["source"] for d in final(e, res)["dates"] if d["source"] and not d["url"]]
            rec["link_sources"] = list(dict.fromkeys((rec.get("link_sources") or []) + srcs))
            for k, src in enumerate(rec["link_sources"]):
                if f"link{k}" in rec:
                    continue
                if rec.get(f"link{k}_retried"):
                    retry.append((e["report"], (f"{e['id']}|link{k}", f"{src} -- cited for: "
                                                f"{e['sentence'][:160]} [market: {names[e['report']]}]")))
                else:
                    new.append((e["report"], (f"{e['id']}|link{k}", f"{src} -- cited for: "
                                              f"{e['sentence'][:130]} [market: {names[e['report']]}]")))
        fc._write(RESULTS, res)
        jobs = []
        for rk in dict.fromkeys(rk for rk, _ in retry):
            hdr = f"Market: {names[rk]}. Sources:"
            jobs += [{"kind": "link", "header": hdr, "items": q}
                     for q in pack(LINK_SYS, hdr, [it for k, it in retry if k == rk], most=4)]
        hdr = "Sources (the market of each is in brackets):"
        jobs += [{"kind": "link", "header": hdr, "items": q}
                 for q in pack(LINK_SYS, hdr, [it for _, it in new], most=args.link_batch)]
        print(f"[events] source links (pass {_pass}): {len(new)} new source(s), {len(retry)} retried, "
              f"{len(jobs)} quer(ies)", flush=True)
        if not jobs:
            break
        dispatch(jobs, args.browsers, args.slot_start, args.stagger)
    # Stage 7: "To be replaced by" -- a minimal correct rewrite for wrong-details / not-found-with-differs
    again = drop_empty_rewrites()
    if again:
        print(f"[events] {again} rewrite(s) came back empty: asking once more", flush=True)
    res = fc._read(RESULTS)
    items = []
    for e in events:
        if "blind" not in (res.get(e["id"]) or {}) or "rewrite" in res[e["id"]]:
            continue
        x = final(e, res)
        if needs_rewrite(x):
            # 2026-11-25: one market per search gave ~1.9 sentences a search (most markets have 1-2
            # to correct); the market now goes on each item so a search mixes markets, still
            # args.rewrite_batch (3) sentences a search
            items.append((e["report"], (f"{e['id']}|rewrite",
                                        f"[market: {names[e['report']]}] {rewrite_item(x)}")))
    hdr = "Sentences to correct (the market of each is in brackets):"
    jobs = [{"kind": "rewrite", "header": hdr, "items": q}
            for q in pack(REWRITE_SYS, hdr, [it for _, it in items], most=args.rewrite_batch)]
    print(f"[events] rewrites: {len(items)} sentence(s), {len(jobs)} quer(ies)", flush=True)
    if jobs:
        dispatch(jobs, args.browsers, args.slot_start, args.stagger)
    check_links(events)
    rc = report(args)
    misses = coverage()                    # every dated sentence of every collateral, every run
    return 2 if misses else rc


def is_homepage(url: str) -> bool:
    """A bare domain proves nothing about the event: not a source page."""
    p = urllib.parse.urlparse(url.split()[0] if url else "")
    return not p.path.strip("/") and not p.query


def drop_empty_rewrites() -> int:
    """Forget an empty rewrite answer once, so the rewrite stage asks again."""
    res, n = fc._read(RESULTS), 0
    for rec in res.values():
        rw = rec.get("rewrite")
        if isinstance(rw, dict) and not str(rw.get("rewrite") or "").strip() and not rec.get("rewrite_retried"):
            del rec["rewrite"]
            rec["rewrite_retried"] = True
            n += 1
    fc._write(RESULTS, res)
    return n


def drop_homepage_links() -> int:
    """Forget link answers that were only a homepage, once, so the link stage
    asks for them again with the stricter prompt."""
    res, n = fc._read(RESULTS), 0
    for rec in res.values():
        for k in range(len(rec.get("link_sources") or [])):
            url = str((rec.get(f"link{k}") or {}).get("url") or "")
            if url and is_homepage(url) and not rec.get(f"link{k}_retried"):
                del rec[f"link{k}"]
                rec[f"link{k}_retried"] = True
                n += 1
    fc._write(RESULTS, res)
    return n


_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/124.0 Safari/537.36")


def _probe(url: str) -> str:
    """ok (page opens) | blocked (site refuses robots; the link may still work) | dead."""
    import ssl
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "text/html,*/*"})
    try:
        with urllib.request.urlopen(req, timeout=15, context=ssl.create_default_context()) as r:
            return "ok" if r.status < 400 else "dead"
    except urllib.error.HTTPError as e:
        return "dead" if e.code in (404, 410) else "blocked"
    except ssl.SSLError:
        return "blocked"
    except Exception as e:  # noqa: BLE001 -- DNS failure, refused, timeout
        return "dead" if "getaddrinfo" in str(e) or "Name or service" in str(e) else "blocked"


def check_links(events: list[dict]) -> None:
    """Open every link once. A link that does not exist (404 / no such host) is
    most likely invented; the report then shows a search link instead."""
    from concurrent.futures import ThreadPoolExecutor
    res = fc._read(RESULTS)
    want: dict[str, list[str]] = {}
    for e in events:
        rec = res.get(e["id"]) or {}
        for d in final(e, res)["dates"]:
            if d["url"] and d["url"] not in (rec.get("url_status") or {}):
                want.setdefault(d["url"], []).append(e["id"])
    if not want:
        return
    if _probe("https://www.google.com/") != "ok":      # offline: every link would look dead
        print("[events] no internet: link test skipped (runs again next time)", flush=True)
        return
    print(f"[events] testing {len(want)} link(s)", flush=True)
    with ThreadPoolExecutor(16) as ex:
        status = dict(zip(want, ex.map(_probe, want)))
    for url, ids in want.items():
        for i in ids:
            res[i].setdefault("url_status", {})[url] = status[url]
    fc._write(RESULTS, res)
    c = {k: sum(1 for v in status.values() if v == k) for k in ("ok", "blocked", "dead")}
    print(f"[events] links: {c['ok']} open, {c['blocked']} refuse robots (kept), {c['dead']} dead (replaced)",
          flush=True)


# -------------------------------------------------------------- report ----
PILL = {"CORRECT": "#0e9384", "WRONG DATE": "#d92d20", "WRONG DETAILS": "#dc6803", "NOT FOUND": "#7a5af8",
        "NEEDS REVIEW": "#667085", "PENDING": "#98a2b3"}


def write_csv(path: Path, rows: list[dict]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["report", "market", "section", "verdict", "sentence", "date in report", "verified date",
                    "to be replaced by", "what was changed", "what differs", "note",
                    "source", "source link", "link status", "future date"])
        for x in rows:
            for d in x["dates"]:
                w.writerow([x["report"], x["name"], x["section"], d["verdict"], x["sentence"], d["claimed"],
                            d["correct_date"], x["replace_by"], x["replace_note"],
                            d["differs"], d["note"], d["source"],
                            d.get("url", "") if d.get("url_status") != "dead" else "", d.get("url_status", ""),
                            "; ".join(x["future_date"])])


def report(args) -> int:
    WORK.mkdir(exist_ok=True)
    reports = fc.load_reports()                        # always the whole set, even after a --reports run
    res = fc._read(RESULTS)
    allrows, vague_all = [], []
    for r in reports:
        ev, vague = extract(r)
        if not any(e["id"] in res for e in ev):
            continue
        allrows += [{**final(e, res), "name": r["name"]} for e in ev]
        vague_all += [{**v, "name": r["name"]} for v in vague]
    fc._write(WORK / "event_check.json", allrows)
    write_csv(WORK / "event_check.csv", allrows)
    # Corrections for `factcheck_collaterals.py apply`: confirmed wrong dates only.
    # A gap of 2+ years more likely means another event was matched -> by hand.
    fixes, manual = [], []
    for x in allrows:
        if x["verdict"] != "WRONG DATE" or not x["corrected"]:
            continue
        gaps = []
        for d in x["dates"]:
            if d["verdict"] == "WRONG DATE" and d["correct_obj"]:
                c, f = parse_date(d["claimed"]), d["correct_obj"]
                gap = abs(c["y"] - f["y"])
                same_month = bool(c["m"] and c["m"] == f.get("m"))
                gaps.append(gap if gap >= 3 or (gap == 2 and not same_month) else 0)
        entry = {"report": x["report"], "field": x["field"], "find": x["sentence"], "replace": x["corrected"],
                 "reason": "Event date fact-check: " + "; ".join(f"{d['claimed']} -> {d['correct_date']}"
                                                                for d in x["dates"] if d["verdict"] == "WRONG DATE"),
                 "source": "; ".join(dict.fromkeys(d["source"] for d in x["dates"] if d["source"]))[:300]}
        one = any(d.get("single_check") for d in x["dates"] if d["verdict"] == "WRONG DATE")
        if one:
            entry["reason"] += " (date from the second check only)"
        (manual if max(gaps or [0]) or one else fixes).append(entry)
    rewrites = [{"report": x["report"], "field": x["field"], "verdict": x["verdict"], "find": x["sentence"],
                 "replace": x["replace_by"], "changed": x["replace_note"]}
                for x in allrows if x["verdict"] != "WRONG DATE" and x["replace_by"]]
    fc._write(WORK / "event_review.json", {"corrections": fixes, "check_by_hand": manual,
                                           "suggested_rewrites": rewrites})
    counts = {k: sum(1 for x in allrows if x["verdict"] == k) for k in PILL}
    esc = lambda s: H.escape(str(s or ""))

    def mark(sentence: str, rows: list[dict]) -> str:
        out, last = [], 0
        for m, d in zip(date_spans(sentence), rows):
            col = PILL[d["verdict"]]
            out += [esc(sentence[last:m.start()]),
                    f'<b style="color:{col};border-bottom:2px solid {col}">{esc(m.group())}</b>']
            last = m.end()
        return "".join(out) + esc(sentence[last:])

    def render(allrows: list[dict], vague_all: list[dict], title: str, back: str = "") -> str:
        counts = {k: sum(1 for x in allrows if x["verdict"] == k) for k in PILL}
        trs = []
        for n, x in enumerate(allrows, 1):
            trs.append(row_html(n, x))
        vag = "".join(f"<li><b>{esc(v['report'])}</b> [{esc(v['section'])}] {esc(v['sentence'])}</li>" for v in vague_all)
        chips = "".join(f'<button class="chip" data-f="{k}" style="--c:{c}">{k} <b>{counts[k]}</b></button>'
                        for k, c in PILL.items() if counts[k])
        return page_html(title, back, allrows, vague_all, trs, vag, chips)

    def row_html(n: int, x: dict) -> str:
        d0 = x["dates"]
        if x["replace_by"]:
            rb = (f'<div class="rb">{esc(x["replace_by"])}</div>'
                  + (f'<div class="nt">{esc(x["replace_note"])}</div>' if x["replace_note"] else ""))
        elif needs_rewrite(x):
            rb = f'<div class="nt">no fix found{": " + esc(x["replace_note"]) if x["replace_note"] else ""}</div>'
        else:
            rb = ""
        detail = "".join(
            f'<div class="d"><span class="pill" style="background:{PILL[d["verdict"]]}">{esc(d["verdict"])}</span> '
            f'{esc(d["claimed"])}' + (f' &rarr; <b>{esc(d["correct_date"])}</b>' if d["correct_date"] and d["verdict"] != "CORRECT" else "")
            + (f'<div class="nt">{esc(d["note"])}</div>' if d["note"] else "")
            + (f'<div class="nt"><b>Differs:</b> {esc(d["differs"])}</div>' if d["differs"] else "") + "</div>"
            for d in d0)
        fut = f'<div class="warn">Date is in the future ({esc(", ".join(x["future_date"]))})</div>' if x["future_date"] else ""
        def link(d):
            q = urllib.parse.quote_plus(re.sub(r"\s+", " ", d["source"])[:200])
            if d.get("url") and d.get("url_status") != "dead" and is_homepage(d["url"]):
                return (f'{esc(d["source"])} <a class="srch" href="{esc(d["url"])}" target="_blank" rel="noopener">'
                        f'site&nbsp;&#8599;</a> <a class="srch" href="https://www.google.com/search?q={q}" '
                        f'target="_blank" rel="noopener">search&nbsp;&#8599;</a>')
            if d.get("url") and d.get("url_status") != "dead":
                return f'<a href="{esc(d["url"])}" target="_blank" rel="noopener">{esc(d["source"])}</a>'
            return (f'{esc(d["source"])} <a class="srch" href="https://www.google.com/search?q={q}" target="_blank" '
                    f'rel="noopener">search&nbsp;&#8599;</a>')
        src = "<br>".join(dict.fromkeys(link(d) for d in d0 if d["source"]))
        return (f'<tr data-v="{esc(x["verdict"])}"><td>{n}</td><td><div class="rk">{esc(x["report"])}</div>'
                f'{esc(x["section"])}</td><td>{mark(x["sentence"], d0)}{fut}</td><td>{detail}</td>'
                f'<td class="rbc">{rb}</td><td class="src">{src}</td></tr>')

    def page_html(title, back, allrows, vague_all, trs, vag, chips) -> str:
        return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{esc(title)}</title>
<style>body{{font:14px/1.5 "Segoe UI",system-ui,Arial,sans-serif;margin:0;background:#f5f6f8;color:#1c2230}}
.wrap{{max-width:1400px;margin:auto;padding:24px}}h1{{margin:0 0 4px;font-size:22px}}.sub{{color:#667085}}
.chips{{margin:16px 0;display:flex;gap:8px;flex-wrap:wrap}}.chip{{border:1px solid #d0d5dd;background:#fff;border-radius:999px;
padding:5px 12px;cursor:pointer;font:inherit}}.chip b{{color:var(--c)}}.chip.on{{background:var(--c);color:#fff;border-color:var(--c)}}
.chip.on b{{color:#fff}}table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e4e7ec;border-radius:10px}}
th,td{{padding:10px 12px;border-bottom:1px solid #eaecf0;vertical-align:top;text-align:left}}th{{background:#f9fafb;font-size:12px;
text-transform:uppercase;color:#667085;letter-spacing:.04em}}td:nth-child(1){{color:#98a2b3;width:28px}}td:nth-child(2){{width:150px;color:#475467}}
td:nth-child(4){{width:260px}}.rbc{{width:330px}}
.rb{{background:#ecfdf3;border-left:3px solid #0e9384;padding:6px 10px;border-radius:4px}}.rk{{font-weight:700;color:#1c2230}}.pill{{color:#fff;border-radius:999px;padding:1px 8px;font-size:11.5px;font-weight:700}}
.d{{margin-bottom:6px}}.nt{{color:#667085;font-size:12.5px;margin-top:2px}}.fix{{margin-top:8px;background:#ecfdf3;border-left:3px solid #0e9384;
padding:6px 10px;border-radius:4px}}.fix span{{font-weight:700;color:#0e9384}}.warn{{margin-top:6px;color:#b54708;font-size:12.5px;font-weight:600}}
.src{{font-size:12.5px;color:#475467;width:260px}}.src a{{color:#1f5eff}}.src a.srch{{color:#98a2b3;font-size:11.5px}}details{{margin-top:22px;background:#fff;border:1px solid #e4e7ec;border-radius:10px;padding:12px 16px}}
summary{{cursor:pointer;font-weight:600}}</style></head><body><div class="wrap">
{back}<h1>{esc(title)}</h1><div class="sub">{len(allrows)} event(s) in {len({x['report'] for x in allrows})} collateral(s) &middot;
checked with Google AI Mode (blind date search + second check on every mismatch) &middot; generated {dt.datetime.now():%Y-%m-%d %H:%M}.
Verdicts are leads for an analyst; when the two searches disagree, the second search decides (noted under the verdict).</div>
<div class="chips"><button class="chip on" data-f="" style="--c:#1c2230">All <b>{len(allrows)}</b></button>{chips}</div>
<table><thead><tr><th>#</th><th>Report / section</th><th>Event as written in the collateral</th><th>Verdict per date</th><th>To be replaced by</th><th>Source</th></tr></thead>
<tbody>{''.join(trs)}</tbody></table>
<details><summary>Dated sentences too vague to check ({len(vague_all)}) &mdash; no named company, product or body</summary><ul>{vag}</ul></details>
</div><script>document.querySelectorAll('.chip').forEach(b=>b.onclick=()=>{{document.querySelectorAll('.chip').forEach(x=>x.classList.toggle('on',x===b));
document.querySelectorAll('tbody tr').forEach(t=>t.style.display=!b.dataset.f||t.dataset.v===b.dataset.f?'':'none')}})</script></body></html>"""

    (WORK / "event_check.html").write_text(render(allrows, vague_all, "Event date fact-check"), encoding="utf-8")
    # Collateral-wise output: events/collaterals/<report>_<market>.html + .csv, and index.html
    cdir = WORK / "collaterals"
    cdir.mkdir(exist_ok=True)
    for old in list(cdir.glob("*.html")) + list(cdir.glob("*.csv")):
        old.unlink()
    names = {r["key"]: r["name"] for r in reports}
    idx = []
    for key in dict.fromkeys(x["report"] for x in allrows):
        rows = [x for x in allrows if x["report"] == key]
        base = f"{key}_{re.sub(r'[^A-Za-z0-9]+', '_', names.get(key, '')).strip('_')[:70]}"
        back = '<div class="sub"><a href="index.html">&larr; all collaterals</a></div>'
        (cdir / f"{base}.html").write_text(
            render(rows, [v for v in vague_all if v["report"] == key], f"{key} {names.get(key, '')}", back),
            encoding="utf-8")
        write_csv(cdir / f"{base}.csv", rows)
        c = {k: sum(1 for x in rows if x["verdict"] == k) for k in PILL}
        idx.append((key, names.get(key, ""), base, len(rows), c))
    no_events = [r for r in reports if r["key"] not in {k for k, *_ in idx}]
    th = "".join(f'<th style="color:{c}">{k.title()}</th>' for k, c in PILL.items() if k not in ("PENDING", "NEEDS REVIEW"))
    body = "".join(
        f'<tr><td>{esc(k)}</td><td><a href="{esc(b)}.html">{esc(nm)}</a></td><td>{n}</td>'
        + "".join(f"<td>{c[v] or ''}</td>" for v in PILL if v not in ("PENDING", "NEEDS REVIEW"))
        + f'<td><a href="{esc(b)}.csv">csv</a></td></tr>' for k, nm, b, n, c in idx)
    body += "".join(f"<tr><td>{esc(r['key'])}</td><td>{esc(r['name'])}</td><td>0</td>"
                    + "<td></td>" * (len(PILL) - 1) + "</tr>" for r in no_events)
    (cdir / "index.html").write_text(
        f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Event check by collateral</title>
<style>body{{font:14px/1.5 "Segoe UI",system-ui,Arial,sans-serif;margin:0;background:#f5f6f8;color:#1c2230}}
.wrap{{max-width:1100px;margin:auto;padding:24px}}table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e4e7ec}}
th,td{{padding:7px 10px;border-bottom:1px solid #eaecf0;text-align:left}}th{{background:#f9fafb;font-size:12px;text-transform:uppercase}}
a{{color:#1f5eff}}input{{padding:6px 10px;width:320px;margin:10px 0;border:1px solid #d0d5dd;border-radius:6px}}</style></head>
<body><div class="wrap"><h1>Event check by collateral</h1>
<div>{len(reports)} collateral(s), {len(allrows)} event(s). <a href="../event_check.html">All events in one table</a> &middot;
<a href="../event_check.csv">all events (csv)</a></div><input placeholder="Filter by report or market" oninput="
for(const t of document.querySelectorAll('tbody tr'))t.style.display=t.textContent.toLowerCase().includes(this.value.toLowerCase())?'':'none'">
<table><thead><tr><th>Report</th><th>Market</th><th>Events</th>{th}<th>File</th></tr></thead><tbody>{body}</tbody></table>
</div></body></html>""", encoding="utf-8")
    counts = {k: sum(1 for x in allrows if x["verdict"] == k) for k in PILL}
    print("[events] " + ", ".join(f"{k.lower()} {v}" for k, v in counts.items() if v)
          + f"  -> {WORK / 'event_check.html'}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["extract", "run", "report", "coverage", "selftest", "worker"])
    ap.add_argument("--reports", default="", help="e.g. F2-203,F3-6 (default: all)")
    ap.add_argument("--browsers", type=int, default=1)
    ap.add_argument("--slot-start", type=int, default=81)
    ap.add_argument("--stagger", type=float, default=10.0)
    ap.add_argument("--rewrite-batch", type=int, default=3, help="sentences per rewrite search")
    ap.add_argument("--link-batch", type=int, default=12, help="sources per source-link search")
    ap.add_argument("--slot", type=int, default=0, help=argparse.SUPPRESS)
    ap.add_argument("--jobs", default="", help=argparse.SUPPRESS)
    ap.add_argument("--out", default="", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.step == "worker":
        return worker(a)
    if a.step == "run":
        return run(a)
    if a.step == "report":
        rc = report(a)
        return 2 if coverage() else rc
    if a.step == "selftest":
        return 0 if selftest(verbose=True) else 3
    if a.step == "coverage":
        ok = selftest(verbose=True)
        return 3 if not ok else (2 if coverage() else 0)
    total = 0
    for r in fc.pick(fc.load_reports(), a.reports):
        ev, vague = extract(r)
        total += len(ev)
        print(f"\n== {r['key']} {r['name']}: {len(ev)} event(s), {len(vague)} too vague")
        for e in ev:
            print(f"  [{', '.join(d['text'] for d in e['dates'])}] {e['masked'][:200]}")
            if e["context"]:
                print(f"       context: {e['context'][:120]}")
        for v in vague:
            print(f"  (vague) {v['sentence'][:160]}")
    print(f"\n[extract] {total} event(s)")
    ok = selftest(verbose=True)
    misses = coverage()
    return 3 if not ok else (2 if misses else 0)


if __name__ == "__main__":
    raise SystemExit(main())
