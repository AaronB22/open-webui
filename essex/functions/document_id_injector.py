"""
title: Document ID Injector
description: When a message references a document by its number, injects that document's full OCR text AND its ship/record date into the context, and emits a source citation. Answers "tell me about X", "list details of X", and "when was X shipped".
version: 0.3.0
"""
import re
import sqlite3
from pathlib import Path
from typing import Optional, Callable, Awaitable, Any

OCR_CACHE = Path(r"E:\ocr_cache")
INDEX_DB = Path(r"E:\index\docs.db")
MAX_CHARS = 12000
RE_ID = re.compile(r"\b(\d{6,7})\b")


def _find_doc(doc_id: str):
    if not OCR_CACHE.is_dir():
        return None, None
    for d in OCR_CACHE.iterdir():
        if d.is_dir() and not d.name.startswith("_"):
            p = d / f"{doc_id}.md"
            if p.is_file():
                return p.read_text(encoding="utf-8", errors="ignore").strip(), d.name
    return None, None


def _ship_date(doc_id: str):
    """Return (date, source) for a doc from the index, or (None, None)."""
    if not INDEX_DB.is_file():
        return None, None
    try:
        con = sqlite3.connect(INDEX_DB)
        row = con.execute(
            "SELECT resolved_date, date_source FROM docs WHERE doc_id=? AND resolved_date IS NOT NULL "
            "ORDER BY resolved_date DESC LIMIT 1", (doc_id,)).fetchone()
        con.close()
        if row:
            return row[0], row[1]
    except Exception:
        pass
    return None, None


class Filter:
    def __init__(self):
        pass

    def _text(self, content) -> str:
        if isinstance(content, list):
            return " ".join(p.get("text", "") for p in content
                            if isinstance(p, dict) and p.get("type") == "text")
        return content or ""

    async def inlet(
        self,
        body: dict,
        __event_emitter__: Optional[Callable[[Any], Awaitable[None]]] = None,
        __user__: Optional[dict] = None,
    ) -> dict:
        try:
            messages = body.get("messages", [])
            last = None
            for m in reversed(messages):
                if m.get("role") == "user":
                    last = m
                    break
            if not last:
                return body

            text = self._text(last.get("content"))
            for doc_id in RE_ID.findall(text):
                content, cat = _find_doc(doc_id)
                if content:
                    full = content
                    if len(content) > MAX_CHARS:
                        content = content[:MAX_CHARS] + "\n\n[...document truncated...]"
                    filename = f"{doc_id}.pdf"
                    sdate, ssrc = _ship_date(doc_id)
                    date_line = ""
                    if sdate:
                        origin = "printed on the document" if ssrc == "printed" else "from the database record"
                        date_line = (f"Ship/record date of {doc_id}: {sdate} ({origin}). "
                                     f"Use this if asked when it was shipped.\n")
                    injection = (
                        f"\n\n---\n{date_line}"
                        f"Full extracted text of document {doc_id} ({cat}), provided for this "
                        f"question. List the document's details from this content and cite "
                        f"{filename}:\n{content}\n---"
                    )
                    if isinstance(last.get("content"), str):
                        last["content"] = last["content"] + injection
                    else:
                        last["content"] = text + injection

                    if __event_emitter__:
                        await __event_emitter__({
                            "type": "citation",
                            "data": {
                                "document": [full],
                                "metadata": [{"source": filename, "category": cat,
                                              "ship_date": sdate or ""}],
                                "source": {"name": filename},
                            },
                        })
                    break  # first matching document is enough
        except Exception:
            pass
        return body
