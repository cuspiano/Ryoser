"""ryoser.ai — ask an AI model about the page you are reading. Standard library only.

Providers: "anthropic" (Messages API) and "openai" (any OpenAI-compatible Chat Completions endpoint:
OpenAI, OpenRouter, Ollama, LM Studio, vLLM, ...). The page is sent as plain text that Ryoser has
already extracted (no HTML, no images), trimmed to `max_chars`, so a question costs a few KB.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Optional
from urllib.parse import urlparse

from . import web

DEFAULT_MAX_CHARS = 12000
DEFAULT_MAX_TOKENS = 1024
ANTHROPIC_VERSION = "2023-06-01"
DEFAULTS = {
    "anthropic": {"base_url": "https://api.anthropic.com", "model": "claude-sonnet-5-5"},
    "openai": {"base_url": "https://api.openai.com/v1", "model": ""},
}
LANGUAGES = {"fa": "Persian (Farsi)", "en": "English", "ar": "Arabic", "tr": "Turkish", "ru": "Russian",
             "de": "German", "fr": "French", "es": "Spanish", "zh": "Chinese", "ja": "Japanese",
             "hi": "Hindi", "ur": "Urdu", "ku": "Kurdish", "az": "Azerbaijani"}


class AIError(Exception):
    pass


def settings(cfg_ai: dict) -> dict:
    """Validate and complete the ryoser.ai table. Raises AIError with an actionable message."""
    provider = str(cfg_ai.get("provider") or "anthropic").lower()
    if provider not in DEFAULTS:
        raise AIError(f'ryoser.ai.provider must be "anthropic" or "openai", not {provider!r}')
    base = str(cfg_ai.get("base_url") or DEFAULTS[provider]["base_url"]).rstrip("/")
    model = str(cfg_ai.get("model") or DEFAULTS[provider]["model"])
    key = str(cfg_ai.get("api_key") or "")
    parsed_base = urlparse(base)
    local = parsed_base.hostname in ("localhost", "127.0.0.1", "::1")
    if parsed_base.scheme not in (("http", "https") if local else ("https",)) or not parsed_base.netloc:
        raise AIError("AI endpoint must use HTTPS (HTTP is allowed only for localhost / loopback model servers).")
    if parsed_base.username or parsed_base.password:
        raise AIError("Do not put credentials in the AI base URL; use the API key setting.")
    if not key and not local:
        raise AIError("No API key. Set ryoser.ai.api_key in config.lua (tip: os.getenv(\"ANTHROPIC_API_KEY\")).")
    if not model:
        raise AIError(f'Set ryoser.ai.model in config.lua (the {provider} provider has no default model).')
    return {"provider": provider, "base_url": base, "model": model, "api_key": key,
            "language": str(cfg_ai.get("language") or ""),
            "max_chars": int(cfg_ai.get("max_chars") or DEFAULT_MAX_CHARS),
            "max_tokens": int(cfg_ai.get("max_tokens") or DEFAULT_MAX_TOKENS),
            "timeout": int(cfg_ai.get("timeout") or 90)}


def page_text(doc, focus: bool, max_chars: int) -> str:
    """Plain text of a document: headings as '#', list bullets kept, no links/URLs, trimmed to max_chars."""
    out = []
    for block in web.focus_blocks(doc.blocks, focus):
        if block.kind == "hr":
            out.append("---")
            continue
        text = "".join(r.text for r in block.runs if r.style != web.F).strip()
        if not text:
            continue
        text = re.sub(r"\[\d+\]|↗\[\d+\]", "", text) if block.kind != "pre" else text
        text = re.sub(r"[ \t]+", " ", text).strip()
        heading = block.runs and block.runs[0].style == web.H
        out.append(("## " + text.lstrip("§› ").strip()) if heading else ((block.prefix or "") + text))
    full = "\n\n".join(out)
    if len(full) <= max_chars:
        return full
    cut = full.rfind("\n\n", 0, max_chars)
    cut = cut if cut > max_chars // 2 else max_chars
    return full[:cut] + f"\n\n[… {len(full) - cut} more characters not sent]"


def system_prompt(language: str) -> str:
    lang = LANGUAGES.get(language.lower(), language) if language else ""
    text = ("You are an assistant built into a text-mode web browser. The user is reading the web page given in "
            "the first message. Answer from the page; if the answer is not in the page, say so plainly. Be concise. "
            "Use plain text: short paragraphs and simple '-' bullets, no tables, no markdown headings, "
            "because the terminal is narrow.")
    if lang:
        text += f" Always answer in {lang}."
    return text


def first_message(url: str, title: str, text: str, request: str) -> str:
    if not text:
        return request
    return f"Page: {title}\nURL: {url}\n\n<page>\n{text}\n</page>\n\n{request}"


def _clean_error(body: bytes, key: str) -> str:
    try:
        data = json.loads(body.decode("utf-8", "replace"))
        err = data.get("error", data)
        msg = err.get("message") if isinstance(err, dict) else str(err)
    except (ValueError, AttributeError):
        msg = body.decode("utf-8", "replace")[:200]
    msg = (msg or "").strip()
    return msg.replace(key, "***") if key else msg


def ask(cfg: dict, messages: list, system: str = "", max_tokens: Optional[int] = None) -> tuple:
    """Send a conversation. Returns (answer_text, bytes_sent, bytes_received). Raises AIError."""
    s = settings(cfg)
    mt = max_tokens or s["max_tokens"]
    if s["provider"] == "anthropic":
        url = s["base_url"] + "/v1/messages"
        headers = {"content-type": "application/json", "anthropic-version": ANTHROPIC_VERSION}
        if s["api_key"]:
            headers["x-api-key"] = s["api_key"]
        payload = {"model": s["model"], "max_tokens": mt, "messages": messages}
        if system:
            payload["system"] = system
    else:
        url = s["base_url"] + "/chat/completions"
        headers = {"content-type": "application/json"}
        if s["api_key"]:
            headers["authorization"] = "Bearer " + s["api_key"]
        payload = {"model": s["model"], "max_tokens": mt,
                   "messages": ([{"role": "system", "content": system}] if system else []) + messages}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers["user-agent"] = web.USER_AGENT
    headers["accept-encoding"] = "identity"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=s["timeout"]) as resp:
            raw = resp.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        detail = _clean_error(exc.read(65536), s["api_key"])
        hint = {401: "the API key was rejected", 403: "access denied for this key or model",
                404: "unknown model or endpoint", 429: "rate limited or out of credit — try again shortly",
                529: "the provider is overloaded"}.get(exc.code, "request failed")
        raise AIError(f"{s['provider']}: HTTP {exc.code} — {hint}" + (f"\n{detail}" if detail else "")) from None
    except urllib.error.URLError as exc:
        raise AIError(f"Could not reach {urlparse(url).netloc}: {exc.reason}") from None
    except (OSError, ValueError) as exc:
        raise AIError(f"AI request failed: {exc}") from None
    try:
        data = json.loads(raw.decode("utf-8"))
        if s["provider"] == "anthropic":
            text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        else:
            text = data["choices"][0]["message"]["content"] or ""
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise AIError("The AI service answered in an unexpected format.") from None
    web.STATS.add(wire=len(body) + len(raw))
    return text.strip(), len(body), len(raw)



def ask_stream(cfg: dict, messages: list, system: str = "", max_tokens: Optional[int] = None,
               on_delta=None) -> tuple:
    """Stream an Anthropic or OpenAI-compatible answer over Server-Sent Events.

    Returns (complete_text, request_body_bytes, response_payload_bytes). A failed
    stream is not retried automatically: repeating an AI request can duplicate cost.
    """
    s = settings(cfg)
    mt = max_tokens or s["max_tokens"]
    if s["provider"] == "anthropic":
        url = s["base_url"] + "/v1/messages"
        headers = {"content-type": "application/json", "anthropic-version": ANTHROPIC_VERSION}
        if s["api_key"]:
            headers["x-api-key"] = s["api_key"]
        payload = {"model": s["model"], "max_tokens": mt, "messages": messages, "stream": True}
        if system:
            payload["system"] = system
    else:
        url = s["base_url"] + "/chat/completions"
        headers = {"content-type": "application/json"}
        if s["api_key"]:
            headers["authorization"] = "Bearer " + s["api_key"]
        payload = {"model": s["model"], "max_tokens": mt, "stream": True,
                   "messages": ([{"role": "system", "content": system}] if system else []) + messages}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers.update({"user-agent": web.USER_AGENT, "accept": "text/event-stream", "accept-encoding": "identity"})
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    chunks, received = [], 0
    max_response = 4 * 1024 * 1024
    try:
        with urllib.request.urlopen(req, timeout=s["timeout"]) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/event-stream" in ctype:
                while True:
                    line = resp.readline(65536)
                    if not line:
                        break
                    received += len(line)
                    if received > max_response:
                        raise AIError("AI response exceeded the 4 MiB safety limit.")
                    line = line.strip()
                    if not line or line.startswith(b":") or not line.startswith(b"data:"):
                        continue
                    raw = line[5:].strip()
                    if raw == b"[DONE]":
                        break
                    try:
                        event = json.loads(raw.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    delta = ""
                    if s["provider"] == "anthropic":
                        event_type = event.get("type")
                        if event_type == "error":
                            err = event.get("error", {})
                            message = str(err.get("message") or "stream error") if isinstance(err, dict) else "stream error"
                            raise AIError("AI stream error: " + message[:240])
                        if event_type == "content_block_delta":
                            detail = event.get("delta") or {}
                            if detail.get("type") == "text_delta":
                                delta = str(detail.get("text") or "")
                        elif event_type == "message_stop":
                            break
                    else:
                        choices = event.get("choices") or []
                        if choices:
                            detail = (choices[0].get("delta") or {})
                            content = detail.get("content")
                            if isinstance(content, str):
                                delta = content
                            elif isinstance(content, list):
                                delta = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
                        if event.get("error"):
                            err = event.get("error")
                            message = err.get("message", "stream error") if isinstance(err, dict) else str(err)
                            raise AIError("AI stream error: " + str(message)[:240])
                    if delta:
                        chunks.append(delta)
                        if on_delta:
                            on_delta(delta)
            elif "application/json" in ctype or "text/json" in ctype:
                # Some compatible local gateways ignore stream=true. Accept their
                # one-shot JSON response and reveal it as a single delta rather than
                # failing a request that the endpoint has already completed.
                raw = resp.read(max_response + 1)
                received = len(raw)
                if received > max_response:
                    raise AIError("AI response exceeded the 4 MiB safety limit.")
                try:
                    data = json.loads(raw.decode("utf-8", "replace"))
                    if s["provider"] == "anthropic":
                        delta = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
                    else:
                        delta = data["choices"][0].get("message", {}).get("content") or ""
                        if not isinstance(delta, str):
                            delta = "".join(str(part.get("text") or "") for part in delta if isinstance(part, dict))
                except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                    raise AIError("The AI service answered in an unexpected format.") from None
                if delta:
                    chunks.append(delta)
                    if on_delta:
                        on_delta(delta)
            else:
                raise AIError("The AI service did not return a streaming or compatible JSON response.")
    except AIError:
        raise
    except urllib.error.HTTPError as exc:
        detail = _clean_error(exc.read(65536), s["api_key"])
        hint = {401: "the API key was rejected", 403: "access denied for this key or model",
                404: "unknown model or endpoint", 429: "rate limited or out of credit", 529: "the provider is overloaded"}.get(exc.code, "request failed")
        raise AIError(f"{s['provider']}: HTTP {exc.code} — {hint}" + (f"\n{detail}" if detail else "")) from None
    except urllib.error.URLError as exc:
        raise AIError(f"Could not reach {urlparse(url).netloc}: {exc.reason}") from None
    except (OSError, ValueError) as exc:
        raise AIError(f"AI streaming request failed: {exc}") from None
    text = "".join(chunks).strip()
    if not text:
        raise AIError("The AI stream ended without any text. Check the provider's streaming compatibility.")
    web.STATS.add(wire=len(body) + received)
    return text, len(body), received
