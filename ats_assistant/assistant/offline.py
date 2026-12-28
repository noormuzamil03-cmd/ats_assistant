"""When every AI model is busy (free limit), the assistant still answers.

1. answer()  : the most common questions are answered straight from the ERP, without any AI:
               employees (whole company or one department), work orders (total / open / urgent),
               today's or yesterday's attendance (present / absent / late) and missing check-outs.
               The numbers come from the same tools the AI uses, so they are exact.
2. defer()   : anything else is saved and answered automatically a few minutes later, when the free
               limit opens again. The answer arrives in the chat (popup + bell), like an automation.

site_config:
    ats_ai_offline      : 0 to switch both off (default on)
    ats_ai_defer_minutes: minutes to wait before a saved question is answered (default 3)
"""

import re
from datetime import timedelta

import frappe
from frappe.utils import add_days, cint, cstr, getdate, now_datetime, nowdate

DEFER_PREFIX = "⏳ "

EMP = re.compile(r"\b(employees?|employes|staff|log|logon|mulazim|mulazmeen|workers?|banday|bande)\b", re.I)
HOW_MANY = re.compile(r"\b(kitne|kitny|kitni|kitna|how many|total|count|number of|tadad)\b", re.I)
WO = re.compile(r"\b(work ?orders?|wrk ?ordr|w\.?o\.?|slips?|maintenance)\b", re.I)
OPEN = re.compile(r"\b(open|pending|baqi|baki|remaining|incomplete|not completed|chal rah)", re.I)
URGENT = re.compile(r"\b(urgent|emergency|zaroori|fori)\b", re.I)
PRESENT = re.compile(r"\b(present|hazir|haazir|aaye|aye|aya|aaya|attendance|hazri|haazri)\b", re.I)
ABSENT = re.compile(r"\b(absent|ghair[ -]?hazir|nahi aaye|nahi aya|nahi aye|chutti par nahi)\b", re.I)
LATE = re.compile(r"\b(late|der se|dair se|lait)\b", re.I)
MISSING = re.compile(r"\b(missing|check ?out|checkout|out punch|punch out|sirf in)\b", re.I)
YESTERDAY = re.compile(r"\b(kal|yesterday|kl)\b", re.I)
# anything about another period / a comparison needs the AI (the quick answers are only for today / yesterday)
OTHER_PERIOD = re.compile(r"(\b(hafte|hafta|week|mahine|mahina|month|saal|year|pichle|pichhle|last|parson|"
                          r"compare|wise|chart|graph|trend|agar|what if|average|avg)\b|\d{1,2}[-/]\d{1,2}|\d{4})", re.I)
LIST = re.compile(r"\b(list|kon kon|kaun kaun|kon|kaun|names?|naam|who)\b", re.I)


def _enabled():
    return str(frappe.conf.get("ats_ai_offline", 1)) != "0"


def _department(question):
    """A department the user named (whole word), e.g. 'IT', 'Mechanical-2'."""
    from ats_assistant.assistant import understand

    text = " " + re.sub(r"[^\w\s-]", " ", cstr(question).lower()) + " "
    hits = []
    for doctype, name, label in understand._names():
        if doctype != "Department":
            continue
        base = re.sub(r"\s+-\s+[A-Z0-9]{2,8}$", "", label).strip().lower()
        if len(base) >= 2 and re.search(r"(?<![\w-])" + re.escape(base) + r"(?![\w-])", text):
            hits.append(base)
    return max(hits, key=len) if hits else None


def _say(roman, en, lang):
    return roman if lang != "en" else en


def _table(rows, cols, labels):
    if not rows:
        return ""
    out = ["| " + " | ".join(labels) + " |", "|" + "---|" * len(labels)]
    for r in rows[:15]:
        out.append("| " + " | ".join(cstr(r.get(c) or "").replace("|", "/") for c in cols) + " |")
    return "\n".join(out)


GREET = re.compile(r"^\W*(hi|hello|hey|salam|slam|assalam\w*|aoa|thanks?|thank you|shukriya|kaise ho|kese ho|"
                   r"how are you|good (morning|evening|afternoon))\b[\w\s?!.,]{0,25}$", re.I)


HELP = re.compile(r"\b(kya kya|kia kia|kya kar sakt|kia kr skt|kya bta sakt|kia bta skt|kya bata sakt|what can you|"
                  r"what do you do|help|madad|features|tum kya ho|aap kya ho|ap kya ho)\b", re.I)


