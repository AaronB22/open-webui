"""
title: Shipments Query Injector
description: Handles "how many [from <customer>]", "latest N [from <customer>]", and "details of the last" by querying the index and injecting the answer. Fires automatically (no tool-calling). Customer matching is word-based (punctuation-insensitive).
version: 0.4.0
"""
import re
import sqlite3
from pathlib import Path
from typing import Optional, Callable, Awaitable, Any

INDEX_DB = Path(r"E:\index\docs.db")
OCR_CACHE = Path(r"E:\ocr_cache")
MAX_CHARS = 12000
DEFAULT_COUNT = 10

RE_HOWMANY = re.compile(r"\bhow many\b", re.I)
RE_LATEST = re.compile(r"\b(latest|most recent|newest|recent|last)\b", re.I)
RE_COUNT = re.compile(r"\b(?:latest|recent|newest|top|last)\s+(\d{1,3})\b", re.I)
RE_CUSTOMER = re.compile(r"\b(?:for|from|to)\s+(.+?)\s*(?:\?|\.|$)", re.I)
RE_DETAIL = re.compile(r"\bdetail", re.I)


def _fts(customer):
    toks = re.findall(r"[A-Za-z0-9]+", customer or "")
    return " AND ".join(toks)


def _categories(con):
    try:
        return [r[0] for r in con.execute("SELECT DISTINCT category FROM docs").fetchall()]
    except Exception:
        return []


def _pick_category(model, cats):
    m = (model or "").lower()
    for c in cats:
        if c.lower() in m or m in c.lower():
            return c
    return cats[0] if cats else None


def _find_ocr(doc_id: str):
    if not OCR_CACHE.is_dir():
        return None, None
    for d in OCR_CACHE.iterdir():
        if d.is_dir() and not d.name.startswith("_"):
            p = d / f"{doc_id}.md"
            if p.is_file():
                return p.read_text(encoding="utf-8", errors="ignore").strip(), d.name
    return None, None


class Filter:
    def __init__(self):
        pass

    def _text(self, content) -> str:
        if isinstance(content, list):
            return " ".join(p.get("text", "") for p in content
                            if isinstance(p, dict) and p.get("type") == "text")
        return content or ""

    def _customer(self, text):
        m = RE_CUSTOMER.search(text)
        return m.group(1).strip().strip(".").strip() if m else ""

    async def inlet(
        self,
        body: dict,
        __event_emitter__: Optional[Callable[[Any], Awaitable[None]]] = None,
        __user__: Optional[dict] = None,
    ) -> dict:
        try:
            if not INDEX_DB.is_file():
                return body
            messages = body.get("messages", [])
            last = None
            for m in reversed(messages):
                if m.get("role") == "user":
                    last = m
                    break
            if not last:
                return body
            text = self._text(last.get("content"))

            is_howmany = bool(RE_HOWMANY.search(text))
            is_latest = bool(RE_LATEST.search(text))
            if not (is_howmany or is_latest):
                return body

            con = sqlite3.connect(INDEX_DB)
            cats = _categories(con)
            cat = _pick_category(body.get("model"), cats)
            if not cat:
                con.close()
                return body
            customer = self._customer(text)
            term = _fts(customer)

            def inject(msg):
                if isinstance(last.get("content"), str):
                    last["content"] = last["content"] + msg
                else:
                    last["content"] = text + msg

            # --- "how many ... [from customer]" ---
            if is_howmany:
                if term:
                    try:
                        n = con.execute(
                            "SELECT COUNT(1) FROM docs_fts "
                            "JOIN docs d ON d.doc_id = docs_fts.doc_id AND d.category = docs_fts.category "
                            "WHERE docs_fts MATCH ? AND d.category = ?", (term, cat)).fetchone()[0]
                    except Exception:
                        n = 0
                else:
                    n = con.execute("SELECT COUNT(1) FROM docs WHERE category = ?", (cat,)).fetchone()[0]
                con.close()
                who = f" from {customer}" if customer else ""
                inject(f"\n\n---\nINDEX RESULT (authoritative): there are {n} {cat} document(s){who}. "
                       f"State exactly this count as the answer; do not use the knowledge base.\n---")
                return body

            # --- "latest N [from customer]" (+ details variant) ---
            want_details = bool(RE_DETAIL.search(text))
            count = 1 if want_details else DEFAULT_COUNT
            mc = RE_COUNT.search(text)
            if mc:
                count = max(1, min(int(mc.group(1)), 50))

            if term:
                try:
                    rows = con.execute(
                        "SELECT d.filename, d.resolved_date, d.doc_id FROM docs_fts "
                        "JOIN docs d ON d.doc_id = docs_fts.doc_id AND d.category = docs_fts.category "
                        "WHERE docs_fts MATCH ? AND d.category = ? AND d.resolved_date IS NOT NULL "
                        "ORDER BY d.resolved_date DESC LIMIT ?", (term, cat, count)).fetchall()
                except Exception:
                    rows = []
            else:
                rows = con.execute(
                    "SELECT filename, resolved_date, doc_id FROM docs "
                    "WHERE category = ? AND resolved_date IS NOT NULL "
                    "ORDER BY resolved_date DESC LIMIT ?", (cat, count)).fetchall()
            con.close()

            who = f" from {customer}" if customer else ""
            if not rows:
                inject(f"\n\n---\nNo {cat} documents{who} in the index. Tell the user none were found{who}.\n---")
                return body

            if want_details:
                top_fn, top_date, top_id = rows[0]
                content, _ = _find_ocr(top_id)
                if content:
                    full = content
                    if len(content) > MAX_CHARS:
                        content = content[:MAX_CHARS] + "\n\n[...truncated...]"
                    inject(f"\n\n---\nMost recent {cat} document{who} is {top_fn} (date {top_date}). "
                           f"Full text below — list its details and cite {top_fn}:\n{content}\n---")
                    if __event_emitter__:
                        await __event_emitter__({"type": "citation",
                            "data": {"document": [full], "metadata": [{"source": top_fn, "date": top_date}],
                                     "source": {"name": top_fn}}})
                    return body

            listing = "\n".join(f"- {d}  {fn}" for fn, d, _ in rows)
            inject(f"\n\n---\nMost recent {len(rows)} {cat} document(s){who}, newest first, from the index. "
                   f"Present these as the answer:\n{listing}\n---")
            if __event_emitter__:
                for fn, d, _ in rows:
                    await __event_emitter__({"type": "citation",
                        "data": {"document": [f"{fn} ({d})"], "metadata": [{"source": fn}],
                                 "source": {"name": fn}}})
        except Exception:
            pass
        return body
