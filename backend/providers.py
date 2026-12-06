"""
Bring-your-own-AI: free / local providers behind one interface.

Gemini, Groq, OpenRouter, Ollama and any "OpenAI-compatible" server all speak
the same /chat/completions format, so one engine covers them. Claude keeps its
own engine (Anthropic SDK, schema-enforced outputs).

Open models don't all support strict JSON schemas, so this engine:
  1. asks for JSON mode and pastes the schema into the prompt,
  2. validates the reply against the schema and fixes small slips
     (wrong enum case, number as string, missing list),
  3. retries once with the error message if the JSON is unusable.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time

import httpx

from . import prompts as P

PROVIDERS = {
    "gemini": {
        "label": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
        "needs_key": True,
        "key_url": "https://aistudio.google.com/apikey",
        "note": "Free tier with a Google account.",
    },
    "groq": {
        "label": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "model": "llama-3.3-70b-versatile",
        "needs_key": True,
        "key_url": "https://console.groq.com/keys",
        "note": "Free tier, very fast open models.",
    },
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "meta-llama/llama-3.3-70b-instruct:free",
        "needs_key": True,
        "key_url": "https://openrouter.ai/keys",
        "note": "Many models; ones ending in :free cost nothing.",
    },
    "ollama": {
        "label": "Ollama (on this computer)",
        "base_url": "http://localhost:11434/v1",
        "model": "llama3.1",
        "needs_key": False,
        "key_url": "https://ollama.com/download",
        "note": "Runs offline. Install Ollama, then run: ollama pull llama3.1",
    },
    "claude": {
        "label": "Anthropic Claude",
        "base_url": "",
        "model": "claude-opus-5-5",
        "needs_key": True,
        "key_url": "https://console.anthropic.com/settings/keys",
        "note": "Best quality. Paid API.",
    },
    "custom": {
        "label": "Other (OpenAI-compatible)",
        "base_url": "",
        "model": "",
        "needs_key": False,
        "key_url": "",
        "note": "LM Studio, Together, Mistral, DeepSeek, vLLM... paste the base URL ending in /v1.",
    },
    "demo": {
        "label": "Offline demo AI",
        "base_url": "",
        "model": "rules",
        "needs_key": False,
        "key_url": "",
        "note": "No key, no internet. Rule-based stand-in so the demo never fails.",
    },
}


# --------------------------------------------------------------------------
# Schema check + gentle repair
# --------------------------------------------------------------------------
class SchemaError(ValueError):
    pass


def _coerce(value, schema, path):
    t = schema.get("type")
    if t == "object":
        if not isinstance(value, dict):
            raise SchemaError(f"{path} must be an object")
        out = {}
        for key, sub in schema["properties"].items():
            if key not in value:
                if sub.get("type") == "array":
                    out[key] = []
                    continue
                if sub.get("type") == "string" and "enum" not in sub:
                    out[key] = ""
                    continue
                raise SchemaError(f"missing field '{path}.{key}'")
            out[key] = _coerce(value[key], sub, f"{path}.{key}")
        return out
    if t == "array":
        if value is None:
            return []
        if not isinstance(value, list):
            value = [value]
        return [_coerce(v, schema["items"], f"{path}[]") for v in value]
    if t == "string":
        s = "" if value is None else str(value)
        if "enum" in schema:
            norm = lambda x: re.sub(r"[^a-z0-9]", "", x.lower())
            hit = next((e for e in schema["enum"] if norm(e) == norm(s)), None)
            hit = hit or next((e for e in schema["enum"] if norm(s) and (norm(s) in norm(e) or norm(e) in norm(s))), None)
            if not hit:
                raise SchemaError(f"{path} must be one of {schema['enum']}, got '{s}'")
            return hit
        return s
    if t == "integer":
        try:
            return int(round(float(value)))
        except (TypeError, ValueError):
            raise SchemaError(f"{path} must be a whole number")
    if t == "number":
        try:
            v = float(value)
        except (TypeError, ValueError):
            raise SchemaError(f"{path} must be a number")
        return v / 100 if v > 1 and path.endswith("confidence") else v
    if t == "boolean":
        if isinstance(value, str):
            return value.strip().lower() in ("true", "yes", "1")
        return bool(value)
    return value


def parse_and_validate(text: str, schema: dict) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise SchemaError("reply did not contain a JSON object")
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        raise SchemaError(f"invalid JSON: {e}")
    return _coerce(data, schema, "$")


# --------------------------------------------------------------------------
# OpenAI-compatible engine (Gemini, Groq, OpenRouter, Ollama, custom)
# --------------------------------------------------------------------------
class OpenAICompatEngine:
    name = "byo"

    def __init__(self, provider: str, api_key: str = "", model: str = "", base_url: str = ""):
        cfg = PROVIDERS[provider]
        self.provider = provider
        self.base_url = (base_url or cfg["base_url"]).rstrip("/")
        self.model = model or cfg["model"]
        if not self.base_url or not self.model:
            raise ValueError("Base URL and model are required")
        self.api_key = api_key
        self.label = f"{cfg['label'].split(' (')[0]} ({self.model})"
        self.http = httpx.Client(timeout=httpx.Timeout(120.0, connect=10.0))

    def _chat(self, messages, json_mode=True):
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self.provider == "openrouter":
            headers["X-Title"] = "ResolveAI student project"
        body = {"model": self.model, "messages": messages, "temperature": 0.2}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        r = self.http.post(f"{self.base_url}/chat/completions", headers=headers, json=body)
        if r.status_code == 400 and json_mode:  # some servers reject response_format: retry without it
            return self._chat(messages, json_mode=False)
        if r.status_code >= 400:
            msg = r.text[:300]
            try:
                msg = r.json().get("error", {}).get("message", msg) if isinstance(r.json(), dict) else msg
            except Exception:
                pass
            raise RuntimeError(f"{PROVIDERS[self.provider]['label']} returned {r.status_code}: {msg}")
        data = r.json()
        return data["choices"][0]["message"]["content"] or "", data.get("usage") or {}

    def run_stage(self, stage, prompt_text, schema, context):
        t0 = time.time()
        instructions = (
            prompt_text
            + "\n\nReply with ONE JSON object only (no prose, no code fences) that matches this JSON Schema "
              "exactly, using only the allowed enum values:\n"
            + json.dumps(schema)
        )
        messages = [{"role": "system", "content": P.SYSTEM}, {"role": "user", "content": instructions}]
        usage_in = usage_out = 0
        last_err = None
        for attempt in range(2):
            text, usage = self._chat(messages)
            usage_in += usage.get("prompt_tokens", 0)
            usage_out += usage.get("completion_tokens", 0)
            try:
                data = parse_and_validate(text, schema)
                break
            except SchemaError as e:
                last_err = e
                messages += [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": f"That JSON was not valid: {e}. Send the corrected JSON object only."},
                ]
        else:
            raise RuntimeError(f"Model output did not match the schema after a retry ({last_err})")
        return data, {
            "engine": self.label,
            "latency_ms": int((time.time() - t0) * 1000),
            "input_tokens": usage_in or len(instructions) // 4,
            "output_tokens": usage_out or len(json.dumps(data)) // 4,
        }

    def ping(self):
        text, _ = self._chat(
            [{"role": "user", "content": 'Reply with this JSON only: {"ok": true}'}], json_mode=True
        )
        if "ok" not in text.lower():
            raise RuntimeError(f"Unexpected reply: {text[:120]}")


# --------------------------------------------------------------------------
# Per-browser sessions: the key lives only in this process's memory
# --------------------------------------------------------------------------
SESSIONS: dict[str, dict] = {}
LAST_ENGINE = None
MAX_SESSIONS = 500
_SECRET = os.getenv("SESSION_SECRET", "resolveai-stateless-session-key").encode("utf-8")


def _encode_stateless(cfg: dict) -> str:
    raw = json.dumps(cfg, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    pad = hashlib.sha256(_SECRET).digest()
    masked = bytes(b ^ pad[i % len(pad)] for i, b in enumerate(raw))
    payload = base64.urlsafe_b64encode(masked).decode("ascii").rstrip("=")
    sig = hmac.new(_SECRET, payload.encode("ascii"), hashlib.sha256).hexdigest()[:16]
    return f"st_{payload}.{sig}"


def _decode_stateless(token: str) -> dict | None:
    if not token or not token.startswith("st_") or "." not in token:
        return None
    payload, sig = token[3:].split(".", 1)
    expected = hmac.new(_SECRET, payload.encode("ascii"), hashlib.sha256).hexdigest()[:16]
    if not hmac.compare_digest(sig, expected):
        return None
    padded = payload + "=" * (-len(payload) % 4)
    masked = base64.urlsafe_b64decode(padded.encode("ascii"))
    pad = hashlib.sha256(_SECRET).digest()
    raw = bytes(b ^ pad[i % len(pad)] for i, b in enumerate(masked))
    return json.loads(raw.decode("utf-8"))


def build_engine(provider: str, api_key: str = "", model: str = "", base_url: str = ""):
    from .engines import ClaudeEngine, DemoEngine

    if provider not in PROVIDERS:
        raise ValueError(f"Unknown provider '{provider}'")
    cfg = PROVIDERS[provider]
    if cfg["needs_key"] and not api_key.strip():
        raise ValueError(f"{cfg['label']} needs an API key")
    if provider == "demo":
        eng = DemoEngine(delay=float(os.getenv("DEMO_DELAY", "0.9")))
    elif provider == "claude":
        eng = ClaudeEngine(api_key=api_key.strip(), model=model or cfg["model"])
    else:
        eng = OpenAICompatEngine(provider, api_key.strip(), model.strip(), base_url.strip())
    eng._session_cfg = {"provider": provider, "api_key": api_key.strip(), "model": model.strip(), "base_url": base_url.strip()}
    return eng


def create_session(engine) -> str:
    if len(SESSIONS) >= MAX_SESSIONS:
        SESSIONS.pop(next(iter(SESSIONS)))
    global LAST_ENGINE
    cfg = getattr(engine, "_session_cfg", None)
    token = _encode_stateless(cfg) if cfg else secrets.token_urlsafe(24)
    SESSIONS[token] = {"engine": engine, "created": time.time()}
    LAST_ENGINE = engine  # background automation uses the AI an agent picked most recently
    return token


def engine_for(token: str | None, default):
    s = SESSIONS.get(token or "")
    if s:
        return s["engine"]
    cfg = _decode_stateless(token or "")
    if cfg:
        try:
            eng = build_engine(**cfg)
            SESSIONS[token] = {"engine": eng, "created": time.time()}
            return eng
        except Exception:
            return default
    return default