def _capabilities(lang):
    if lang == "en":
        return ("I can answer from the ERP, for example:\n"
                "- **Employees**: how many, by department, who is who\n"
                "- **Attendance**: present / absent / late today or any day, missing check-outs, charts\n"
                "- **Leave** balance of an employee\n"
                "- **Work orders**: total, open, urgent, lists, pending approvals\n"
                "- **Reports**, stock, salary slips and what-if calculations\n"
                "- **Automations**: e.g. \"send me the absent list every day at 10\" or reminders\n"
                "Ask in English, Roman Urdu or Urdu, by typing or with the mic.")
    return ("Main ERP se ye sab bata sakta hoon, maslan:\n"
            "- **Employees**: kitne hain, department-wise, kaun kaun\n"
            "- **Attendance**: aaj ya kisi bhi din present / absent / late, missing check-out, chart\n"
            "- **Leave** balance kisi employee ki\n"
            "- **Work orders**: total, open, urgent, list, pending approvals\n"
            "- **Reports**, stock, salary slips aur \"agar ... to?\" wale hisaab\n"
            "- **Automations**: maslan \"roz 10 baje absent list bhejo\" ya yaad dihani\n"
            "English, Roman Urdu ya Urdu mein likh kar ya mic se poochhein.")


def _greeting(q, lang):
    """Hi / salam / thanks need no AI."""
    low = cstr(q).lower()
    name = (frappe.utils.get_fullname(frappe.session.user) or "").split(" ")[0]
    if any(w in low for w in ("thank", "shukriya", "شکریہ")):
        return {"urdu": "آپ کا شکریہ! کچھ اور پوچھنا ہو تو بتائیں۔", "en": "You're welcome! Ask me anything else."}.get(
            lang, "Koi baat nahi! Kuch aur poochhna ho to batayein.")
    if lang == "urdu":
        return f"وعلیکم السلام {name}! میں ٹھیک ہوں۔ حاضری، ورک آرڈرز، ملازمین یا رپورٹس کے بارے میں پوچھیں۔"
    fine = bool(re.search(r"\b(how are|how r u|kaise|kese|kaisay|kya haal|kia haal)\b", low)) or "کیسے" in low
    if lang == "en":
        return (f"I'm fine, thank you {name}! " if fine else f"Hi {name}! ") + \
            "Ask me about attendance, work orders, employees or reports."
    hello = "Walaikum assalam" if re.search(r"\b(salam|assalam|aoa|slam)", low) else "Assalam o alaikum"
    return (f"{hello} {name}! " + ("Main theek hoon, shukriya. " if fine else "") +
            "Attendance, work orders, employees ya reports ke baare mein poochhein.")


