"""Independent check of schema corrected_all against the source tables (public), straight from PostgreSQL.
Does not reuse build_corrected_db.py's patch code.

  1. every row of every table is there exactly once (matched on all columns that were never edited)
  2. a column / row with no replacement is byte-for-byte identical
  3. a changed field: the same HTML tags with the same attributes in the same order, and its visible text
     equals the original with ONLY the listed sentences swapped
  4. every "To be replaced by" sentence is in the corrected text and the wrong sentence is gone;
     every sentence marked CORRECT / NOT FOUND (no replacement) is still there unchanged
  5. the SQL files load back to exactly corrected_all

Usage: python verify_corrected_db.py [--skip-sql]
"""
import collections
import csv
import html as H
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

csv.field_size_limit(10**9)
HERE = Path(__file__).resolve().parent
BIN = Path(r"C:\Program Files\PostgreSQL\18\bin")
# password: PGPASSWORD in the repo's .env (never committed), the environment, or %APPDATA%/postgresql/pgpass.conf
for _l in ((HERE.parent / ".env").read_text(encoding="utf-8").splitlines() if (HERE.parent / ".env").is_file() else []):
    _m = re.match(r"\s*(PG\w+)\s*=\s*(.*?)\s*$", _l)
    if _m and _m.group(1) not in os.environ:
        os.environ[_m.group(1)] = _m.group(2).strip("\"'")
ENV = {**os.environ, "PGCLIENTENCODING": "UTF8",
       "PGHOST": "localhost", "PGUSER": "postgres", "PGDATABASE": "collaterals"}
TABLES = {"F1": "cmi_reports", "F2": "cmi_reportsummery", "F3": "cmi_report_dynamic"}
TAG = re.compile(r"<[^>]*>")


def psql(sql: str) -> str:
    # bytes both ways: a text-mode pipe on Windows would add "\r" to every "\n"
    p = subprocess.run([str(BIN / "psql.exe"), "-v", "ON_ERROR_STOP=1", "-qAt"], input=sql.encode("utf-8"),
                       capture_output=True, env=ENV)
    if p.returncode:
        sys.exit(p.stderr.decode("utf-8", "replace"))
    return p.stdout.decode("utf-8")


def rows(schema: str, table: str) -> list[dict]:
    out = psql(f"COPY (SELECT to_jsonb(t) - 'row_no' FROM {schema}.{table} t) TO STDOUT WITH (FORMAT csv);")
    return [json.loads(r[0]) for r in csv.reader(io.StringIO(out))]


def unesc(t: str) -> str:
    """Decode entities until stable: a source can hold '&amp;amp' (shown as '&amp'), and the pipeline's
    sentences and rewrites decode it to different depths."""
    for _ in range(4):
        u = H.unescape(t)
        if u == t:
            break
        t = u
    return t


def text(h: str) -> str:
    """Visible text: tags removed, entities decoded, whitespace collapsed."""
    return re.sub(r"\s+", " ", unesc(TAG.sub(" ", h or ""))).strip()


def ns(t: str) -> str:
    return re.sub(r"\s+", " ", unesc(t)).strip()


def key_of(fmt: str, r: dict, row_no: int | None) -> str:
    return {"F1": f"F1-R{row_no}", "F2": f"F2-{r.get('nid', '')}", "F3": f"F3-{r.get('rid', '')}"}[fmt]


