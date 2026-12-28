"""Learning from feedback: the assistant gets better from the 👍 / 👎 people give in the chat.

The AI model itself (Groq / Gemini) cannot be re-trained from here. Instead the assistant keeps a
memory of questions that were answered correctly and shows the closest ones to the AI as worked
examples ("this kind of question was answered right with these tools and filters").
A 👎 with a note becomes a warning for similar questions next time.

Which answers are used:
  - 👍 answers of the same user (their own way of asking), and
  - 👍 / 👎 answers of a System Manager (an admin checks answers once, everyone benefits).
Only the QUESTION and the TOOL CALLS of an example are shown to the AI, never its answer or data.

site_config:
    ats_ai_learning : 0 to switch it off (default on)
"""

import json
import re

import frappe
from frappe.utils import cstr

LOG = "ATS AI Log"
MAX_EXAMPLES = 3
STOP = set("""a an the is are was were of in on for to and or with by at from me my i you your it this that
what which who how many much kitne kitna kitni kya kia kon kaun hai hain hy ha ka ki ke ko se mein mn main me
batao btao bata do dein de karo kro list total aaj kal please plz pls""".split())


def _enabled():
    return str(frappe.conf.get("ats_ai_learning", 1)) != "0"


def _words(text):
    text = re.sub(r"^\[[^\]]*\]\s*", "", cstr(text).lower())   # drop "[Employee EMP-1]" page labels
    return {w for w in re.findall(r"[a-z0-9\u0600-\u06ff]+", text) if len(w) > 1 and w not in STOP}


def _admins():
    key = "ats_ai_learning_admins"
    users = frappe.cache().get_value(key)
    if users is None:
        users = frappe.get_all("Has Role", filters={"role": "System Manager", "parenttype": "User"},
                               pluck="parent", limit_page_length=0) + ["Administrator"]
        frappe.cache().set_value(key, users, expires_in_sec=3600)
    return set(users)


def _memory():
    """Rated answers (cached 10 minutes): [{q, words, user, good, note, calls}]."""
    key = "ats_ai_learning_memory"
    data = frappe.cache().get_value(key)
    if data is not None:
        return data
    data = []
    if frappe.db.exists("DocType", LOG) and frappe.get_meta(LOG).has_field("feedback"):
        rows = frappe.get_all(LOG, filters={"feedback": ["in", ["Good", "Bad"]], "status": "Success"},
                              fields=["question", "user", "feedback", "feedback_note", "tool_calls"],
                              order_by="creation desc", limit_page_length=600)
        for r in rows:
            q = cstr(r.question)
            if q.startswith(("[Automation", "[CHANGE]")):
                continue
            calls = []
            try:
                for c in json.loads(r.tool_calls or "[]"):
                    if c.get("tool") in ("number_check", "calc_check", "web_check") or c.get("error"):
                        continue
                    args = json.dumps(c.get("args") or {}, ensure_ascii=False, default=str)
                    calls.append(f"{c.get('tool')}({args[:260]})")
            except Exception:
                calls = []
            data.append({"q": re.sub(r"^\[[^\]]*\]\s*", "", q)[:200], "words": sorted(_words(q)), "user": r.user,
                         "good": r.feedback == "Good", "note": cstr(r.feedback_note)[:200], "calls": calls[:4]})
    frappe.cache().set_value(key, data, expires_in_sec=600)
    return data


def forget_cache():
    frappe.cache().delete_value("ats_ai_learning_memory")


def examples(question):
    """Text for the AI with the closest rated questions, or ''."""
    if not _enabled():
        return ""
    try:
        want = _words(question)
        if len(want) < 2:
            return ""
        user, admins = frappe.session.user, _admins()
        scored = []
        for m in _memory():
            if m["user"] != user and m["user"] not in admins:
                continue
            have = set(m["words"])
            common = want & have
            if len(common) < 2:
                continue
            score = len(common) / len(want | have)
            if score >= 0.34:
                scored.append((score, m))
        scored.sort(key=lambda x: -x[0])
        good = [m for _s, m in scored if m["good"] and m["calls"]][:MAX_EXAMPLES]
        bad = [m for _s, m in scored if not m["good"] and m["note"]][:2]
        if not good and not bad:
            return ""
        lines = ["", "Learned from earlier answers in this ERP (use as a guide, the dates and names of the NEW "
                 "question still decide):"]
        for m in good:
            lines.append(f'- Answered RIGHT before: "{m["q"]}" -> ' + "; ".join(m["calls"]))
        for m in bad:
            lines.append(f'- Answered WRONG before: "{m["q"]}" - the user said: "{m["note"]}". Do not repeat that.')
        return "\n".join(lines) + "\n"
    except Exception:
        return ""
