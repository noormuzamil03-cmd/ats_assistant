"""AI provider layer (free APIs). Settings come from site_config.json, never from the database.

Main provider:
    ats_ai_provider : "gemini" (default) | "groq" | "openai"
    ats_ai_api_key  : API key
    ats_ai_model    : optional, a sensible default is used per provider
Backup provider (used automatically when the main one is busy / over its free limit):
    ats_ai_fallback_provider, ats_ai_fallback_api_key, ats_ai_fallback_model
Other:
    ats_ai_base_url : only for "openai" (any OpenAI-compatible API)
    ats_ai_timeout  : seconds per AI call (default 30)
    ats_ai_fast_model : quick model for small jobs like re-writing text for the voice
                        (default for Groq: "llama-3.3-70b-versatile", no thinking time, own free limit)
    ats_ai_auto_models : 0 = do not add other free Groq models automatically (default 1)
    ats_ai_max_wait   : seconds the chat may wait for a free limit to open again (default 25)

Free limits (Groq: tokens per minute / per day for EACH model): the assistant
  - reads the limit left after every answer (x-ratelimit headers) and skips a model whose minute limit
    would be crossed by the next question, instead of waiting for a 429 error,
  - rests a model for exactly as long as the provider says (minute limit: seconds, day limit: minutes),
  - uses every free Groq model that this key can use (checked once a day, so a removed model never gives 404),
  - when ALL models are busy for a few seconds, waits for the first one to open (shows "AI busy, 12s") and asks
    again, instead of showing an error.
"""

import re

import json
import time

import frappe
import requests
from frappe.utils import cint, cstr

PRESETS = {
    "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "model": "gemini-3.5-flash-lite"},
    "groq": {"base_url": "https://api.groq.com/openai/v1",
             "model": "openai/gpt-oss-120b"},
    "openai": {"base_url": "https://api.openai.com/v1", "model": ""},
}


class LLMError(Exception):
    pass


class RetryableError(LLMError):
    """Rate limit / server busy: try the backup provider."""


def _profile(prefix):
    conf = frappe.conf
    provider = (conf.get(prefix + "provider") or ("gemini" if prefix == "ats_ai_" else "")).strip().lower()
    key = (conf.get(prefix + "api_key") or "").strip()
    if not provider or not key:
        return None
    preset = PRESETS.get(provider, PRESETS["openai"])
    model = (conf.get(prefix + "model") or preset["model"]).strip()
    base = (conf.get(prefix + "base_url") or conf.get("ats_ai_base_url") or preset["base_url"]).rstrip("/")
    if not model:
        raise LLMError(f"Set the model: bench --site SITE set-config {prefix}model \"...\"")
    return frappe._dict(provider=provider, key=key, model=model, base_url=base,
                        timeout=int(conf.get("ats_ai_timeout") or 30))


def _model_list(value):
    if not value:
        return []
    if isinstance(value, str):
        value = value.split(",")
    return [cstr(m).strip() for m in value if cstr(m).strip()]


# Free Groq models that can call tools, best first. Only those this key really has are used.
GROQ_POOL = ["openai/gpt-oss-120b", "moonshotai/kimi-k2-instruct-0905", "moonshotai/kimi-k2-instruct",
             "llama-3.3-70b-versatile", "openai/gpt-oss-20b", "qwen/qwen3-32b",
             "meta-llama/llama-4-maverick-17b-128e-instruct", "meta-llama/llama-4-scout-17b-16e-instruct",
             "llama-3.1-8b-instant"]


def _available_models(p):
    """Model ids this key can use (cached 12 h). None = unknown (then nothing is filtered)."""
    key = f"ats_ai_models:{p.provider}:{p.key[-6:]}"
    ids = _cache_get(key)
    if ids is not None:
        return set(ids) if ids else None
    try:
        r = requests.get(f"{p.base_url}/models", headers={"Authorization": f"Bearer {p.key}"}, timeout=8)
        ids = [m.get("id") for m in (r.json().get("data") or []) if m.get("id")] if r.status_code == 200 else []
    except Exception:
        ids = []
    try:
        frappe.cache().set_value(key, ids, expires_in_sec=12 * 3600 if ids else 600)
    except Exception:
        pass
    return set(ids) if ids else None


def profiles():
    """Main model, then extra models on the same key (each model has its own free limit), then the backup."""
    main = _profile("ats_ai_")
    if not main:
        raise LLMError('AI API key is not set. Run: bench --site SITE set-config ats_ai_api_key "YOUR-KEY"')
    out = [main]
    wanted = _model_list(frappe.conf.get("ats_ai_extra_models"))
    have = None
    if main.provider == "groq":
        have = _available_models(main)
        if str(frappe.conf.get("ats_ai_auto_models", 1)) != "0":
            wanted += GROQ_POOL
    for model in wanted:
        if model in [x.model for x in out]:
            continue
        if have is not None and model not in have:
            continue  # this key does not have the model (would only give a 404)
        out.append(frappe._dict(main, model=model))
    backup = _profile("ats_ai_fallback_")
    if backup:
        out.append(backup)
    return out


