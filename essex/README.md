# Essex Industries — On-Prem AI Platform (custom code)

This folder holds the **Essex-specific code** layered on top of this Open WebUI fork.
Everything in `essex/` is our work; everything outside it is upstream Open WebUI.
If you're new to the project, start here.

## What the platform is

An on-premises AI document-Q&A and contract-tracking system for Essex Industries.
It is ITAR-sensitive, so **everything runs locally** on the client's own VM — no data
leaves the network. Staff ask natural-language questions in a chat UI and get answers
grounded in Essex's own data (scanned sales documents and the live contract tracker).

It runs on one Windows VM with an NVIDIA Tesla P6 GPU:

- **Open WebUI** (this fork) — the web app and the host for our Tools & Functions.
- **Ollama** — serves the models locally: `qwen3:14b` / `qwen2.5:7b` (chat) and
  `bge-m3` (embeddings).
- **Docling** — OCRs scanned PDFs into text.
- **ChromaDB** (built into Open WebUI) — vector store for semantic search.
- **SQLite + FTS5** — a custom structured index for exact lookups.

## The one idea to understand first: two retrieval paths

Standard RAG (ChromaDB + `bge-m3`) is good at open-ended *"what does this say"*
questions but unreliable for exact facts — counts, date ranges, totals. So the project
uses a second path: a SQLite/FTS5 index with extracted structured fields, queried by
explicit Tool methods. **The model turns a question into a query; the database computes
the answer.** That split is the core design decision.

The **Contract Tracker** is a third, different case: it does not use OCR or either
index. It live-queries the Essex Contract Review Tracker SharePoint list through
Microsoft Graph (DoD/GCC High) on every call, so its answers are never stale. It is the
primary/most-developed tool — read it first.

## Directory map

```
essex/
  tools/        Open WebUI Tools — explicit methods the model calls
    contract_tracker.py   PRIMARY. Live SharePoint query via MS Graph (DoD).
    shipments.py          Latest/count/details/date-range over the SQLite index.
    quotes.py             Quote lookups, totals, parts, expiry over the index.
  functions/    Open WebUI Functions (Filters) — fire automatically, inject answers
    document_id_injector.py       Injects a document's OCR text + date when a number is referenced.
    shipments_query_injector.py   Handles "how many / latest N / details of last".
  ingest/       Run on the VM (not inside Open WebUI)
    ingest_sync.py   PDFs -> Docling OCR -> Open WebUI KB (embeds via bge-m3 -> ChromaDB).
    build_index.py   Cached OCR text -> SQLite/FTS5 structured index.
  docs/
    Architecture_Diagram.svg            Whole-system diagram.
    Code_Reference.docx                 Full annotated source of every file.
    AI_Platform_Operations_Guide.docx   How to start/run/troubleshoot the platform.
```

## How the custom code is deployed (important)

Tools and Functions are **not loaded from this repo at runtime.** In Open WebUI they are
pasted into the admin UI:

- **Tools** → Workspace → Tools. Each tool is bound to its model and driven by that
  model's system prompt. Configuration (e.g. the Contract Tracker's tenant/client/secret,
  SharePoint site, Graph endpoints) lives in the tool's **Valves**, not in code.
- **Functions** → Workspace → Functions. Filters fire automatically on matching messages.

The files here are the **source of truth** — edit here, then paste into the UI (or load
via the UI's import). The `ingest/` scripts run directly from PowerShell on the VM.

## How this fork diverges from upstream Open WebUI

The deployed instance carries a few source-level changes beyond stock Open WebUI (made
on the VM copy; fold them into this fork when you take ownership):

- **Microsoft AD SSO** through the DoD gov cloud, via `ENABLE_OAUTH_SIGNUP` and the
  `MICROSOFT_*` env vars (no code patch needed).
- **AD email validation** patch in `backend/open_webui/routers/auths.py`: an
  `_ad_email_exists()` helper that checks Graph `/users` (by `mail`/`userPrincipalName`)
  using `AD_*` env vars, inserted after the `EMAIL_TAKEN` check.
- **AD group sync** via `OAUTH_GROUP_CLAIM=groups` and the group-management env vars
  (auto-creates groups, currently as GUIDs because the claim emits group IDs).
- Backend is launched with `uvicorn ... --http h11 --loop asyncio` (fixes a WinError
  10054 terminal freeze on this box).
- `.env` lives at the **repo root** (`C:\Repos\open-webui\.env`), not the backend folder.

## Running it

Full startup/troubleshooting steps are in `docs/AI_Platform_Operations_Guide.docx`.
Short version: start Ollama, then Open WebUI; start Docling only when ingesting.
See the guide for exact commands and the health check.

## Known gaps / open items

- Document-level access control is **not fully enforced**: group sync pulls the user's
  AD groups, but retrieval does not yet restrict results by group→data mapping (this is
  the main Phase-2 item).
- `build_index.py` does not yet create the `value`/`expiry` columns that `quotes.py`
  queries — reconcile before relying on quote totals/expiry methods.
- `qwen3:14b` is slow on the P6; full-scale ingest is intended for the new hardware.
