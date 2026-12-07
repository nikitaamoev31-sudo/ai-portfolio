"""Shared Gemini API client used by all LLM agents.

Free-tier aware:
- every agent has its own chain of models (settings.MODELS)
- 429 per-MINUTE limit  -> wait the time Google asks for, then retry the same model
- 429 per-DAY limit     -> that model is skipped until Google's reset, the next model in the chain is used
- 503 overload -> one retry of the same model, then the next model; the busy one rests 5 minutes
- 404 -> model skipped for 30 minutes
- extra free models (newer Flash/Flash-Lite, Gemma) are discovered at start and added to the end of every chain
- if every model is resting, wait for the first one to come back (up to 3 min) instead of failing
- QuotaExhausted only when every model in the chain is used up for the day
- strict JSON via responseSchema, short "thinking" so answers take seconds
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time

import requests

import settings

log = logging.getLogger("llm")
BASE = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT = 30
BAD_PAUSE = 1800
BUSY_PAUSE = 120
EXTRA_PREFS = ("gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-flash-latest", "gemini-2.0-flash",
               "gemma-3-27b-it", "gemma-3-12b-it")
_extra: list = []               # discovered at start by discover()
_day_until: dict = {}           # model -> time when its DAILY quota resets (busy/404 models are not here)
_skip_until: dict = {}          # model -> unix time until which it is skipped
_no_thinking_cfg: set = set()   # models that rejected thinkingConfig
_last_used: dict = {}           # role -> model that answered last (for /health)


class QuotaExhausted(Exception):
    pass


class LLMError(Exception):
    pass


def _key() -> str:
    return os.environ.get("GEMINI_API_KEY", "").strip()


def discover() -> list[str]:
    """Adds other free text models this key can use, so an overload on 3 models doesn't stop the agent."""
    global _extra
    try:
        r = requests.get(f"{BASE}/models?pageSize=200", headers={"x-goog-api-key": _key()}, timeout=20)
        names = {m["name"].split("/")[-1] for m in r.json().get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])}
    except (requests.RequestException, ValueError, KeyError):
        return _extra
    _extra = [m for m in EXTRA_PREFS if m in names]
    groq_models()
    log.info("extra fallback models: %s", ", ".join(_extra) or "none")
    return _extra


def chain(role: str) -> list[str]:
    models = list(settings.MODELS.get(role) or settings.MODELS["screen"])
    models += [m for m in _extra if m not in models]
    forced = os.environ.get("GEMINI_MODEL", "").strip()
    if forced:                                    # manual override from .env goes first
        models = [forced] + [m for m in models if m != forced]
    return models


def model(role: str = "screen") -> str:
    """The model that would be used now for this role."""
    now = time.time()
    for m in chain(role):
        if _skip_until.get(m, 0) <= now:
            return m
    return chain(role)[0]


def last_used() -> dict:
    return dict(_last_used)


_call_lock = threading.Lock()
_last_call = [0.0]


def _space_calls(gap: float = 4.0):
    """All threads (scan, mail, responder) share one free-tier quota: keep >= gap seconds between requests."""
    with _call_lock:
        wait = _last_call[0] + gap - time.time()
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.time()


def _quota_info(r) -> tuple[str, float]:
    """('day'|'minute'|'', retry seconds) from a 429 response."""
    kind, delay = "", 0.0
    try:
        for d in r.json().get("error", {}).get("details", []):
            t = d.get("@type", "")
            if "QuotaFailure" in t:
                ids = " ".join(v.get("quotaId", "") for v in d.get("violations", []))
                kind = "day" if "PerDay" in ids else "minute" if "PerMinute" in ids else kind
            if "RetryInfo" in t:
                m = re.match(r"([\d.]+)s", d.get("retryDelay", ""))
                delay = float(m.group(1)) if m else 0.0
    except (ValueError, AttributeError):
        pass
    if not kind:
        kind = "minute" if 0 < delay <= 120 else "day" if delay > 120 else "minute"
    return kind, delay


def _thinking(name: str, level: str) -> dict | None:
    if name in _no_thinking_cfg:
        return None
    if "gemini-3" in name and "lite" not in name:
        return {"thinkingLevel": level}
    return None


