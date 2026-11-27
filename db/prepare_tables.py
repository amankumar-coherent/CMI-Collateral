"""Turn the table exports (INSERT INTO public.<table> ...) into loadable scripts.

Each export has INSERTs only. This writes db/<table>.sql: DROP + CREATE TABLE (all TEXT columns
plus row_no = order in the export file) followed by the original INSERTs.
Usage: python prepare_tables.py <export.sql> [<export.sql> ...]
"""
import re
import sys
from pathlib import Path

OUT = Path(__file__).parent
HEAD = re.compile(r'INSERT INTO (?:public\.)?("?\w+"?)\s*\(([^)]*)\)\s*VALUES', re.S)

for src in map(Path, sys.argv[1:]):
    s = src.read_text(encoding="utf-8")
    heads = list(HEAD.finditer(s))
    if not heads:
        sys.exit(f"{src.name}: no INSERT header found")
    table, collist = heads[0].group(1), heads[0].group(2)
    if any(m.group(1) != table or m.group(2) != collist for m in heads):
        sys.exit(f"{src.name}: table or column list changes between INSERTs")
    cols = [c.strip() for c in collist.split(",")]
    ddl = (f"DROP TABLE IF EXISTS {table};\nCREATE TABLE {table} (\n  row_no serial,\n  "
           + ",\n  ".join(f"{c} text" for c in cols) + "\n);\n\\set ON_ERROR_STOP on\nBEGIN;\n")
    body = HEAD.sub(lambda m: f"INSERT INTO {table} ({m.group(2)}) VALUES", s)
    out = OUT / f"{table.strip(chr(34))}.sql"
    out.write_text(ddl + body + "\nCOMMIT;\n", encoding="utf-8")
    print(f"{src.name} -> {out.name}: {len(heads)} INSERT statements, {len(cols)} columns")
