"""raw_f1/2/3.csv (all rows of each table) -> Collaterals_Format-1/2/3.csv for the pipeline.

Per 'Database Table Details.docx':
  Format 1: cmi_reports           -> only the `summary` field is collateral text
  Format 2: cmi_reportsummery     -> every non-null field of that table
  Format 3: cmi_report_dynamic    -> every non-null field of that table
cmi_reports has no newsId in the export, so Format 1 ids are the export row (R<row_no>) and the
market name of Format 2/3 is read from the report's own opening text.
"""
import csv
import html
import re
from pathlib import Path

csv.field_size_limit(10**9)
HERE = Path(__file__).parent


def text(h: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h or "")).replace("\xa0", " ")).strip()


NAME_RX = re.compile(r"\b((?:[A-Z0-9][\w\-&,/()'’�.+]*\s+){0,9}?(?:[A-Z0-9][\w\-&/()'’�.+]*\s+)?"
                     r"market)\b(?=\s+(?:size|is|was|has|share|analysis|report|to\b|\(|,))", re.I)


def market_name(*blobs: str) -> str:
    for h in blobs:
        for m in re.finditer(r"<strong>\s*([^<]{3,100}?\bMarket)\b", h or "", re.I):
            n = tidy(text(m.group(1)))
            if re.search(r"[A-Za-z]{2,}\s+Market$", n, re.I):    # not '&nbsp;Market' / 'Market'
                return n
    for h in blobs:
        t = text(h)
        m = re.search(r"(?:^|\.\s+|\bThe\s+|\bGlobal\s+)((?:[\w\-&,/()'’�.+]+\s+){0,10}?market)\s+"
                      r"(?:is|was|size|has|share|to be|valued)", t, re.I)
        if m:
            return tidy(m.group(1))
    return ""


def tidy(n: str) -> str:
    n = re.sub(r"^(?:the|global)\s+", "", n.strip(), flags=re.I)
    n = re.sub(r"^(?:the|global)\s+", "", n, flags=re.I)
    words = n.split()
    return " ".join(w if any(c.isupper() for c in w[1:]) or w.isupper() else w[:1].upper() + w[1:] for w in words)


def rows(name: str) -> list[dict]:
    with open(HERE / name, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def write(n: int, out_rows: list[dict]) -> None:
    cols = list(dict.fromkeys(k for r in out_rows for k in r))
    with open(HERE / f"Collaterals_Format-{n}.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, quoting=csv.QUOTE_ALL)
        w.writeheader()
        w.writerows(out_rows)


f1 = [{"newsId": f"R{r['row_no']}", "keyword": r["keyword"], "newsSubject": r["newsSubject"],
       "CustomName": r["CustomName"], "forcastyear": r["forcastyear"], "newsDate": r["newsDate"],
       "summary": r["summary"]} for r in rows("raw_f1.csv")]
f2, f3, unnamed = [], [], []
for r in rows("raw_f2.csv"):
    name = market_name(r["Market_Size_Trends"], r["Key_Analyst_Takeaways"], r["market_dynamics"])
    if not name:
        unnamed.append(f"F2-{r['nid']}")
    f2.append({"newsId": r["nid"], "keyword": name or f"Report {r['nid']}",
               **{k: v for k, v in r.items() if k not in ("row_no", "nid")}})
for r in rows("raw_f3.csv"):
    name = market_name(*(r[f"disc_{i}"] for i in range(1, 4)))
    if not name:
        unnamed.append(f"F3-{r['rid']}")
    f3.append({"newsId": r["rid"], "keyword": name or f"Report {r['rid']}",
               **{k: v for k, v in r.items() if k not in ("row_no", "rid")}})
for n, rs in ((1, f1), (2, f2), (3, f3)):
    write(n, rs)
    print(f"Collaterals_Format-{n}.csv: {len(rs)} reports")
print("no market name found:", unnamed or "none")
