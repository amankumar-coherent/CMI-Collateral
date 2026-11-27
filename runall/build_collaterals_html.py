"""Build a single self-contained HTML viewer from the Collaterals_Format-*.csv files.

Usage:  python build_collaterals_html.py                  -> Collaterals_Report.html (original CSVs)
        python build_collaterals_html.py --src corrected  -> Collaterals_Report_corrected.html
"""
import argparse
import csv
import glob
import html
import json
import os
import re

csv.field_size_limit(10**9)
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "Collaterals_Report.html")
SITE = "https://www.coherentmarketinsights.com"


def clean(h):
    """Light sanitising + make site-relative links/images absolute."""
    if not h or not h.strip():
        return ""
    h = re.sub(r"<script.*?</script>", "", h, flags=re.S | re.I)
    h = re.sub(r"\son\w+\s*=\s*(\"[^\"]*\"|'[^']*')", "", h, flags=re.I)
    h = re.sub(r'(src|href)="(?:\.\./)+', rf'\1="{SITE}/', h)
    h = re.sub(r'(src|href)="/(?!/)', rf'\1="{SITE}/', h)
    h = re.sub(r"<a\s", '<a target="_blank" rel="noopener" ', h)
    return h.strip()


def text(h):
    return html.unescape(re.sub(r"<[^>]+>", " ", h or "")).replace("\xa0", " ")


NUM = r"(?:USD|US\$)\s*([\d,]+(?:\.\d+)?)\s*(Bn|billion|Mn|million|Tn|trillion)"


def kpis(*blobs):
    t = re.sub(r"\s+", " ", " ".join(text(b) for b in blobs if b))
    out = {}
    vals = re.findall(NUM, t, flags=re.I)
    unit = lambda u: {"b": "Bn", "m": "Mn", "t": "Tn"}[u[0].lower()]
    if len(vals) >= 2:
        out["start"] = f"USD {vals[0][0]} {unit(vals[0][1])}"
        out["end"] = f"USD {vals[1][0]} {unit(vals[1][1])}"
    m = re.search(r"CAGR[^%]{0,60}?([\d.]+)\s*%", t) or re.search(r"([\d.]+)\s*%[^.]{0,30}CAGR", t)
    if m:
        out["cagr"] = m.group(1) + "%"
    return out


def sec(title, body, field):
    body = clean(body)
    return {"title": (title or "").strip(), "html": body, "field": field} if body else None


def common(r, fmt, fname):
    return {
        "id": r["newsId"],
        "format": fmt,
        "file": os.path.basename(fname),
        "name": r.get("keyword", "").strip(),
        "subject": r.get("newsSubject", "").strip(),
        "slug": r.get("CustomName", "").strip(),
        "forecast": r.get("forcastyear", "").strip(),
        "date": r.get("newsDate", "").strip(),
        "metaTitle": r.get("meta_title", "").strip(),
        "metaDesc": r.get("meta_description", "").strip(),
        "metaKeywords": r.get("meta_keywords", "").strip(),
        "isNewFormat": r.get("isNewFormat", "").strip(),
    }


def fmt1(r, fname):
    d = common(r, 1, fname)
    d["prices"] = {k: r.get(k, "") for k in
                   ["Price_SUL", "Price_Multi", "Price_CUL", "Ex_Summary", "Ex_Databook"]}
    d["pages"] = r.get("No_Pages", "")
    d["sections"] = [s for s in [
        sec("Description", r.get("newsLDesc"), "newsLDesc"),
        sec("Report Summary", r.get("summary"), "summary"),
        sec("Market Segmentation", r.get("segmentation"), "segmentation"),
    ] if s]
    d["kpi"] = kpis(r.get("summary"), r.get("newsLDesc"))
    return d


def fmt2(r, fname):
    d = common(r, 2, fname)
    t = lambda k, dflt: (r.get(k) or "").strip() or dflt
    order = [
        ("Overview", "newsLDesc"),
        ("Market Size and Trends", "Market_Size_Trends"),
        ("Key Analyst Takeaways", "Key_Analyst_Takeaways"),
        ("Market Concentration and Competitive Landscape", "Market_Concentration_Comp_Landscape"),
        ("Market Dynamics", "market_dynamics"),
        (t("market_trends_title", "Market Trends"), "market_trends"),
        (t("current_events_impact_title", "Current Events and Their Impact"), "current_events_impact"),
        (t("ai_role_market_title", "Role of AI"), "ai_role_market"),
        ("Segmental Insights", "Segmental_Insights"),
    ]
    secs = [sec(a, r.get(b), b) for a, b in order]
    for i in range(1, 6):
        secs.append(sec(r.get(f"Insight{i}_Header"), r.get(f"Insight{i}_Description"),
                        f"Insight{i}_Description"))
    secs += [sec(a, r.get(b), b) for a, b in [
        ("Regional Insights", "Regional_Insights"),
        ("Key Developments", "Key_Developments"),
        ("Key Stakeholders", "key_stakeholders"),
        (t("end_user_feedback_title", "End-user Feedback"), "end_user_feedback"),
        ("Market Report Scope", "Report_Scope_Table"),
        ("Market Segmentation", "Report_Segmentation"),
        (t("sources_info_title", "Sources Info"), "sources_info"),
        ("Sources", "sources"),
    ]]
    d["sections"] = [s for s in secs if s]
    d["kpi"] = kpis(r.get("Market_Size_Trends"), r.get("newsLDesc"))
    return d