def main() -> int:
    events = json.loads((HERE / "events" / "event_check.json").read_text(encoding="utf-8"))
    repl = [e for e in events if e.get("replace_by")]
    keep = [e for e in events if not e.get("replace_by")]
    edited = collections.defaultdict(set)                  # table -> columns that may change
    by_field = collections.defaultdict(list)               # (report, field) -> its replacements
    for e in repl:
        edited[e["report"][:2]].add(e["field"])
        by_field[(e["report"], e["field"])].append(e)
    problems: list[str] = []
    total = collections.Counter()
    matched: dict[str, dict] = {}                          # collateral key -> its corrected row
    originals: dict[tuple[str, str], str] = {}             # (key, editable column) -> source value
    for fmt, table in TABLES.items():
        src_rn = [json.loads(r[0]) for r in csv.reader(io.StringIO(psql(
            f"COPY (SELECT to_jsonb(t) FROM public.{table} t ORDER BY row_no) TO STDOUT WITH (FORMAT csv);")))]
        new = rows("corrected_all", table)
        cols = [c for c in src_rn[0] if c != "row_no"]
        fixed = [c for c in cols if c not in edited[fmt]]   # columns never edited = the row's identity
        ident = lambda r: json.dumps([r.get(c) for c in fixed], ensure_ascii=False)
        # rows that are completely identical match each other first (a duplicate row stays a duplicate)
        by_id = collections.defaultdict(list)
        for r in new:
            by_id[ident(r)].append(r)
        if len(new) != len(src_rn):
            problems.append(f"{table}: {len(src_rn)} source rows but {len(new)} corrected rows")
        for s in src_rn:
            rn = s.pop("row_no")
            cands = by_id.get(ident(s)) or []
            if not cands:
                problems.append(f"{table} row_no {rn}: no corrected row with the same unedited columns")
                continue
            m = next((c for c in cands if c == s), cands[0])
            cands.remove(m)
            k = key_of(fmt, s, rn)
            matched.setdefault(k, m)
            for c in edited[fmt]:
                originals.setdefault((k, c), s.get(c) or "")
            total[f"{fmt} rows"] += 1
            for c in cols:
                old, cur = s.get(c), m.get(c)
                evs = by_field.get((k, c), [])
                if not evs:
                    if old != cur:
                        problems.append(f"{k} [{c}]: changed but nothing was to be replaced there")
                    continue
                total[f"{fmt} fields with replacements"] += 1
                if TAG.findall(old or "") != TAG.findall(cur or ""):
                    problems.append(f"{k} [{c}]: HTML tags / attributes differ")
                for ch, name in (("\r", "carriage returns"), ("\n", "line breaks")):
                    if (old or "").count(ch) != (cur or "").count(ch):
                        problems.append(f"{k} [{c}]: number of {name} changed "
                                        f"({(old or '').count(ch)} -> {(cur or '').count(ch)})")
                # words compared with spaces removed: a tag inside a sentence ('Therapeutics<b>-a</b>')
                # gives a space in one extraction and none in the other; every letter, digit and mark
                # must still be the original with only the listed sentences swapped
                nows = lambda t: re.sub(r"\s", "", t)
                want = nows(text(old))
                for e in evs:
                    want = want.replace(nows(ns(e["sentence"])), nows(ns(e["replace_by"])))
                if nows(text(cur)) != want:
                    problems.append(f"{k} [{c}]: visible text is not the original with only the listed "
                                    f"sentences replaced")
                got = text(cur)
                for e in evs:
                    total["replacements checked"] += 1
                    if ns(e["replace_by"]) not in got and re.sub(r"\s", "", ns(e["replace_by"])) not in re.sub(r"\s", "", got):
                        problems.append(f"{k} [{c}]: new sentence missing: {e['replace_by'][:90]}")
                    if ns(e["sentence"]) in got and ns(e["sentence"]) not in ns(e["replace_by"]):
                        problems.append(f"{k} [{c}]: wrong sentence still there: {e['sentence'][:90]}")
        print(f"{table}: {len(src_rn)} rows matched and compared", flush=True)
    # sentences with no replacement must be untouched (unless they sit inside a replaced sentence)
    for e in keep:
        total["unreplaced sentences checked"] += 1
        r = matched.get(e["report"])
        if r is None:
            problems.append(f"{e['report']}: row missing")
            continue
        t = re.sub(r"\s", "", text(r.get(e["field"])))
        s = re.sub(r"\s", "", ns(e["sentence"]))
        if s in t:
            total["unreplaced sentences still there unchanged"] += 1
        elif any(s in re.sub(r"\s", "", ns(x["sentence"])) or re.sub(r"\s", "", ns(x["sentence"])) in s
                 for x in by_field.get((e["report"], e["field"]), [])):
            total["unreplaced sentence overlaps a replaced one (same sentence, other event)"] += 1
        elif s in re.sub(r"\s", "", text(originals.get((e["report"], e["field"]), ""))):
            problems.append(f"{e['report']} [{e['field']}]: sentence with no replacement changed: {s[:90]}")
        else:
            total["unreplaced sentence not verbatim in the original either (spacing around tags)"] += 1
    # 5. SQL files load back to exactly corrected_all
    if "--skip-sql" not in sys.argv:
        psql("DROP SCHEMA IF EXISTS verify_sql CASCADE; CREATE SCHEMA verify_sql;" + "".join(
            f"CREATE TABLE verify_sql.{t} (LIKE corrected_all.{t});" for t in TABLES.values()))
        for n, (fmt, table) in enumerate(TABLES.items(), 1):
            sql = (HERE / "corrected_sql" / f"Format-{n}-reports_corrected_all.sql").read_bytes().decode("utf-8")
            sql = sql.replace(f"INSERT INTO public.{table} ", f"INSERT INTO verify_sql.{table} ")
            # in chunks of 200 statements (one 106 MB transaction lost the server connection on a busy PC);
            # values never hold a raw line break (E'...\n...'), so ";\n\nINSERT" only occurs between statements
            stm = sql.split(";\n\nINSERT INTO ")
            stm = [stm[0]] + ["INSERT INTO " + s for s in stm[1:]]
            for i in range(0, len(stm), 200):
                psql(";\n\n".join(stm[i:i + 200]).rstrip().rstrip(";") + ";\n")
            d = psql(f"SELECT (SELECT count(*) FROM (SELECT to_jsonb(a) FROM verify_sql.{table} a EXCEPT ALL "
                     f"SELECT to_jsonb(b) FROM corrected_all.{table} b) x) + (SELECT count(*) FROM (SELECT "
                     f"to_jsonb(b) FROM corrected_all.{table} b EXCEPT ALL SELECT to_jsonb(a) FROM "
                     f"verify_sql.{table} a) y);").strip()
            if d != "0":
                problems.append(f"Format-{n} SQL file: {d} row(s) differ from corrected_all.{table}")
            print(f"Format-{n} SQL file reloaded: {'identical' if d == '0' else d + ' rows differ'}", flush=True)
        psql("DROP SCHEMA verify_sql CASCADE;")
    print()
    for k, v in total.items():
        print(f"  {k}: {v}")
    print(f"\nPROBLEMS: {len(problems)}")
    for p in problems[:50]:
        print("  -", p)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
