#!/usr/bin/env python3
r"""
Build a query index over ingested docs: dates (latest/ranges/counts) AND fields
(part number, PO) AND full-text (customer / any words). SQLite -> E:\index\docs.db.

  docs      : category, doc_id, filename, resolved_date, date_source, parts, pos
  docs_fts  : FTS5 over the OCR text, for customer / free-text matching

Date = printed date parsed from OCR if it corroborates the DB's DATNEW, else DATNEW.
Re-runnable per category.

    python build_index.py            # Shipments (default)
    python build_index.py Quotes
"""
import os, re, sys, sqlite3
from datetime import date
from pathlib import Path

OCR_CACHE = Path(os.environ.get("OCR_CACHE_DIR", r"E:\ocr_cache"))
INDEX_DB  = Path(os.environ.get("INDEX_DB", r"E:\index\docs.db"))
CATEGORY  = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("CATEGORY", "Shipments")
WINDOW    = int(os.environ.get("DATE_WINDOW_DAYS", "730"))

DB_SERVER   = os.environ.get("DB_SERVER", "dbcluster1")
DB_DATABASE = os.environ.get("DB_DATABASE", "PFSales")
DB_TABLE    = os.environ.get("DB_TABLE", "ESXSalesItm")
DB_DRIVER   = "{ODBC Driver 18 for SQL Server}"
TODAY = date.today()

MONTHS = {m.lower(): i for i, m in enumerate(
    ["January","February","March","April","May","June","July","August",
     "September","October","November","December"], 1)}
MONTHS.update({"jan":1,"feb":2,"mar":3,"apr":4,"may":5,"jun":6,"jul":7,"aug":8,
               "sep":9,"sept":9,"oct":10,"nov":11,"dec":12})
RE_MONTH = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b")
RE_NUM   = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b")
RE_ISO   = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")

# field extraction
RE_PART = re.compile(r"(?:\bP/?N\b|\bPT\b|\bPART\s*(?:NO\.?|NUMBER|#)?)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/.]{3,20})", re.I)
RE_PO   = re.compile(r"(?:\bPO/?SA\b|\bP\.?O\.?\b|\bPURCHASE\s*ORDER\b)\s*(?:NO\.?|#)?\s*[:#]?\s*(\d[\d\-/]{3,20})", re.I)


def _valid(y, m, d):
    try:
        dt = date(y, m, d)
    except ValueError:
        return None
    return dt if (1990 <= y and dt <= TODAY) else None


def parse_dates(text):
    found = []
    for mo, dd, yy in RE_MONTH.findall(text):
        m = MONTHS.get(mo.lower())
        if m:
            dt = _valid(int(yy), m, int(dd));  found.append(dt) if dt else None
    for a, b, yy in RE_NUM.findall(text):
        y = int(yy); y += 2000 if y < 50 else (1900 if y < 100 else 0)
        dt = _valid(y, int(a), int(b));  found.append(dt) if dt else None
    for yy, mm, dd in RE_ISO.findall(text):
        dt = _valid(int(yy), int(mm), int(dd));  found.append(dt) if dt else None
    return [d for d in found if d]


def extract_fields(text):
    parts = sorted({m.strip().upper() for m in RE_PART.findall(text)})
    pos   = sorted({m.strip() for m in RE_PO.findall(text)})
    return ",".join(parts), ",".join(pos)


def db_dates(ids):
    try:
        import pyodbc
    except ImportError:
        print("  (pyodbc not installed -- DB anchor unavailable)"); return {}
    conn_str = (f"DRIVER={DB_DRIVER};SERVER={DB_SERVER};DATABASE={DB_DATABASE};"
                "Trusted_Connection=yes;TrustServerCertificate=yes;")
    out = {}
    try:
        conn = pyodbc.connect(conn_str, timeout=10); cur = conn.cursor()
        ids = list(ids)
        for i in range(0, len(ids), 900):
            chunk = ids[i:i+900]; marks = ",".join("?"*len(chunk))
            cur.execute(f"SELECT [ID],[DATNEW] FROM [{DB_TABLE}] WHERE [ID] IN ({marks})", *chunk)
            for rid, dt in cur.fetchall():
                if dt is not None: out[str(rid)] = dt.date()
        conn.close()
    except Exception as e:
        print(f"  (DB anchor failed: {e})")
    return out


def main():
    cache_dir = OCR_CACHE / CATEGORY
    if not cache_dir.is_dir():
        sys.exit(f"No OCR cache at {cache_dir} -- run the ingest first.")

    docs = []  # (doc_id, text, dates, parts, pos)
    for md in sorted(cache_dir.glob("*.md")):
        text = md.read_text(encoding="utf-8", errors="ignore")
        parts, pos = extract_fields(text)
        docs.append((md.stem, text, parse_dates(text), parts, pos))
    print(f"[{CATEGORY}] {len(docs)} docs; querying DB anchor...")
    dbmap = db_dates([d for d, *_ in docs])

    INDEX_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(INDEX_DB)
    con.execute("""CREATE TABLE IF NOT EXISTS docs(
        category TEXT, doc_id TEXT, filename TEXT, resolved_date TEXT,
        date_source TEXT, parts TEXT, pos TEXT, PRIMARY KEY (category, doc_id))""")
    con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(content, doc_id UNINDEXED, category UNINDEXED)")
    con.execute("DELETE FROM docs WHERE category=?", (CATEGORY,))
    con.execute("DELETE FROM docs_fts WHERE category=?", (CATEGORY,))

    n = {"printed":0,"db":0,"none":0}
    for doc_id, text, cands, parts, pos in docs:
        db = dbmap.get(doc_id)
        chosen, src = None, "none"
        if db:
            near = [d for d in cands if abs((d-db).days) <= WINDOW]
            chosen, src = (min(near, key=lambda d: abs((d-db).days)), "printed") if near else (db, "db")
        elif cands:
            chosen, src = max(cands), "printed"
        n[src] += 1
        con.execute("INSERT OR REPLACE INTO docs VALUES (?,?,?,?,?,?,?)",
                    (CATEGORY, doc_id, f"{doc_id}.pdf",
                     chosen.isoformat() if chosen else None, src, parts, pos))
        con.execute("INSERT INTO docs_fts (content, doc_id, category) VALUES (?,?,?)",
                    (text, doc_id, CATEGORY))
    con.execute("CREATE INDEX IF NOT EXISTS idx_date ON docs(category, resolved_date)")
    con.commit()

    with_parts = con.execute("SELECT COUNT(*) FROM docs WHERE category=? AND parts!=''", (CATEGORY,)).fetchone()[0]
    with_pos   = con.execute("SELECT COUNT(*) FROM docs WHERE category=? AND pos!=''", (CATEGORY,)).fetchone()[0]
    print(f"  wrote {INDEX_DB}: dates printed={n['printed']}, db={n['db']}, none={n['none']}")
    print(f"  fields: {with_parts} docs with a part#, {with_pos} with a PO")
    print("  sample:")
    for fn, d, p, po in con.execute(
            "SELECT filename, resolved_date, parts, pos FROM docs WHERE category=? "
            "AND (parts!='' OR pos!='') ORDER BY resolved_date DESC LIMIT 5", (CATEGORY,)):
        print(f"    {d}  {fn}  parts=[{p}]  pos=[{po}]")
    con.close()


if __name__ == "__main__":
    main()
