"""Corrected copy of all collaterals, in the same tables as the source database.

  schema `corrected_all`: cmi_reports / cmi_reportsummery / cmi_report_dynamic -- the same columns and
  all rows of each table (copied inside PostgreSQL, so every untouched value is bit-for-bit identical),
  with every sentence that has a "To be replaced by" text (events/event_check.json) replaced IN THE HTML:
  only the differing words change, every tag stays exactly where it was (checked for every changed field).
  Also writes corrected_sql/Format-{1,2,3}-reports_corrected_all.sql (INSERT statements like the source
  exports) and corrected_sql/changes.md (every was / now sentence).

Usage: set PGPASSWORD=...  then  python build_corrected_db.py
Check: python verify_corrected_db.py
"""
import base64
import csv
import html as H
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import factcheck_collaterals as fc

csv.field_size_limit(10**9)
HERE = Path(__file__).resolve().parent
PSQL = r"C:\Program Files\PostgreSQL\18\bin\psql.exe"
PGDUMP = r"C:\Program Files\PostgreSQL\18\bin\pg_dump.exe"
# password: PGPASSWORD in the repo's .env (never committed), the environment, or %APPDATA%/postgresql/pgpass.conf
fc._dotenv(HERE.parent / ".env", r"PG\w+")
ENV = {**os.environ, "PGCLIENTENCODING": "UTF8",
       "PGHOST": "localhost", "PGUSER": "postgres", "PGDATABASE": "collaterals"}
TABLES = {1: ("cmi_reports", "raw_f1.csv"), 2: ("cmi_reportsummery", "raw_f2.csv"),
          3: ("cmi_report_dynamic", "raw_f3.csv")}
TAG = re.compile(r"<[^>]*>")


def psql(sql: str) -> str:
    # bytes in, bytes out: text-mode pipes on Windows turn every "\n" into "\r\n" (a value's "\r\n"
    # became "\r\r\n" in 73 places on 2026-11-26)
    p = subprocess.run([PSQL, "-v", "ON_ERROR_STOP=1", "-qAt"], input=sql.encode("utf-8"),
                       capture_output=True, env=ENV)
    if p.returncode:
        sys.exit(p.stderr.decode("utf-8", "replace"))
    return p.stdout.decode("utf-8")


def table_json(schema: str, table: str) -> list[dict]:
    """Every row as a dict, in row_no order, exactly as stored (JSON escapes keep \\r / \\n intact)."""
    out = psql(f"COPY (SELECT to_jsonb(t) FROM {schema}.{table} t ORDER BY row_no) TO STDOUT WITH (FORMAT csv);")
    return [json.loads(r[0]) for r in csv.reader(io.StringIO(out))]


def ident(c: str) -> str:
    return c if re.fullmatch(r"[a-z_][a-z0-9_]*", c) else '"' + c.replace('"', '""') + '"'


def lit(v) -> str:
    if v is None:
        return "NULL"
    s = str(v)
    if any(ch in s for ch in "\\\r\n\t"):
        s = (s.replace("\\", "\\\\").replace("'", "\\'").replace("\r", "\\r").replace("\n", "\\n")
             .replace("\t", "\\t"))
        return f"E'{s}'"
    return "'" + s.replace("'", "''") + "'"


def key_of(n: int, row: dict) -> str:
    return f"F{n}-" + {1: f"R{row['row_no']}", 2: row.get("nid", ""), 3: row.get("rid", "")}[n]


def q(s: str) -> str:                                   # dollar-quoted literal that cannot clash with the text
    tag = "$c$"
    while tag in s:
        tag = tag[:-1] + "x$"
    return f"{tag}{s}{tag}"