def _body(name, system, user, schema, temperature, thinking):
    if name.startswith("gemma"):
        text = system + "\n\n" + user
        if schema:
            text += ("\n\nReturn ONLY one JSON object (no markdown) with exactly these fields: "
                     + json.dumps(schema.get("properties", {}), ensure_ascii=False))
        return {"contents": [{"role": "user", "parts": [{"text": text}]}],
                "generationConfig": {"temperature": temperature}}, False
    cfg: dict = {"temperature": temperature}
    if schema:
        cfg.update({"responseMimeType": "application/json", "responseSchema": schema})
    tc = _thinking(name, thinking)
    if tc:
        cfg["thinkingConfig"] = tc
    return {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": cfg}, bool(tc)


GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_PREFS = ("gpt-oss-120b", "llama-4-maverick", "llama-3.3-70b", "kimi-k2", "qwen3-32b", "qwen",
              "llama-4-scout", "gpt-oss-20b", "llama-3.1-8b", "llama")
_groq_skip: dict = {}
_groq_models: list = []


def groq_models() -> list[str]:
    """Asks Groq which chat models this key can use (names change often), best first."""
    global _groq_models
    if _groq_models:
        return _groq_models
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if not key:
        return []
    try:
        r = requests.get("https://api.groq.com/openai/v1/models", timeout=20,
                         headers={"Authorization": f"Bearer {key}"})
        ids = [m["id"] for m in r.json().get("data", []) if m.get("active", True)]
    except (requests.RequestException, ValueError, KeyError):
        return []
    ids = [i for i in ids if not re.search(r"whisper|guard|tts|playai|distil|embed|vision|orpheus|prompt-guard", i, re.I)]
    ranked = []
    for pref in GROQ_PREFS:
        ranked += [i for i in ids if pref in i.lower() and i not in ranked]
    _groq_models = ranked[:4] or ids[:3]
    log.info("groq models: %s", ", ".join(_groq_models) or "none")
    return _groq_models


def _groq(system: str, user: str, schema: dict | None, temperature: float, timeout: int) -> str | None:
    """Backup brain: Groq free API (OpenAI-compatible). Used only when every Gemini model failed."""
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if not key:
        return None
    sys_text = system
    if schema:
        sys_text += ("\n\nReturn ONLY one JSON object (no markdown) matching this JSON schema: "
                     + json.dumps(schema, ensure_ascii=False))
    for name in groq_models():
        if _groq_skip.get(name, 0) > time.time():
            continue
        body = {"model": name, "temperature": temperature,
                "messages": [{"role": "system", "content": sys_text}, {"role": "user", "content": user[:14000]}]}
        if schema:
            body["response_format"] = {"type": "json_object"}
        r = None
        for attempt in range(3):
            try:
                r = requests.post(GROQ_URL, json=body, timeout=timeout, headers={"Authorization": f"Bearer {key}"})
            except requests.RequestException as e:
                log.warning("groq %s network error: %s", name, e)
                r = None
                break
            if r.status_code == 429:                 # free tier: tokens-per-minute limit -> wait as Groq asks
                try:
                    wait = float(r.headers.get("retry-after", "0"))
                except ValueError:
                    wait = 0
                if 0 < wait <= 40 and attempt < 2:
                    time.sleep(wait + 1)
                    continue
            if r.status_code == 400 and "json" in r.text.lower() and "response_format" in body:
                body.pop("response_format")          # model failed strict JSON mode: ask again, parse ourselves
                continue
            break
        if r is None:
            continue
        if r.status_code == 200:
            try:
                _last_used["groq"] = name
                text = r.json()["choices"][0]["message"]["content"] or ""
                return re.sub(r"(?s)<think>.*?</think>", "", text).strip() or None   # reasoning models
            except (KeyError, IndexError, ValueError):
                continue
        if r.status_code == 404:
            _groq_models.clear()                   # model list changed: ask Groq again next time
        _groq_skip[name] = time.time() + (180 if r.status_code == 429 else 120)
        log.warning("groq %s HTTP %s: %s", name, r.status_code, r.text[:300])
    return None


_gemini_down = [0.0]            # until this time Gemini is considered overloaded -> Groq goes first
GEMINI_DOWN_PAUSE = 900


def generate(system: str, user: str, schema: dict | None = None, temperature: float = 0.2,
             thinking: str = "low", role: str = "screen", timeout: int = TIMEOUT) -> str | None:
    if _gemini_down[0] > time.time() and os.environ.get("GROQ_API_KEY"):
        fast = _groq(system, user, schema, temperature, timeout)
        if fast:
            return fast
    for attempt in range(2):
        res, day_limited = _generate_once(system, user, schema, temperature, thinking, role, timeout)
        if res is not None:
            return res
        _gemini_down[0] = time.time() + GEMINI_DOWN_PAUSE              # don't wait for Gemini for the next 15 min
        backup = _groq(system, user, schema, temperature, timeout)     # Gemini busy/limited -> Groq
        if backup:
            return backup
        if day_limited and all(_day_until.get(m, 0) > time.time() or _skip_until.get(m, 0) - time.time() > 6 * 3600
                               for m in chain(role)):
            raise QuotaExhausted(f"все модели исчерпали дневной лимит: {', '.join(chain(role))}")
        soonest = min(_skip_until.get(m, 0) for m in chain(role)) - time.time()
        if attempt == 0 and 0 < soonest <= 180:     # everything is resting after overload: wait, don't give up
            log.info("all Gemini models busy, waiting %.0fs", soonest)
            time.sleep(soonest + 1)
            continue
        break
    return None


def _generate_once(system, user, schema, temperature, thinking, role, timeout=TIMEOUT):
    day_limited = []
    for name in chain(role):
        if _skip_until.get(name, 0) > time.time():
            continue
        minute_waits, net_errors, busy = 0, 0, 0
        while True:
            _space_calls()
            body, had_tc = _body(name, system, user, schema, temperature, thinking)
            try:
                r = requests.post(f"{BASE}/models/{name}:generateContent", json=body, timeout=timeout,
                                  headers={"x-goog-api-key": _key()})
            except requests.RequestException as e:
                net_errors += 1
                log.warning("gemini %s network error/timeout: %s", name, e)
                if net_errors >= 2:
                    _skip_until[name] = time.time() + BUSY_PAUSE
                    break
                time.sleep(5)
                continue
            if r.status_code == 200:
                _last_used[role] = name
                try:
                    parts = r.json()["candidates"][0]["content"]["parts"]
                    return ("".join(p.get("text", "") for p in parts if not p.get("thought")).strip() or None), []
                except (KeyError, IndexError, ValueError):
                    log.warning("empty/blocked answer from %s: %s", name, r.text[:200])
                    break                                  # try the next model
            if r.status_code == 400 and had_tc and "thinking" in r.text.lower():
                _no_thinking_cfg.add(name)
                continue
            if r.status_code == 429:
                kind, delay = _quota_info(r)
                if kind == "minute" and minute_waits < 3:
                    minute_waits += 1
                    wait = min(max(delay, 5) + 1, 65)
                    log.info("gemini %s: per-minute limit, waiting %.0fs", name, wait)
                    time.sleep(wait)
                    continue
                _skip_until[name] = time.time() + (delay if delay > 120 else 3600)
                _day_until[name] = _skip_until[name]
                day_limited.append(name)
                log.warning("gemini %s: daily limit reached, switching model", name)
                break
            if r.status_code in (500, 502, 503, 504):
                busy += 1
                if busy < 3:
                    time.sleep(3 * busy)          # backoff 3s, 6s, then next model
                    continue
                _skip_until[name] = time.time() + BUSY_PAUSE
                log.warning("gemini %s HTTP %s (busy), switching model", name, r.status_code)
                break
            if r.status_code == 404:
                _skip_until[name] = time.time() + 24 * 3600     # model not available for this key: skip for a day
                log.warning("gemini %s HTTP 404, switching model", name)
                break
            if r.status_code in (400, 401, 403):
                raise LLMError(f"Gemini HTTP {r.status_code}: {r.text[:300]}")
            log.warning("gemini %s HTTP %s: %s", name, r.status_code, r.text[:200])
            break
    return None, day_limited


def check() -> str:
    """Health check: returns the working model or raises LLMError with a human message."""
    if not _key():
        raise LLMError("GEMINI_API_KEY пустой")
    out = generate("Reply with the single word: ok", "ping", temperature=0, thinking="minimal", role="screen")
    if not out:
        raise LLMError("Gemini не ответил ни одной моделью")
    return _last_used.get("screen", model("screen"))


def generate_json(system: str, user: str, schema: dict, temperature: float = 0.2,
                  thinking: str = "low", role: str = "screen", timeout: int = TIMEOUT) -> dict | None:
    raw = generate(system, user, schema=schema, temperature=temperature, thinking=thinking, role=role, timeout=timeout)
    if not raw:
        return None
    raw = raw.strip()
    start = raw.find("{")
    try:
        out, _ = json.JSONDecoder().raw_decode(raw[start:] if start != -1 else raw)   # ignores text after the JSON
        if isinstance(out, list):
            out = {"results": out}
        return out if isinstance(out, dict) else None
    except json.JSONDecodeError:
        log.warning("bad json: %s", raw[:200])
        return None