def fmt3(r, fname):
    d = common(r, 3, fname)
    secs = [sec("Overview", r.get("newsLDesc"), "newsLDesc")]
    for i in range(1, 21):
        secs.append(sec(r.get(f"field_{i}") or f"Section {i}", r.get(f"disc_{i}"), f"disc_{i}"))
    d["sections"] = [s for s in secs if s]
    d["kpi"] = kpis(r.get("disc_1"), r.get("newsLDesc"))
    return d


META_COLS = {"newsId", "reportstatus", "CatId", "newsSubject", "keyword", "forcastyear", "newsDate", "Price_SUL",
             "Price_CUL", "Price_Multi", "Ex_Summary", "Ex_Databook", "No_Pages", "CreatedDate", "ModifiedDate",
             "IsActive", "discount", "CustomName", "admin_id", "authid", "isNewFormat", "sid", "nid", "id", "rid",
             "addedDate", "keywords", "chat_prompt"}
# Text columns that never hold events (lists, SEO); everything else is report text.
NON_EVENT_COLS = {"segmentation", "meta_title", "meta_description", "meta_keywords"}


def text_columns(row: dict) -> list[str]:
    """Columns holding report text (not ids, prices, dates, SEO or segment lists)."""
    return [k for k, v in row.items() if k and k not in META_COLS and k not in NON_EVENT_COLS
            and v and len(v.strip()) > 60 and not re.fullmatch(r"(?:field|Insight\d)_?\d*(?:_Header)?", k)]


def fmt_generic(r, fname, n=0):
    """An unknown Collaterals_Format-N file: every text column becomes a section."""
    d = common(r, n, fname)
    d["sections"] = [s for s in (sec(k.replace("_", " ").strip().title(), r[k], k) for k in text_columns(r)) if s]
    d["kpi"] = kpis(*(r[k] for k in text_columns(r)))
    return d


def formatter(n: int):
    return {1: fmt1, 2: fmt2, 3: fmt3}.get(n) or (lambda r, f: fmt_generic(r, f, n))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="", help="folder with the CSVs (default: this folder)")
    ap.add_argument("--events", action="store_true",
                    help="overlay events/event_check.json -> Collaterals_Event_Check.html")
    a = ap.parse_args()
    src = os.path.join(HERE, a.src) if a.src else HERE
    out = OUT if not a.src else OUT.replace(".html", f"_{os.path.basename(os.path.normpath(a.src))}.html")
    reports = []
    for fname in sorted(glob.glob(os.path.join(src, "Collaterals_Format-*.csv"))):
        n = int(re.search(r"Format-(\d+)", fname).group(1))
        fn = formatter(n)
        with open(fname, encoding="utf-8-sig", newline="") as f:
            reports += [fn(r, fname) for r in csv.DictReader(f)]
    if a.events:
        out = os.path.join(HERE, "Collaterals_Event_Check.html")
        with open(os.path.join(HERE, "events", "event_check.json"), encoding="utf-8") as f:
            evs = json.load(f)
        keep = ("claimed", "verdict", "correct_date", "note", "differs", "source", "url", "url_status")
        for r in reports:
            r["events"] = [{"id": e["id"], "field": e["field"], "section": e["section"], "sentence": e["sentence"],
                            "verdict": e["verdict"], "corrected": e.get("replace_by") or e["corrected"],
                            "future": e["future_date"],
                            "dates": [{k: d.get(k, "") for k in keep} for d in e["dates"]]}
                           for e in evs if e["report"] == f"F{r['format']}-{r['id']}"]
    data = json.dumps(reports, ensure_ascii=False).replace("</", "<\\/")
    tpl = open(os.path.join(HERE, "collaterals_template.html"), encoding="utf-8").read()
    with open(out, "w", encoding="utf-8") as f:
        f.write(tpl.replace("/*__DATA__*/[]", data))
    print(f"Wrote {out}  ({len(reports)} reports)")
    for r in reports:
        print(f"  F{r['format']} #{r['id']:>5} {len(r['sections']):>2} sections  {r['kpi']}  {r['name']}")


if __name__ == "__main__":
    main()