def main() -> int:
    events = json.loads((HERE / "events" / "event_check.json").read_text(encoding="utf-8"))
    todo = [e for e in events if e.get("replace_by")]
    # source values straight from PostgreSQL as JSON: every "\r", "\n" and byte kept exactly (the CSV /
    # text-pipe route on Windows changed line endings). First row of a key wins (F3: lowest row_no, like
    # the DISTINCT ON export the events were read from).
    rows, row_no, dup_rows = {}, {}, {}
    for n, (table, _raw) in TABLES.items():
        for r in table_json("public", table):
            k = key_of(n, r)
            if k not in rows:
                rows[k] = r
                row_no[k] = (n, r["row_no"])
            else:                                       # same key twice (F3 rid 8799): fix that copy too
                dup_rows.setdefault(k, []).append(r)
    new_val: dict[tuple[str, str], str] = {}
    log, ok, bad = [], 0, []
    for e in todo:
        k, col = e["report"], e["field"]
        if k not in rows or col not in rows[k]:
            bad.append((e, "report/field not in the table copy"))
            continue
        cur = new_val.get((k, col), rows[k][col])
        out, status = fc.patch_field(cur, e["sentence"], e["replace_by"])
        if status in ("edit crosses HTML formatting -- fix by hand", "found more than once"):
            out, status = patch_across_tags(cur, e["sentence"], e["replace_by"])
        if status != "applied":
            bad.append((e, status))
            continue
        new_val[(k, col)] = out
        ok += 1
        log.append(f"- {k} [{col}] ({e['verdict']})\n  - was: {e['sentence']}\n  - now: {e['replace_by']}")
    # proof: tags identical, replacement visible, nothing else changed
    bad_ids = {id(b) for b, _ in bad}
    spacing: list[str] = []
    dup_fixed: list[str] = []
    by_field: dict[tuple[str, str], list[dict]] = {}
    for e in todo:
        if id(e) not in bad_ids:
            by_field.setdefault((e["report"], e["field"]), []).append(e)
    for (k, col), v in new_val.items():
        old = rows[k][col]
        if TAG.findall(old) != TAG.findall(v):
            sys.exit(f"STOP: HTML tags changed in {k} [{col}]")
        want = fc.text_map(old)[0]
        for e in by_field.get((k, col), []):
            want = want.replace(e["sentence"], e["replace_by"])
        norm = lambda t: re.sub(r"\s+", " ", t).strip()
        if norm(fc.text_map(v)[0]) != norm(want):
            # a space the source has inside a tag ('2025, <a> Crew</a>') can't move without moving the tag:
            # 'J.<a> Crew' reads 'J. Crew'. Accept a whitespace-only difference, listed in changes.md
            if re.sub(r"\s+", "", fc.text_map(v)[0]) != re.sub(r"\s+", "", want):
                sys.exit(f"STOP: visible text of {k} [{col}] is not the original with only the sentences replaced")
            spacing.append(f"{k} [{col}]")
    print(f"checked {len(new_val)} changed field(s): tags identical, only the listed sentences differ"
          f" ({len(spacing)} with a whitespace-only difference next to a tag)")
    # build the corrected schema inside PostgreSQL from the source rows
    sql = ["DROP SCHEMA IF EXISTS corrected_all CASCADE;", "CREATE SCHEMA corrected_all;"]
    for n, (table, _) in TABLES.items():
        cols = psql(f"SELECT string_agg(quote_ident(column_name), ',' ORDER BY ordinal_position) FROM "
                    f"information_schema.columns WHERE table_schema='public' AND table_name='{table}' "
                    f"AND column_name <> 'row_no';").strip()
        # full run: every source row (incl. a duplicate-rid row, copied unchanged) in export order
        sql.append(f"CREATE TABLE corrected_all.{table} AS SELECT row_no, {cols} FROM public.{table} "
                   f"ORDER BY row_no;")
        sql.append(f"CREATE INDEX ON corrected_all.{table} (row_no);")
    psql("BEGIN;\n" + "\n".join(sql) + "\nCOMMIT;\n")
    # the updates in batches of 300: all ~9,000 in one psql call (~400 MB) lost the server connection
    sql = []
    for (k, col), v in new_val.items():
        n, no = row_no[k]
        # base64: psql on Windows reads its input in text mode and turns "\r\n" into "\n"
        b64 = base64.b64encode(v.encode("utf-8")).decode("ascii")
        sql.append(f"UPDATE corrected_all.{TABLES[n][0]} SET \"{col}\" = "
                   f"convert_from(decode('{b64}', 'base64'), 'UTF8') WHERE row_no = {no};")
        for d in dup_rows.get(k, []):
            if d.get(col) == rows[k][col]:              # identical field in the duplicate row: same fix
                sql.append(f"UPDATE corrected_all.{TABLES[n][0]} SET \"{col}\" = "
                           f"convert_from(decode('{b64}', 'base64'), 'UTF8') WHERE row_no = {d['row_no']};")
                dup_fixed.append(f"{k} [{col}] (row_no {d['row_no']})")
            else:
                sys.exit(f"STOP: duplicate row {k} row_no {d['row_no']} has a different [{col}] -- fix by hand")
    for i in range(0, len(sql), 300):
        psql("BEGIN;\n" + "\n".join(sql[i:i + 300]) + "\nCOMMIT;\n")
    print(f"{len(sql)} update(s) applied", flush=True)
    # SQL exports in the source format: INSERT INTO public.<table> (...) VALUES ..., source row order.
    # Written here (not pg_dump, whose Windows text output changes line endings); a value with a line
    # break / backslash is an E'...' literal (\r \n escaped), so any client loads it back byte-for-byte.
    out_dir = HERE / "corrected_sql"
    out_dir.mkdir(exist_ok=True)
    for n, (table, _) in TABLES.items():
        data = table_json("corrected_all", table)
        cols = [c for c in data[0] if c != "row_no"] if data else []
        order = psql(f"SELECT string_agg(column_name, ',' ORDER BY ordinal_position) FROM information_schema.columns "
                     f"WHERE table_schema='public' AND table_name='{table}' AND column_name <> 'row_no';").strip()
        cols = order.split(",")
        head = f"INSERT INTO public.{table} (" + ", ".join(ident(c) for c in cols) + ") VALUES\n"
        parts = []
        for i in range(0, len(data), 10):
            chunk = data[i:i + 10]
            parts.append(head + ",\n".join("\t(" + ", ".join(lit(r.get(c)) for c in cols) + ")" for r in chunk) + ";\n")
        (out_dir / f"Format-{n}-reports_corrected_all.sql").write_bytes("\n".join(parts).encode("utf-8"))
    psql("BEGIN;\n" + "".join(f"ALTER TABLE corrected_all.{t} DROP COLUMN row_no;" for t, _ in TABLES.values())
         + "\nCOMMIT;\n")
    counts = psql("SELECT 'cmi_reports '||count(*) FROM corrected_all.cmi_reports UNION ALL "
                  "SELECT 'cmi_reportsummery '||count(*) FROM corrected_all.cmi_reportsummery UNION ALL "
                  "SELECT 'cmi_report_dynamic '||count(*) FROM corrected_all.cmi_report_dynamic;")
    (out_dir / "changes.md").write_text(
        f"# Sentences replaced ({ok})\n\n" + "\n".join(log)
        + (f"\n\n# Not replaced ({len(bad)})\n\n" + "\n".join(f"- {e['report']} [{e['field']}] {s}: {e['sentence']}"
                                                         for e, s in bad) if bad else "")
        + (f"\n\n# Whitespace-only difference next to a tag ({len(spacing)})\n\n" + "\n".join(f"- {s}" for s in spacing)
           if spacing else ""), encoding="utf-8")
    print(f"replaced {ok} sentence(s) in {len(new_val)} field(s); not replaced: {len(bad)}; "
          f"same fix in duplicate rows: {', '.join(dup_fixed) or 'none'}")
    for e, s in bad:
        print(f"  - {e['report']} [{e['field']}] {s}: {e['sentence'][:100]}")
    print("tables (schema corrected_all):", counts.replace("\n", ", ").strip(", "))
    print("SQL files:", out_dir)
    return 0


