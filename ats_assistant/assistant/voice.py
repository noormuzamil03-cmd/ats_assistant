"""Voice for the ATS Assistant.

Speech to text : Groq Whisper (free tier) - uses the Groq key already set for the chat.
Text to speech : the SAME words as the written answer are spoken (tables are read row by row).
                 Roman Urdu is only re-written in Urdu script (word for word) so the Urdu voice reads it
                 correctly, then Microsoft Edge's free neural voice reads it (python package edge-tts).
                 If that is not available, the browser's own voice is used.

Optional site_config settings:
    ats_ai_stt_api_key   : Groq key only for voice (default: the chat Groq key)
    ats_ai_stt_model     : default "whisper-large-v3" (most accurate for Urdu)
    ats_ai_stt_language  : default "auto" (English stays English, Urdu is written as Urdu - never Hindi);
                           "ur" or "en" to force one language
    ats_ai_stt_roman     : 0 to keep the Urdu script text (default: converted to Roman Urdu)
    ats_ai_tts_engine    : "edge" (default) or "browser"
    ats_ai_tts_voice     : Urdu voice, default "ur-PK-UzmaNeural" (male: "ur-PK-AsadNeural")
    ats_ai_tts_voice_en  : English voice, default "en-US-AriaNeural"
    ats_ai_tts_rate      : e.g. "+10%" (default "+0%")
    ats_ai_tts_proxy     : http proxy for edge-tts if the server needs one
"""

import base64
import hashlib
import json
import re

import frappe
import requests
from frappe.utils import cstr

from ats_assistant.assistant import llm
from ats_assistant.assistant.api import _allowed, _rate_limit

STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MAX_AUDIO_BYTES = 15 * 1024 * 1024
STT_PROMPT = ("آج کتنے لوگ حاضر ہیں؟ آئی ٹی ڈیپارٹمنٹ میں کتنے ایمپلائز ہیں؟ ورک آرڈر، اٹینڈنس، اوور ٹائم، "
              "سیلری سلپ، چھٹی، چیک ان، اسٹاک، پرچیز آرڈر، اے ٹی ایس سنتھیٹک۔")

STT_PROMPT_EN = ("ATS Synthetic ERP question: how many employees are present today, IT department, "
                 "work order, attendance, overtime, salary slip, leave, check in, stock, purchase order.")

ROMAN_PROMPT = """Convert the user's text (Urdu or Hindi script, from speech recognition) into natural Roman Urdu,
the way Pakistanis type it on WhatsApp. Keep English words in English (present, work order, department,
employee, IT, HR, salary slip, overtime). Keep the meaning exactly; do not answer the question.
Return only the converted text."""

ROMAN_WORDS = {"hai", "hain", "ka", "ki", "ke", "mein", "main", "nahi", "nahin", "aap", "kya", "kitne", "kitna",
               "se", "ko", "ho", "tha", "thi", "aur", "bhi", "ye", "yeh", "wo", "woh", "raha", "rahi", "gaya",
               "karein", "kar", "hoon", "hun", "log", "sab", "abhi", "aaj", "kal", "shukriya", "theek", "kaise"}


SCRIPT_PROMPT = """Re-write the user's Roman Urdu text in {script}, WORD FOR WORD, for a text-to-speech voice.
Same words in the same order: do NOT summarise, translate, add or drop anything. English words (work order,
attendance, department, overtime, salary, IT, HR ...) are written as they are pronounced. Keep numbers as digits.
Return ONLY the re-written text."""
CHUNK_CHARS = 220  # the first piece is short so the voice starts quickly

VOICES = {  # what the chat window may ask for -> (Urdu / Hindi voice, English voice)
    "uzma": ("ur-PK-UzmaNeural", "en-US-AvaNeural"),
    "asad": ("ur-PK-AsadNeural", "en-US-AndrewNeural"),
    "gul": ("ur-IN-GulNeural", "en-US-EmmaNeural"),
    "salman": ("ur-IN-SalmanNeural", "en-US-BrianNeural"),
    "swara": ("hi-IN-SwaraNeural", "en-IN-NeerjaNeural"),
    "madhur": ("hi-IN-MadhurNeural", "en-IN-PrabhatNeural"),
}


