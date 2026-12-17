"""Local open-source LLM through Ollama. It only reads one user message and proposes field changes.

Nothing here saves data or issues numbers (CLAUDE.md rule 3): services/assistant.py validates every
proposal. Any failure (Ollama not running, broken, slow, bad JSON) returns None and the chat carries on
with its built-in parser."""
from __future__ import annotations

import json
import logging
import os
import urllib.request

log = logging.getLogger(__name__)
DEFAULT_MODEL = "phi4-mini:latest"


def _url(path: str) -> str:
    return os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/") + path


def model_name() -> str:
    return os.environ.get("OLLAMA_MODEL", DEFAULT_MODEL)


def enabled() -> bool:
    # Cloud deployments cannot reach a developer's local Ollama instance. Opt in locally
    # with LLM_ENABLED=1 instead of making every unconfigured deployment wait on localhost.
    return os.environ.get("LLM_ENABLED", "0") != "0"


def _post(path: str, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(_url(path), json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def chat_json(system: str, user: str, schema: dict, timeout: float = 90) -> dict | None:
    if not enabled():
        return None
    try:
        r = _post("/api/chat", {
            "model": model_name(), "stream": False, "format": schema, "keep_alive": "30m",
            "options": {"temperature": 0, "num_ctx": 2048},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}, timeout)
        out = json.loads(r["message"]["content"])
        return out if isinstance(out, dict) else None
    except (OSError, ValueError, KeyError, TypeError) as exc:   # URLError/HTTPError are OSError
        log.warning("LLM unavailable: %s", exc)
        return None


def status() -> tuple[bool, str]:
    """(working, message for the page). Loads the model, so a broken install is reported honestly."""
    if not enabled():
        return False, "The language model is switched off."
    try:
        _post("/api/generate", {"model": model_name(), "keep_alive": "30m", "stream": False}, 90)
        return True, f"Language model ready: {model_name()} (runs on this computer)."
    except (OSError, ValueError) as exc:
        log.warning("LLM unavailable: %s", exc)
        return False, ("The language model is not available, so type short answers such as '54' or "
                       "'change price to 410'. Everything else works.")
