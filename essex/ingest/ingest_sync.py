#!/usr/bin/env python3
r"""
Sequential ingest using Docling's SYNC endpoint (/v1/convert/file).
The async queue (/async + poll) hangs on 'pending' on this box, so we skip it.

One category, one file at a time. Resumes: skips files already in the KB or
marked .done. Filename header is injected so name/number lookups work.

    python ingest_sync.py            # Shipments (default)
    python ingest_sync.py Quotes
"""
import os, sys, time
from datetime import datetime
from pathlib import Path
import requests


def _load_env():
    here = Path(__file__).resolve().parent
    for path in (here / ".env", here.parent / ".env"):
        if path.is_file():
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()

OPENWEBUI_URL = os.environ.get("OPENWEBUI_URL", "http://localhost:8081").rstrip("/")
DOCLING_URL   = os.environ.get("DOCLING_URL", "http://localhost:5001").rstrip("/")
API_KEY       = os.environ.get("OPENWEBUI_API_KEY", "")
STAGING_ROOT  = Path(os.environ.get("STAGING_ROOT", r"E:\Staging"))
OCR_CACHE     = Path(os.environ.get("OCR_CACHE_DIR", r"E:\ocr_cache"))
DONE_DIR      = OCR_CACHE / "_done"
HEADERS       = {"Authorization": f"Bearer {API_KEY}"}
TIMEOUT       = (10, 900)

CATEGORY = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("CATEGORY", "Shipments")


def say(m):
    print(f"{datetime.now():%H:%M:%S}  {m}", flush=True)


def ocr(pdf, cache):
    if cache.exists():
        return cache.read_text(encoding="utf-8")
    with pdf.open("rb") as f:
        r = requests.post(f"{DOCLING_URL}/v1/convert/file",
                          files={"files": (pdf.name, f, "application/pdf")}, timeout=TIMEOUT)
    r.raise_for_status()
    md = (r.json().get("document") or {}).get("md_content") or ""
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(md, encoding="utf-8")
    return md


def get_or_create_kb(name):
    r = requests.get(f"{OPENWEBUI_URL}/api/v1/knowledge/", headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    p = r.json()
    items = p if isinstance(p, list) else p.get("items", p.get("data", []))
    for kb in items:
        if isinstance(kb, dict) and kb.get("name") == name:
            names = {(f.get("meta") or {}).get("name") or f.get("filename") for f in (kb.get("files") or [])}
            return kb["id"], {n for n in names if n}
    r = requests.post(f"{OPENWEBUI_URL}/api/v1/knowledge/create",
                      headers=HEADERS, json={"name": name, "description": f"OCR ingest of {name}"}, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()["id"], set()


def upload(pdf):
    with pdf.open("rb") as f:
        r = requests.post(f"{OPENWEBUI_URL}/api/v1/files/", params={"process": "false"},
                          files={"file": (pdf.name, f, "application/pdf")}, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()["id"]


def inject(file_id, pdf_name, md):
    stem = Path(pdf_name).stem
    header = f"Document filename: {pdf_name}\nDocument ID: {stem}\nShipment / order / quote number: {stem}\n\n"
    body = md.strip() or "[No text could be extracted from this scanned document.]"
    r = requests.post(f"{OPENWEBUI_URL}/api/v1/retrieval/process/file",
                      headers=HEADERS, json={"file_id": file_id, "content": header + body}, timeout=TIMEOUT)
    r.raise_for_status()


def add(kb_id, file_id):
    r = requests.post(f"{OPENWEBUI_URL}/api/v1/knowledge/{kb_id}/file/add",
                      headers=HEADERS, json={"file_id": file_id}, timeout=TIMEOUT)
    r.raise_for_status()


def main():
    if not API_KEY:
        sys.exit("OPENWEBUI_API_KEY not set (.env)")
    cat_dir = STAGING_ROOT / CATEGORY
    if not cat_dir.is_dir():
        sys.exit(f"Not found: {cat_dir}")

    kb_id, done_names = get_or_create_kb(CATEGORY)
    done_dir = DONE_DIR / CATEGORY
    done_dir.mkdir(parents=True, exist_ok=True)

    all_pdfs = sorted(p for p in cat_dir.rglob("*.pdf") if p.is_file())
    pending = [p for p in all_pdfs
               if f"{p.stem}.pdf" not in done_names and not (done_dir / f"{p.stem}.done").exists()]
    say(f"[{CATEGORY}] {len(pending)} to ingest, {len(all_pdfs) - len(pending)} already done")

    ok = fail = 0
    run_t = time.monotonic()
    for i, pdf in enumerate(pending, 1):
        t = time.monotonic()
        try:
            md = ocr(pdf, OCR_CACHE / CATEGORY / f"{pdf.stem}.md")
            fid = upload(pdf)
            inject(fid, pdf.name, md)
            add(kb_id, fid)
            (done_dir / f"{pdf.stem}.done").write_text(datetime.now().isoformat(), encoding="utf-8")
            ok += 1
            say(f"[{i}/{len(pending)}] DONE {pdf.name} ({len(md):,} chars, {time.monotonic()-t:.0f}s)")
        except Exception as e:
            fail += 1
            say(f"[{i}/{len(pending)}] FAILED {pdf.name}: {e}")

    say(f"[{CATEGORY}] finished in {time.monotonic()-run_t:.0f}s. Ingested {ok}, failed {fail}.")


if __name__ == "__main__":
    main()