def _down_key(p):
    return f"ats_ai_down:{p.provider}:{p.model}"


def _budget_key(p):
    return f"ats_ai_budget:{p.provider}:{p.model}"


def _estimate_tokens(system, messages, tools):
    size = len(system or "") + sum(len(cstr(m.get("content"))) + 40 for m in messages)
    size += len(json.dumps(tools or []))
    return int(size / 3.3) + 600   # + room for the answer


def _rest_until(p, need):
    """0 = this model can be used now; otherwise the time when it can."""
    now = time.time()
    until = _cache_get(_down_key(p))
    if until:
        until = float(until) if float(until) > 1e9 else now + 30
        if until > now:
            return until
    b = _cache_get(_budget_key(p))
    if b and b.get("until", 0) > now and b.get("left") is not None and b["left"] < need:
        return b["until"]
    return 0


def _notify(text):
    try:
        rid = getattr(frappe.local, "ats_ai_rid", None)
        if rid:
            from ats_assistant.assistant import api
            api._progress(rid, text)
    except Exception:
        pass


def chat(system, messages, tools, fast=False):
    """messages (neutral format):
        {"role": "user", "content": str}
        {"role": "assistant", "content": str, "tool_calls": [{"id", "name", "args"}]}
        {"role": "tool", "tool_call_id": str, "name": str, "content": str}
    Returns {"text": str, "tool_calls": [...], "provider": str}.
    """
    errors = []
    plist = profiles()
    if fast:  # small job: a quick model first, the normal models stay as backup
        fm = cstr(frappe.conf.get("ats_ai_fast_model") or
                  ("llama-3.3-70b-versatile" if plist[0].provider == "groq" else "")).strip()
        have = _available_models(plist[0]) if plist[0].provider == "groq" else None
        if fm and fm != plist[0].model and (have is None or fm in have):  # never a model this key lacks
            plist = [frappe._dict(plist[0], model=fm)] + [x for x in plist if x.model != fm or x.provider != plist[0].provider]
    need = _estimate_tokens(system, messages, tools)
    max_wait = float(frappe.conf.get("ats_ai_max_wait") or 25)
    for attempt in range(2):
        # skip models that are resting or whose minute limit is too small for this question
        times = {id(p): _rest_until(p, need) for p in plist}
        ready = [p for p in plist if not times[id(p)]]
        if not ready:
            soonest = min(times.values())
            wait = soonest - time.time()
            if attempt == 0 and wait <= max_wait:
                _notify(f"AI busy (free limit) - {int(wait) + 1}s")
                time.sleep(max(0.5, wait + 0.5))
                continue
            ready = sorted(plist, key=lambda p: times[id(p)])[:2]   # try the two that open first anyway
        for idx, p in enumerate(ready):
            last = idx == len(ready) - 1
            try:
                result = _openai_compatible(p, system, messages, tools, patient=last)
                result["provider"] = p.provider
                result["model"] = p.model
                return result
            except RetryableError as e:  # busy / free limit: rest this model and move to the next one now
                errors.append(str(e))
                _cache_set(_down_key(p), getattr(e, "wait", None) or 30)
            except LLMError as e:  # wrong key / model not found: rest it longer
                errors.append(str(e))
                _cache_set(_down_key(p), cint(frappe.conf.get("ats_ai_error_rest") or 60))
        # every model said "busy": if one opens within a few seconds, wait once and ask again
        if attempt == 0:
            times = [_rest_until(p, need) for p in plist]
            soonest = min([t for t in times if t] or [time.time() + 999])
            wait = soonest - time.time()
            if wait <= max_wait:
                _notify(f"AI busy (free limit) - {int(max(wait, 0)) + 1}s")
                time.sleep(max(0.5, wait + 0.5))
                continue
        break
    raise LLMError(" | ".join(errors[-4:]) or "No AI provider available.")


def _cache_get(key):
    try:
        return frappe.cache().get_value(key)
    except Exception:
        return None


def _cache_set(key, seconds=60):
    """Rest a model until now + seconds (the value is that time)."""
    try:
        seconds = max(2, min(float(seconds), 6 * 3600))
        frappe.cache().set_value(key, time.time() + seconds, expires_in_sec=int(seconds) + 2)
    except Exception:
        pass


def _seconds(text):
    """'7.66s' / '2m59.5s' / '1h2m3s' / '200ms' -> seconds."""
    text = cstr(text).strip()
    if not text:
        return 0.0
    total = 0.0
    for num, unit in re.findall(r"([0-9.]+)\s*(ms|h|m|s)", text):
        n = float(num)
        total += n / 1000 if unit == "ms" else n * 3600 if unit == "h" else n * 60 if unit == "m" else n
    if not total:
        try:
            total = float(text)
        except ValueError:
            total = 0.0
    return total


def _remember_budget(p, r):
    """Groq sends the minute limit left with every answer: remember it to skip a model BEFORE a 429."""
    try:
        left = r.headers.get("x-ratelimit-remaining-tokens")
        reset = r.headers.get("x-ratelimit-reset-tokens")
        if left is None:
            return
        secs = _seconds(reset) or 60
        frappe.cache().set_value(_budget_key(p), {"left": int(float(left)), "until": time.time() + secs},
                                 expires_in_sec=int(secs) + 2)
    except Exception:
        pass


