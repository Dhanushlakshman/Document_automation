"""Open-source LLM that only reads one user message and proposes field changes.

Two ways to run the model (CLAUDE.md rule 3 applies to both: nothing here saves data or issues numbers;
services/assistant.py validates every proposal):
  * Ollama on this computer (default).
  * A hosted open-source model through an OpenAI-compatible API (for Streamlit Community Cloud, which cannot
    reach a developer's Ollama). Set LLM_PROVIDER=openai, LLM_BASE_URL, LLM_API_KEY and LLM_MODEL.

Any failure (not running, wrong key, slow, bad JSON) returns None and the chat carries on with its built-in
parser. The API key is only read from the environment and is never logged or shown."""
from __future__ import annotations

import json
import logging
import os
import urllib.request
from urllib.parse import urlparse

log = logging.getLogger(__name__)
DEFAULT_MODEL = "phi4-mini:latest"


def provider() -> str:
    return "openai" if os.environ.get("LLM_PROVIDER", "ollama").strip().lower() in ("openai", "hosted") else "ollama"


def model_name() -> str:
    if provider() == "openai":
        return os.environ.get("LLM_MODEL", "").strip()
    return os.environ.get("OLLAMA_MODEL", DEFAULT_MODEL)


def enabled() -> bool:
    # Opt in with LLM_ENABLED=1, so an unconfigured deployment never waits on a model that is not there.
    return os.environ.get("LLM_ENABLED", "0") != "0"


def _base_url() -> str:
    return os.environ.get("LLM_BASE_URL", "").strip().rstrip("/")


def _host() -> str:
    return urlparse(_base_url()).hostname or ""


def _hosted_problem() -> str | None:
    """Why a hosted model cannot be used, or None when its settings are complete and safe."""
    url = urlparse(_base_url())
    if not _base_url() or not os.environ.get("LLM_API_KEY") or not model_name():
        return "Set LLM_BASE_URL, LLM_API_KEY and LLM_MODEL in the app secrets."
    if url.scheme != "https" and url.hostname not in ("localhost", "127.0.0.1"):
        return "LLM_BASE_URL must start with https:// so the key and messages are encrypted."
    return None


def _request(url: str, body: dict | None, headers: dict, timeout: float) -> dict:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data, {"Content-Type": "application/json", "Accept": "application/json",
                                           "User-Agent": "export-docs-poc/1.0", **headers},
                                 method="GET" if body is None else "POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def _auth() -> dict:
    return {"Authorization": f"Bearer {os.environ.get('LLM_API_KEY', '')}"}


def _ollama(path: str, body: dict, timeout: float) -> dict:
    base = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
    return _request(base + path, body, {}, timeout)


def _hosted_chat(system: str, user: str, schema: dict, timeout: float) -> dict:
    r = _request(_base_url() + "/chat/completions", {
        "model": model_name(), "temperature": 0, "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system + "\nReply with one JSON object only, matching this "
                                                              "JSON schema: " + json.dumps(schema)},
                     {"role": "user", "content": user}]}, _auth(), timeout)
    return json.loads(r["choices"][0]["message"]["content"])


def chat_json(system: str, user: str, schema: dict, timeout: float = 90) -> dict | None:
    if not enabled():
        return None
    try:
        if provider() == "openai":
            if _hosted_problem():
                return None
            out = _hosted_chat(system, user, schema, min(timeout, 45))
        else:
            r = _ollama("/api/chat", {
                "model": model_name(), "stream": False, "format": schema, "keep_alive": "30m",
                "options": {"temperature": 0, "num_ctx": 2048},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}, timeout)
            out = json.loads(r["message"]["content"])
        return out if isinstance(out, dict) else None
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:   # URLError/HTTPError are OSError
        log.warning("LLM unavailable: %s", type(exc).__name__)               # never log the request or the key
        return None


def status() -> tuple[bool, str]:
    """(working, message for the page). Checks the model, so a broken setup is reported honestly."""
    if not enabled():
        return False, "The language model is switched off."
    try:
        if provider() == "openai":
            if problem := _hosted_problem():
                return False, "The language model is not set up. " + problem
            _request(_base_url() + "/models", None, _auth(), 20)
            return True, (f"Language model ready: {model_name()} (open-source model). "
                          f"Your chat messages are sent to {_host()}.")
        _ollama("/api/generate", {"model": model_name(), "keep_alive": "30m", "stream": False}, 90)
        return True, f"Language model ready: {model_name()} (runs on this computer)."
    except (OSError, ValueError) as exc:
        log.warning("LLM unavailable: %s", type(exc).__name__)
        code = getattr(exc, "code", None)            # HTTP status only; never the key or the request
        why = {401: " The API key was refused (401): check LLM_API_KEY.",
               403: " The provider refused the request (403).",
               404: " The address or model was not found (404): check LLM_BASE_URL.",
               429: " The provider says too many requests (429): wait a minute."}.get(code, "")
        if not why and provider() == "openai":
            why = f" ({type(exc).__name__}) Check LLM_BASE_URL, LLM_API_KEY and LLM_MODEL in the secrets."
        if not why:
            why = " Ollama is not reachable here. On Streamlit Cloud set LLM_PROVIDER = \"openai\"."
        return False, ("The language model is not available, so type short answers such as '54' or "
                       "'change price to 410'. Everything else works." + why)