def answer(question):
    """-> answer text, or None when this question needs the AI."""
    if not _enabled():
        return None
    from ats_assistant.assistant import tools
    from ats_assistant.assistant.api import text_lang

    q = cstr(question)
    from ats_assistant.assistant.api import _is_chat

    if _is_chat(q) or GREET.match(q) or re.fullmatch(r"\s*(السلام|اسلام|سلام|شکریہ|آپ کیسے ہیں)[\s\S]{0,40}", q):
        lang = text_lang(q)
        if lang == "en" and re.search(r"\b(salam|assalam\w*|aoa|shukriya|bhai|kaise|kese|jee|ji)\b", q, re.I):
            lang = "roman"
        return _greeting(q, lang)
    if HELP.search(q) and len(q) < 80:
        return _capabilities(text_lang(q))
    if OTHER_PERIOD.search(q) or len(q) > 160:
        return None
    lang = text_lang(q)
    day = add_days(getdate(nowdate()), -1) if YESTERDAY.search(q) else getdate(nowdate())
    when_r = "kal" if day != getdate(nowdate()) else "aaj"
    when_e = "yesterday" if day != getdate(nowdate()) else "today"
    try:
        # missing check-out
        if MISSING.search(q) and not WO.search(q):
            r = tools.missing_checkout(date=str(day), department=_department(q))
            n = r.get("missing_checkout") or 0
            text = _say(f"{when_r.title()} **{n}** check-out missing hain ({r.get('employees', 0)} employees).",
                        f"**{n}** missing check-outs {when_e} ({r.get('employees', 0)} employees).", lang)
            return text + ("\n\n" + _table(r.get("list") or [], ["Employee", "Name", "Department", "Check In"],
                                           ["Employee", "Name", "Department", "Check In"]) if n else "")

        # attendance of a day
        if (PRESENT.search(q) or ABSENT.search(q) or LATE.search(q)) and not WO.search(q):
            show = "absent" if ABSENT.search(q) else "late" if LATE.search(q) else "present"
            r = tools.attendance_summary(date=str(day), department=_department(q),
                                         show=show if LIST.search(q) else None)
            if r.get("holiday"):
                hol = f" ({r['holiday']})"
            else:
                hol = ""
            text = _say(
                f"{when_r.title()}{hol}: **{r.get('present', 0)}** present, **{r.get('absent', 0)}** absent, "
                f"**{r.get('late', 0)}** late, **{r.get('on_leave', 0)}** chutti par "
                f"(kul {r.get('active_employees', 0)} active employees).",
                f"{when_e.title()}{hol}: **{r.get('present', 0)}** present, **{r.get('absent', 0)}** absent, "
                f"**{r.get('late', 0)}** late, **{r.get('on_leave', 0)}** on leave "
                f"(out of {r.get('active_employees', 0)} active employees).", lang)
            rows = r.get(show + "_list") or []
            if rows:
                text += "\n\n" + _table(rows, ["employee", "name", "department", "check_in"],
                                        ["Employee", "Name", "Department", "Check In"])
            return text

        # work orders
        if WO.search(q) and (HOW_MANY.search(q) or OPEN.search(q) or URGENT.search(q) or LIST.search(q)):
            if not frappe.db.exists("DocType", "Work Order Slip") or not tools._readable("Work Order Slip"):
                return None
            base = [["docstatus", "!=", 2]]
            total = tools._db_count("Work Order Slip", {"filters": base})
            open_n = tools._db_count("Work Order Slip", {"filters": base + [["work_status", "!=", "Completed"]]})
            meta = frappe.get_meta("Work Order Slip")
            urgent = None
            if meta.has_field("priority"):
                urgent = tools._db_count("Work Order Slip", {"filters": base + [
                    ["work_status", "!=", "Completed"], ["priority", "in", ["Urgent", "Emergency"]]]})
            if URGENT.search(q) and urgent is not None:
                return _say(f"**{urgent}** urgent / emergency work orders abhi open hain.",
                            f"**{urgent}** urgent / emergency work orders are open.", lang)
            if OPEN.search(q):
                return _say(f"**{open_n}** work orders abhi open hain (kul {total} mein se).",
                            f"**{open_n}** work orders are open (out of {total}).", lang)
            return _say(f"Kul **{total}** work orders hain; in mein **{open_n}** abhi open hain.",
                        f"There are **{total}** work orders in total; **{open_n}** are open.", lang)

        # employees
        if EMP.search(q) and HOW_MANY.search(q):
            dept = _department(q)
            r = tools.employee_stats(department=dept)
            shown = (dept.upper() if len(dept) <= 3 else dept.title()) if dept else ""
            where_e = f" in {shown}" if dept else ""
            return _say((f"{shown} department mein " if dept else "") + f"**{r.get('total', 0)}** active employees hain.",
                        f"There are **{r.get('total', 0)}** active employees{where_e}.", lang)
    except Exception:
        frappe.db.rollback()
        return None
    return None


def defer(question, context=None):
    """Save the question and answer it automatically in a few minutes. -> minutes, or None."""
    if not _enabled():
        return None
    from ats_assistant.assistant import automation

    if not frappe.db.exists("DocType", automation.DOCTYPE):
        return None
    user = frappe.session.user
    # one waiting question per user at a time (no pile-up while the limit is closed)
    waiting = frappe.get_all(automation.DOCTYPE, filters={"user": user, "enabled": 1,
                             "title": ["like", DEFER_PREFIX + "%"]}, pluck="name", limit_page_length=5)
    if len(waiting) >= 3:
        return None
    minutes = max(1, cint(frappe.conf.get("ats_ai_defer_minutes") or 3))
    at = now_datetime() + timedelta(minutes=minutes)
    try:
        doc = frappe.get_doc({
            "doctype": automation.DOCTYPE, "enabled": 1, "user": user, "kind": "Question",
            "title": (DEFER_PREFIX + cstr(question).strip())[:120], "frequency": "Once",
            "run_date": at.date(), "run_time": at.strftime("%H:%M:00"), "question": cstr(question)[:2000],
            "send_email": 0,
        })
        doc.next_run = automation.compute_next(doc, now_datetime()) or at
        doc.insert(ignore_permissions=True)
        frappe.db.commit()
        return minutes
    except Exception:
        frappe.db.rollback()
        frappe.log_error(title="ATS Assistant defer", message=frappe.get_traceback())
        return None