def _post(p, payload, patient=True):
    """patient=False: if the model is busy for more than a few seconds, give up at once so the
    next model can answer (much faster than waiting). The last model in the list is patient."""
    headers = {"Authorization": f"Bearer {p.key}", "Content-Type": "application/json"}
    attempts = 2
    for attempt in range(attempts):
        r = _send(p, headers, payload)
        _remember_budget(p, r)
        if r.status_code == 429 and "per day" in (r.text or ""):
            break  # day limit: no use waiting, the next model answers
        if r.status_code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
            wait = _wait_seconds(r, attempt)
            if wait > 3:
                break  # long wait: give up here; chat() rests this model and uses / waits for another
            time.sleep(wait)
            continue
        break
    return _parse(p, r)


def _wait_seconds(r, attempt):
    """Seconds to wait before retrying: Retry-After header or 'try again in 1.5s / 210ms'."""
    import re
    wait = 0.0
    try:
        wait = float(r.headers.get("retry-after") or 0)
    except Exception:
        wait = 0.0
    m = re.search(r"try again in ((?:[0-9.]+\s*(?:ms|h|m|s))+)", r.text or "")
    if m:
        wait = max(wait, _seconds(m.group(1)))
    return min(max(wait + 0.5, 2.0 * (attempt + 1)), 6 * 3600)


def _send(p, headers, payload):
    try:
        return requests.post(f"{p.base_url}/chat/completions", headers=headers, json=payload, timeout=p.timeout)
    except requests.Timeout:
        raise RetryableError(f"{p.provider} took too long to answer.")
    except requests.RequestException as e:
        raise RetryableError(f"Could not reach {p.provider}: {e}")


def _parse(p, r):
    if r.status_code >= 400:
        try:
            detail = r.json()
            if isinstance(detail, list):
                detail = detail[0] if detail else {}
            detail = detail.get("error", detail)
            if isinstance(detail, dict):
                detail = detail.get("message") or json.dumps(detail)
        except Exception:
            detail = r.text[:300]
        msg = f"{p.provider} ({p.model}) error {r.status_code}: {str(detail)[:300]}"
        if r.status_code in (408, 429, 500, 502, 503, 504):
            err = RetryableError(msg)
            err.wait = _wait_seconds(r, 0) if r.status_code == 429 else 20
            if r.status_code == 429 and "per day" in (r.text or "") and err.wait < 600:
                err.wait = 600   # day limit: rest at least 10 minutes
            raise err
        raise LLMError(msg)
    return r.json()


def _openai_compatible(p, system, messages, tools, patient=True):
    out = [{"role": "system", "content": system}]
    # Older tool results are shortened (saves tokens = fewer free-limit waits); the latest stay complete
    last_assistant = max([i for i, m in enumerate(messages) if m["role"] == "assistant"] or [-1])
    for i, m in enumerate(messages):
        if m["role"] == "user":
            out.append({"role": "user", "content": m["content"]})
        elif m["role"] == "assistant":
            item = {"role": "assistant", "content": m.get("content") or ""}
            if m.get("tool_calls"):
                item["tool_calls"] = []
                for tc in m["tool_calls"]:
                    call = {"id": tc["id"], "type": "function",
                            "function": {"name": tc["name"], "arguments": json.dumps(tc["args"] or {})}}
                    if tc.get("extra"):  # Gemini "thought_signature" must be sent back
                        call["extra_content"] = tc["extra"]
                    elif p.provider == "gemini":  # call made by the other provider
                        call["extra_content"] = {"google": {"thought_signature": "skip_thought_signature_validator"}}
                    item["tool_calls"].append(call)
            out.append(item)
        elif m["role"] == "tool":
            content = m["content"]
            if i < last_assistant and len(content) > 1500:
                content = content[:1500] + " ...[shortened]"
            out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "name": m.get("name"),
                        "content": content})

    payload = {
        "model": p.model,
        "temperature": 0,
        "messages": out,
    }
    if tools:
        payload["tools"] = [{"type": "function", "function": t} for t in tools]
    effort = (frappe.conf.get("ats_ai_reasoning_effort") or "").strip()
    if effort:  # e.g. "low" / "none": faster answers on thinking models
        payload["reasoning_effort"] = effort
    data = _post(p, payload, patient)

    msg = ((data.get("choices") or [{}])[0]).get("message") or {}
    calls = []
    for i, tc in enumerate(msg.get("tool_calls") or []):
        fn = tc.get("function") or {}
        args = fn.get("arguments") or "{}"
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {}
        if not isinstance(args, dict):
            args = {}
        name = cstr(fn.get("name")).strip()   # some models put a space before the tool name
        calls.append({"id": tc.get("id") or f"call_{i}_{name}", "name": name, "args": args,
                      "extra": tc.get("extra_content")})
    return {"text": (msg.get("content") or "").strip(), "tool_calls": calls}
