"""Turn the DBeaver INSERT-only exports into loadable PostgreSQL scripts.

Each export has no CREATE TABLE, and Formats 2/3 use the whole SELECT query as the
table name. This writes db/formatN_reports.sql: DROP + CREATE TABLE (all TEXT columns)
followed by the original INSERTs pointed at the new table name.
"""
import re
import sys
from pathlib import Path

SRC = Path(r"C:\Required  Softwares")
OUT = Path(__file__).parent
FILES = {1: "Format-1-reports_*.sql", 2: "Format-2-reports_*.sql", 3: "Format-3-reports_*.sql"}
HEAD = re.compile(r'INSERT INTO (cmi_reports|"(?:[^"]|"")*")\s*\(([^)]*)\)\s*VALUES', re.S)


def cols(collist: str) -> list[str]:
    return [c.strip() for c in collist.split(",")]


for n, pat in FILES.items():
    src = sorted(SRC.glob(pat))[-1]
    s = src.read_text(encoding="utf-8")
    heads = list(HEAD.finditer(s))
    if not heads:
        sys.exit(f"{src.name}: no INSERT header found")
    columns = cols(heads[0].group(2))
    table = f"format{n}_reports"
    parts, last = [], 0
    for m in heads:
        if cols(m.group(2)) != columns:
            sys.exit(f"{src.name}: column list changes between INSERTs")
        parts += [s[last:m.start()], f"INSERT INTO {table} ({m.group(2)}) VALUES"]
        last = m.end()
    parts.append(s[last:])
    ddl = (f"DROP TABLE IF EXISTS {table};\nCREATE TABLE {table} (\n  "
           + ",\n  ".join(f"{c} text" for c in columns) + "\n);\n\\set ON_ERROR_STOP on\nBEGIN;\n")
    out = OUT / f"{table}.sql"
    out.write_text(ddl + "".join(parts) + "\nCOMMIT;\n", encoding="utf-8")
    print(f"{src.name} -> {out.name}: {len(heads)} INSERT statements, {len(columns)} columns")
