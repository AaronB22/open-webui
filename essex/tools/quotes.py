"""
title: Quotes Query
description: Latest quotes, details by number, count by company, quotes for a part, quote total, highest-value quotes in a date range, and expiring quotes. Backed by E:\\index\\docs.db and the OCR cache.
version: 0.2.0
"""
import re
import sqlite3
from collections import Counter
from datetime import date
from pathlib import Path

INDEX_DB = Path(r"E:\index\docs.db")
OCR_CACHE = Path(r"E:\ocr_cache")
CATEGORY = "Quotes"
MAX_CHARS = 12000


def _valid(s):
    try:
        date.fromisoformat(s)
        return True
    except Exception:
        return False


def _fts(customer):
    toks = re.findall(r"[A-Za-z0-9]+", customer or "")
    return " AND ".join(toks)


def _money(v):
    return f"${v:,.2f}" if isinstance(v, (int, float)) else str(v)


class Tools:
    def __init__(self):
        pass

    def get_latest_quotes(self, count: int = 10, customer: str = "") -> str:
        """
        Get the most recent quotes by date, newest first. Use for "latest quotes",
        "latest N quotes", or "latest quotes from <company>".
        :param count: How many quotes to return (default 10).
        :param customer: Optional company name to filter by. Blank = all.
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
            return f"No quotes found{who}."
        return "\n".join([f"Most recent {len(rows)} quote(s){who}, newest first:"]
                         + [f"- {d}  {fn}" for fn, d in rows])

    def get_quote_details(self, quote_id: str) -> str:
        """
        Get the full details/contents of a specific quote by its number.
        :param quote_id: The quote number, e.g. 998302 (with or without .pdf).
        """
        doc_id = quote_id.strip().replace(".pdf", "").replace(".PDF", "").strip()
        path = OCR_CACHE / CATEGORY / f"{doc_id}.md"
        if not path.is_file():
            return f"No quote {doc_id} found in the OCR cache."
        text = path.read_text(encoding="utf-8", errors="ignore").strip()
        if not text:
            return f"Quote {doc_id} has no extracted text (image-only scan)."
        if len(text) > MAX_CHARS:
            text = text[:MAX_CHARS] + "\n\n[...truncated...]"
        return f"Full text of quote {doc_id}. List its details from this:\n\n{text}"

    def count_quotes(self, customer: str = "") -> str:
        """
        Count quotes, optionally only those from a specific company. Use for
        "how many quotes" or "how many quotes from <company>".
        :param customer: Optional company name. Blank = count all quotes.
        """
        con = sqlite3.connect(INDEX_DB)
        term = _fts(customer)
        if term:
            n = con.execute(
                "SELECT COUNT(1) FROM docs_fts "
                "JOIN docs d ON d.doc_id = docs_fts.doc_id AND d.category = docs_fts.category "
                "WHERE docs_fts MATCH ? AND d.category = ?", (term, CATEGORY)).fetchone()[0]
        else:
            n = con.execute("SELECT COUNT(1) FROM docs WHERE category = ?", (CATEGORY,)).fetchone()[0]
        con.close()
        who = f" from {customer.strip()}" if term else ""
        return f"There are {n} quote(s){who}."

    def quotes_for_part(self, part_number: str, count: int = 20) -> str:
        """
        Find quotes that reference a specific part number. Use for "quotes for part
        51U760".
        :param part_number: The part number to look for.
        :param count: Max quotes to return (default 20).
        """
        pn = part_number.strip().upper()
        if not pn:
            return "Please provide a part number."
        try:
            count = max(1, min(int(count), 50))
        except (TypeError, ValueError):
            count = 20
        con = sqlite3.connect(INDEX_DB)
        rows = con.execute(
            "SELECT filename, resolved_date FROM docs WHERE category = ? AND parts LIKE ? "
            "ORDER BY resolved_date DESC LIMIT ?", (CATEGORY, f"%{pn}%", count)).fetchall()
        con.close()
        if not rows:
            return f"No quotes reference part {pn}."
        return "\n".join([f"Quotes referencing part {pn}:"]
                         + [f"- {d or 'no date'}  {fn}" for fn, d in rows])

    def top_parts(self, top: int = 10) -> str:
        """
        Which part numbers appear in the most quotes. Use for "what part number has the
        most quotes" or "most quoted parts".
        :param top: How many top parts to return (default 10).
        """
        try:
            top = max(1, min(int(top), 50))
        except (TypeError, ValueError):
            top = 10
        con = sqlite3.connect(INDEX_DB)
        rows = con.execute("SELECT parts FROM docs WHERE category = ? AND parts != ''",
                           (CATEGORY,)).fetchall()
        con.close()
        cnt = Counter()
        for (parts,) in rows:
            for p in set(parts.split(",")):
                if p:
                    cnt[p] += 1
        if not cnt:
            return "No part numbers are indexed for quotes."
        return "\n".join(["Part numbers appearing in the most quotes:"]
                         + [f"- {p}: {n} quote(s)" for p, n in cnt.most_common(top)])

    def get_quote_total(self, quote_id: str) -> str:
        """
        Get the dollar total of a specific quote by its number. Use for "what's the
        total of quote X".
        :param quote_id: The quote number.
        """
        doc_id = quote_id.strip().replace(".pdf", "").strip()
        con = sqlite3.connect(INDEX_DB)
        row = con.execute("SELECT value FROM docs WHERE category = ? AND doc_id = ?",
                          (CATEGORY, doc_id)).fetchone()
        con.close()
        if row is None:
            return f"No quote {doc_id} in the index."
        if row[0] is None:
            return f"Quote {doc_id} has no total captured (OCR didn't read a labeled total)."
        return f"The total on quote {doc_id} is {_money(row[0])}."

    def highest_value_quotes_in_range(self, start_date: str, end_date: str, top: int = 5) -> str:
        """
        The highest-value quotes within a date range. Use for "what quotes had the
        highest value from X to Y".
        :param start_date: Start date, YYYY-MM-DD.
        :param end_date: End date, YYYY-MM-DD.
        :param top: How many to return (default 5).
        """
        if not (_valid(start_date) and _valid(end_date)):
            return "Please give both dates as YYYY-MM-DD."
        try:
            top = max(1, min(int(top), 25))
        except (TypeError, ValueError):
            top = 5
        con = sqlite3.connect(INDEX_DB)
        rows = con.execute(
            "SELECT filename, resolved_date, value FROM docs WHERE category = ? "
            "AND value IS NOT NULL AND resolved_date BETWEEN ? AND ? "
            "ORDER BY value DESC LIMIT ?", (CATEGORY, start_date, end_date, top)).fetchall()
        con.close()
        if not rows:
            return f"No quotes with a captured total between {start_date} and {end_date}."
        return "\n".join([f"Top {len(rows)} highest-value quote(s) between {start_date} and {end_date}:"]
                         + [f"- {_money(v)}  {fn}  ({d})" for fn, d, v in rows])

    def expiring_quotes(self, before_date: str = "", count: int = 20) -> str:
        """
        Quotes by expiration/validity date. Use for "which quotes are expiring" or
        "quotes expiring before X". Only quotes whose validity date was captured appear.
        :param before_date: Optional YYYY-MM-DD - only quotes expiring on/before this date.
        :param count: Max quotes to return (default 20).
        """
        try:
            count = max(1, min(int(count), 50))
        except (TypeError, ValueError):
            count = 20
        con = sqlite3.connect(INDEX_DB)
        if before_date.strip():
            if not _valid(before_date):
                con.close(); return "before_date must be YYYY-MM-DD."
            rows = con.execute(
                "SELECT filename, expiry FROM docs WHERE category = ? AND expiry IS NOT NULL "
                "AND expiry <= ? ORDER BY expiry ASC LIMIT ?",
                (CATEGORY, before_date, count)).fetchall()
        else:
            rows = con.execute(
                "SELECT filename, expiry FROM docs WHERE category = ? AND expiry IS NOT NULL "
                "ORDER BY expiry ASC LIMIT ?", (CATEGORY, count)).fetchall()
        con.close()
        if not rows:
            return "No quotes with a captured expiration date match."
        head = "Quotes by expiration date"
        head += f" on/before {before_date}:" if before_date.strip() else " (soonest first):"
        return "\n".join([head] + [f"- expires {e}  {fn}" for fn, e in rows])
