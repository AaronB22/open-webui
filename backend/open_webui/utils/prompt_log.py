"""Pilot prompt logging: append every chat prompt to logs/prompts.log.
One line per request: timestamp | user | model | prompt.
Isolated - imported and called once from main.chat_completion. Never raises.
"""
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_DIR = Path(os.environ.get(
    "PROMPT_LOG_DIR",
    Path(__file__).resolve().parent.parent / "data" / "logs",
))
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "prompts.log"

_logger = logging.getLogger("owui.prompts")
_logger.setLevel(logging.INFO)
_logger.propagate = False
if not _logger.handlers:
    _h = RotatingFileHandler(LOG_FILE, maxBytes=10 * 1024 * 1024,
                             backupCount=5, encoding="utf-8")
    _h.setFormatter(logging.Formatter("%(asctime)s | %(message)s"))
    _logger.addHandler(_h)


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # multimodal: keep the text parts
        return " ".join(
            p.get("text", "") for p in content
            if isinstance(p, dict) and p.get("type") == "text"
        ).strip()
    return ""


def _attached_knowledge(form_data: dict) -> list:
    """Knowledge bases / files attached to the request (form_data['files'])."""
    out = []
    for f in form_data.get("files") or []:
        if not isinstance(f, dict):
            continue
        ftype = f.get("type", "file")
        label = f.get("name") or f.get("id") or "unknown"
        out.append(f"{ftype}:{label}")
    return out


def _last_user_prompt(form_data: dict) -> str:
    # Open WebUI's /api/chat/completions sends the new prompt in 'user_message'.
    um = form_data.get("user_message")
    if isinstance(um, str) and um.strip():
        return um
    if isinstance(um, dict):
        text = _content_text(um.get("content"))
        if text:
            return text
    # Fallback: OpenAI-compatible calls that send a 'messages' array.
    for msg in reversed(form_data.get("messages") or []):
        if msg.get("role") == "user":
            text = _content_text(msg.get("content"))
            if text:
                return text
    return ""


def log_prompt(user, form_data: dict) -> None:
    try:
        who = getattr(user, "email", None) or getattr(user, "id", "unknown")
        model = form_data.get("model", "?")
        prompt = _last_user_prompt(form_data).replace("\n", " ").strip()
        tools = form_data.get("tool_ids") or []
        knowledge = _attached_knowledge(form_data)
        _logger.info(f"user={who} | model={model} | tools={tools} | knowledge={knowledge} | prompt={prompt!r}")
    except Exception:
        logging.getLogger(__name__).exception("prompt logging failed")