def _speech_source(text):
    """The written answer as plain sentences with the SAME words (no AI): markdown removed,
    links -> their text, tables read row by row ("IT: Absent 3, Present 28.")."""
    english = _is_english(text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", cstr(text))
    out, table = [], []

    def flush():
        if not table:
            return
        rows = [[c.strip() for c in r.strip().strip("|").split("|")] for r in table]
        rows = [r for r in rows if not all(re.fullmatch(r":?-{2,}:?", c or "-") for c in r)]
        head, body = (rows[0], rows[1:]) if len(rows) > 1 else ([], rows)
        for r in body[:8]:
            parts = [re.sub(r"\s+-\s+[A-Z]{2,6}$", "", r[0])] if r else []  # "IT - ATS" -> "IT"
            for i, c in enumerate(r[1:], 1):
                if c:
                    parts.append((head[i] + " " if i < len(head) and head[i] else "") + c)
            out.append(", ".join(parts) + ".")
        if len(body) > 8:
            out.append(f"and {len(body) - 8} more." if english else f"aur {len(body) - 8} mazeed.")
        table.clear()

    for line in text.splitlines():
        if re.match(r"^\s*\|", line):
            table.append(line)
            continue
        flush()
        line = re.sub(r"[*_`#>]", "", line).strip(" -•\t")
        line = re.sub(r"^\d+\.\s+", "", line)
        if line and not re.fullmatch(r"-{3,}", line):
            out.append(line if re.search(r"[.!?۔:]$", line) else line + ".")
    flush()
    return " ".join(out)[:1800], english


def _to_script(text, devanagari=False):
    """Roman Urdu -> Urdu script (or Devanagari for the Hindustani voices), same words, using the quick model."""
    if not devanagari and re.search(r"[\u0600-\u06FF]", text) and not re.search(r"[a-zA-Z]{3,}", text):
        return text
    try:
        prompt = SCRIPT_PROMPT.format(script="Devanagari (Hindi letters)" if devanagari else "Urdu script")
        reply = llm.chat(prompt, [{"role": "user", "content": text}], [], fast=True)
        out = cstr(reply.get("text")).strip().strip('"')
        if out:
            return out[:2500]
    except Exception as e:
        frappe.log_error(title="ATS Assistant speech script", message=cstr(e))
    return text


def _chunks(text):
    """Split into sentence pieces: the first one short (voice starts fast), the rest up to ~600 characters."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?۔])\s+", text) if p.strip()]
    out, cur, limit = [], "", CHUNK_CHARS
    for p in parts:
        if cur and len(cur) + len(p) > limit:
            out.append(cur)
            cur, limit = "", 600
        cur = (cur + " " + p).strip()
    if cur:
        out.append(cur)
    return out or [text]


def _conf(key, default=None):
    value = frappe.conf.get(key)
    return value if value not in (None, "") else default


def _groq_key():
    key = _conf("ats_ai_stt_api_key")
    if key:
        return cstr(key).strip()
    for prefix in ("ats_ai_", "ats_ai_fallback_"):
        if cstr(_conf(prefix + "provider")).strip().lower() == "groq" and _conf(prefix + "api_key"):
            return cstr(_conf(prefix + "api_key")).strip()
    return None


@frappe.whitelist()
def transcribe():
    """Audio file (field 'audio') -> text."""
    _allowed()
    _rate_limit()
    files = getattr(frappe.request, "files", None) if frappe.request else None
    audio = files.get("audio") if files else None
    if not audio:
        frappe.throw("No audio received.")
    data = audio.stream.read(MAX_AUDIO_BYTES + 1)
    if len(data) > MAX_AUDIO_BYTES:
        frappe.throw("Recording is too long. Please speak a shorter question.")
    if len(data) < 800:
        return {"text": ""}

    key = _groq_key()
    if not key:
        frappe.throw("Voice is not set up: add a Groq key with "
                     "bench --site SITE set-config ats_ai_stt_api_key \"YOUR-GROQ-KEY\"")

    filename = audio.filename or "voice.webm"
    mimetype = audio.mimetype or "audio/webm"
    language = cstr(_conf("ats_ai_stt_language", "auto")).strip() or "auto"

    if language != "auto":
        result = _whisper(key, data, filename, mimetype, language=language,
                          prompt=STT_PROMPT if language == "ur" else STT_PROMPT_EN)
    else:
        # 1) detect the language; 2) Urdu / Hindi speech is done again as Urdu (more accurate, never Hindi script)
        result = _whisper(key, data, filename, mimetype, prompt=STT_PROMPT_EN, verbose=True)
        detected = cstr(result.get("language")).lower()
        if detected not in ("english", "en") and (
            detected in ("urdu", "ur", "hindi", "hi", "punjabi", "pa")
            or re.search(r"[\u0600-\u06FF\u0900-\u097F]", cstr(result.get("text")))
        ):
            result = _whisper(key, data, filename, mimetype, language="ur", prompt=STT_PROMPT)
    text = cstr(result.get("text")).strip()
    return {"text": _to_roman(text), "original": text}


def _whisper(key, data, filename, mimetype, language=None, prompt=None, verbose=False):
    form = {
        "model": _conf("ats_ai_stt_model", "whisper-large-v3"),
        "response_format": "verbose_json" if verbose else "json",
        "temperature": "0",
    }
    if prompt:
        form["prompt"] = prompt
    if language:
        form["language"] = language
    try:
        r = requests.post(_conf("ats_ai_stt_url", STT_URL), headers={"Authorization": f"Bearer {key}"},
                          data=form, files={"file": (filename, data, mimetype)}, timeout=60)
    except requests.RequestException as e:
        frappe.throw(f"Voice service could not be reached: {cstr(e)[:200]}")
    if r.status_code >= 400:
        frappe.log_error(title="ATS Assistant voice", message=r.text[:2000])
        frappe.throw(f"Voice to text failed ({r.status_code}). Please try again.")
    return r.json() or {}


def _to_roman(text):
    """Urdu / Hindi script -> Roman Urdu (what the users type)."""
    if not text or not re.search(r"[\u0600-\u06FF\u0900-\u097F]", text) or str(_conf("ats_ai_stt_roman", 1)) == "0":
        return text
    try:
        reply = llm.chat(ROMAN_PROMPT, [{"role": "user", "content": text}], [], fast=True)
        roman = cstr(reply.get("text")).strip().strip('"')
        return roman or text
    except Exception as e:
        frappe.log_error(title="ATS Assistant voice (roman)", message=cstr(e))
        return text



def _is_english(text):
    """English answer (not Roman Urdu / Urdu)?"""
    if re.search(r"[\u0600-\u06FF\u0900-\u097F]", text):
        return False
    words = re.findall(r"[a-z']+", text.lower())
    if not words:
        return False
    hits = sum(1 for w in words if w in ROMAN_WORDS)
    return hits < 2 and hits / len(words) < 0.08



def _edge_tts(text, voice=None):
    import edge_tts

    kwargs = {"rate": _conf("ats_ai_tts_rate", "+0%")}
    if _conf("ats_ai_tts_proxy"):
        kwargs["proxy"] = _conf("ats_ai_tts_proxy")
    communicate = edge_tts.Communicate(text, voice or _conf("ats_ai_tts_voice", "ur-PK-UzmaNeural"), **kwargs)
    audio = bytearray()
    for chunk in communicate.stream_sync():
        if chunk.get("type") == "audio":
            audio.extend(chunk["data"])
    return bytes(audio)


def _prepare(text, choice):
    """Text to speak (same words as the answer), split into pieces. Cached for an hour."""
    key = "ats_ai_tts_prep:" + hashlib.md5((text + "|" + choice + "|" + cstr(_conf("ats_ai_tts_voice"))).encode()).hexdigest()
    prep = frappe.cache().get_value(key)
    if prep:
        return prep
    source, english = _speech_source(text)
    if english:
        voice_name = VOICES[choice][1] if choice else _conf("ats_ai_tts_voice_en", "en-US-AvaNeural")
        spoken, lang = source, "en-US"
    else:
        voice_name = VOICES[choice][0] if choice else _conf("ats_ai_tts_voice", "ur-PK-UzmaNeural")
        hindi = voice_name.startswith("hi-")
        spoken, lang = _to_script(source, devanagari=hindi), ("hi-IN" if hindi else "ur-PK")
    prep = {"chunks": _chunks(spoken), "voice": voice_name, "lang": lang, "english": english}
    frappe.cache().set_value(key, prep, expires_in_sec=3600)
    return prep


@frappe.whitelist()
def speak(text: str, voice: str | None = None, part: str | int | None = 0):
    """Answer text -> speech of the SAME words, piece by piece (part 0, 1, 2 ...), so playback starts quickly.
    Returns {audio (mp3 data URL or None), spoken, part, parts, lang, engine}."""
    _allowed()
    text = cstr(text).strip()[:6000]
    if not text:
        return {}
    choice = cstr(voice).strip().lower()
    if choice not in VOICES:
        choice = ""
    part = max(0, int(part or 0))
    if part == 0:
        _rate_limit()
    prep = _prepare(text, choice)
    chunks = prep["chunks"]
    if part >= len(chunks):
        return {"part": part, "parts": len(chunks)}
    piece = chunks[part]
    akey = "ats_ai_tts_audio:" + hashlib.md5((piece + prep["voice"] + cstr(_conf("ats_ai_tts_rate"))).encode()).hexdigest()
    audio = frappe.cache().get_value(akey)
    engine = "edge" if audio else "browser"
    if not audio and _conf("ats_ai_tts_engine", "edge") == "edge":
        try:
            try:
                mp3 = _edge_tts(piece, prep["voice"])
            except Exception:
                if prep["voice"] in ("ur-PK-UzmaNeural", "en-US-AriaNeural"):
                    raise
                mp3 = _edge_tts(piece, "en-US-AriaNeural" if prep["english"] else "ur-PK-UzmaNeural")
            if mp3:
                audio = "data:audio/mpeg;base64," + base64.b64encode(mp3).decode()
                engine = "edge"
                frappe.cache().set_value(akey, audio, expires_in_sec=3600)
        except Exception as e:
            frappe.log_error(title="ATS Assistant voice (edge-tts)", message=cstr(e))
    return {"audio": audio, "spoken": piece, "spoken_all": " ".join(chunks), "part": part, "parts": len(chunks),
            "lang": prep["lang"], "engine": engine}
