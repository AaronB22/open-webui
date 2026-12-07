"""
title: Shipments Query
description: Latest shipments, details by number, counts by company, shipments in a date range, and top companies in a date range. Backed by E:\\index\\docs.db and the OCR cache.
version: 0.3.0
"""
import re
import sqlite3
from datetime import date
from pathlib import Path

INDEX_DB = Path(r"E:\index\docs.db")
OCR_CACHE = Path(r"E:\ocr_cache")
COMPANIES_FILE = Path(r"E:\index\companies.txt")
CATEGORY = "Shipments"
MAX_CHARS = 12000


def _valid(s):
    try:
        date.fromisoformat(s)
        return True
    except Exception:
        return False


def _fts(customer):
    """Turn a customer name into an FTS query that matches docs containing all its
    words (punctuation-insensitive), e.g. 'Pratt & Whitney' -> 'pratt AND whitney'."""
    toks = re.findall(r"[A-Za-z0-9]+", customer or "")
    return " AND ".join(toks)


class Tools:
    def __init__(self):
        pass

    def get_latest_shipments(self, count: int = 10, customer: str = "") -> str:
        """
        Get the most recent shipments by date, newest first. Use for "get the latest
        shipments", "latest N shipments", or "latest shipments from <company>".
        :param count: How many shipments to return (default 10).
        :param customer: Optional company/customer name to filter by. Blank = all.
        """
        try:
            count = max(1, min(int(count), 50))
        except (TypeError, ValueError):
            count = 10
        con = sqlite3.connect(INDEX_DB)
        term = _fts(customer)
        if term:
            rows = con.execute(
                "SELECT d.filename, d.resolved_date FROM docs_fts "
                "JOIN docs d ON d.doc_id = docs_fts.doc_id AND d.category = docs_fts.category "
                "WHERE docs_fts MATCH ? AND d.category = ? AND d.resolved_date IS NOT NULL "
                "ORDER BY d.resolved_date DESC LIMIT ?", (term, CATEGORY, count)).fetchall()
        else:
            rows = con.execute(
                "SELECT filename, resolved_date FROM docs WHERE category = ? "
                "AND resolved_date IS NOT NULL ORDER BY resolved_date DESC LIMIT ?",
                (CATEGORY, count)).fetchall()
        con.close()
        who = f" from {customer.strip()}" if term else ""
        if not rows:
            return f"No shipments found{who}."
        return "\n".join([f"Most recent {len(rows)} shipment(s){who}, newest first:"]
                         + [f"- {d}  {fn}" for fn, d in rows])

    def get_shipment_details(self, shipment_id: str) -> str:
        """
        Get the full details/contents of a specific shipment by its number.
        :param shipment_id: The shipment number, e.g. 2493264 (with or without .pdf).
        """
        doc_id = shipment_id.strip().replace(".pdf", "").replace(".PDF", "").strip()
        if not doc_id:
            return "Please provide a shipment number."
        path = OCR_CACHE / CATEGORY / f"{doc_id}.md"
        if not path.is_file():
            return f"No shipment {doc_id} found in the OCR cache."
        text = path.read_text(encoding="utf-8", errors="ignore").strip()
        if not text:
            return f"Shipment {doc_id} has no extracted text (image-only scan)."
        if len(text) > MAX_CHARS:
            text = text[:MAX_CHARS] + "\n\n[...truncated...]"
        return f"Full text of shipment {doc_id}. List its details from this:\n\n{text}"

    def count_shipments(self, customer: str = "") -> str:
        """
        Count shipments, optionally only those from a specific company. Use for
        "how many shipments" or "how many shipments from <company>".
        :param customer: Optional company/customer name. Blank = count all shipments.
        """
        con = sqlite3.connect(INDEX_DB)
        term = _fts(customer)
        if term:
            n = con.execute(
                "SELECT COUNT(*) FROM docs_fts "
                "JOIN docs d ON d.doc_id = docs_fts.doc_id AND d.category = docs_fts.category "
                "WHERE docs_fts MATCH ? AND d.category = ?", (term, CATEGORY)).fetchone()[0]
        else:
            n = con.execute("SELECT COUNT(*) FROM docs WHERE category = ?", (CATEGORY,)).fetchone()[0]
        con.close()
        who = f" from {customer.strip()}" if term else ""
        return f"There are {n} shipment(s){who}."

    def get_shipments_in_range(self, start_date: str, end_date: str) -> str:
        """
        List shipments whose date falls within a range (inclusive). Use for "what
        shipments have shipped from X to Y".
        :param start_date: Start date, YYYY-MM-DD.
        :param end_date: End date, YYYY-MM-DD.
        """
        if not (_valid(start_date) and _valid(end_date)):
            return "Please give both dates as YYYY-MM-DD."
        con = sqlite3.connect(INDEX_DB)
        rows = con.execute(
            "SELECT filename, resolved_date FROM docs WHERE category = ? "
            "AND resolved_date BETWEEN ? AND ? ORDER BY resolved_date DESC LIMIT 100",
            (CATEGORY, start_date, end_date)).fetchall()
        total = con.execute(
            "SELECT COUNT(*) FROM docs WHERE category = ? AND resolved_date BETWEEN ? AND ?",
            (CATEGORY, start_date, end_date)).fetchone()[0]
        con.close()
        if not rows:
            return f"No shipments between {start_date} and {end_date}."
        head = f"{total} shipment(s) between {start_date} and {end_date}"
        head += " (showing 100):" if total > 100 else ":"
        return "\n".join([head] + [f"- {d}  {fn}" for fn, d in rows])

    def top_companies_in_range(self, start_date: str, end_date: str, top: int = 5) -> str:
        """
        Which companies we shipped to the most within a date range. Reads your customer
        list from E:\\index\\companies.txt.
        :param start_date: Start date, YYYY-MM-DD.
        :param end_date: End date, YYYY-MM-DD.
        :param top: How many top companies to return (default 5).
        """
        if not (_valid(start_date) and _valid(end_date)):
            return "Please give both dates as YYYY-MM-DD."
        if not COMPANIES_FILE.is_file():
            return f"No company list found. Create {COMPANIES_FILE} with one company per line."
        companies = [ln.strip() for ln in COMPANIES_FILE.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if not companies:
            return f"{COMPANIES_FILE} is empty."
        try:
            top = max(1, min(int(top), 25))
        except (TypeError, ValueError):
            top = 5
        con = sqlite3.connect(INDEX_DB)
        results = []
        for name in companies:
            term = _fts(name)
            if not term:
                continue
            try:
                n = con.execute(
                    "SELECT COUNT(*) FROM docs_fts "
                    "JOIN docs d ON d.doc_id = docs_fts.doc_id AND d.category = docs_fts.category "
                    "WHERE docs_fts MATCH ? AND d.category = ? AND d.resolved_date BETWEEN ? AND ?",
                    (term, CATEGORY, start_date, end_date)).fetchone()[0]
            except Exception:
                n = 0
            if n:
                results.append((name, n))
        con.close()
        if not results:
            return f"No shipments to any listed company between {start_date} and {end_date}."
        results.sort(key=lambda x: x[1], reverse=True)
        results = results[:top]
        return "\n".join([f"Top {len(results)} companies shipped to between {start_date} and {end_date}:"]
                         + [f"- {name}: {n} shipment(s)" for name, n in results])