def patch_across_tags(h: str, find: str, replace: str) -> tuple[str, str]:
    """Word diff where a changed run spans a tag: put the new words into the text pieces
    between those tags, piece by piece, so every tag stays where it is."""
    import difflib
    text, _ = fc.text_map(h)
    hits = [m.start() for m in re.finditer(re.escape(find), text)]
    if not hits:
        return h, "sentence not found"
    for pos in reversed(hits):                      # every copy of a repeated sentence, last first
        h = _patch_at(h, pos, find, replace)
    return h, "applied"


def _patch_at(h: str, pos: int, find: str, replace: str) -> str:
    import difflib
    _, spans = fc.text_map(h)
    tok = re.compile(r"\s+|\w+|[^\w\s]")
    a, b = tok.findall(find), tok.findall(replace)
    off = [0]
    for t in a:
        off.append(off[-1] + len(t))
    edits = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        new = "".join(b[j1:j2])
        if i1 == i2:
            at = spans[pos + off[i1] - 1][1] if off[i1] else spans[pos][0]
            edits.append((at, at, H.escape(new, quote=False)))
            continue
        # old words i1..i2 -> their per-character HTML spans, grouped into tag-free pieces
        cs = [spans[pos + c] for c in range(off[i1], off[i2])]
        pieces, cur = [], [cs[0]]
        for s in cs[1:]:
            if "<" in h[cur[-1][1]:s[0]]:
                pieces.append(cur)
                cur = [s]
            else:
                cur.append(s)
        pieces.append(cur)
        # new text: as many old pieces as words allow, the rest into the last piece
        nw = tok.findall(new)
        per = max(1, -(-len(nw) // len(pieces)))
        for k, pc in enumerate(pieces):
            chunk = nw[k * per:(k + 1) * per] if k < len(pieces) - 1 else nw[k * per:]
            edits.append((pc[0][0], pc[-1][1], H.escape("".join(chunk), quote=False)))
    for s, e, new in sorted(edits, reverse=True):
        h = h[:s] + new + h[e:]
    return h


if __name__ == "__main__":
    raise SystemExit(main())
