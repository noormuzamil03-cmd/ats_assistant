"""Better understanding for the ATS Assistant.

1. understand()     : a quick model first re-writes the user's message as one clear, complete request
                      (follow-ups like "list" / "aur kal ka?" / "iska" are resolved from the chat, dates are
                      worked out) and says which topics it needs.
2. erp_hints()      : words in the question are matched with this ERP's real departments, branches,
                      designations and the company glossary ("CP" -> "CONCRETE PLANT - NSA").
3. unknown_numbers(): after the answer is written, every big number in it must come from a tool result;
                      if not, the assistant is asked to check again (stops made-up numbers).
4. Glossary         : DocType "ATS AI Glossary" - company words the assistant must know
                      (System Manager adds them in the ERP or by telling the chat "CP matlab Concrete Plant").

site_config:
    ats_ai_understand : 0 to switch the understanding step off (default on)
"""

import json
import re

import frappe
from frappe.utils import add_days, cint, cstr, getdate, nowdate

from ats_assistant.assistant import llm

GLOSSARY = "ATS AI Glossary"
TOPICS = ["attendance", "leave", "reports", "salary", "automation", "web", "wo", "system", "sql", "overview", "sales", "stock",
          "action", "tools"]

UNDERSTAND_PROMPT = """You prepare a user's message for an ERP assistant (HR / payroll / attendance / work orders).
Today is {today} ({weekday}). {dates} {page}
Company words: "work order / WO / slip / machine kharab" = Work Order Slip (maintenance), never manufacturing.
"sale / sales / bikri" = SALES (Sales Invoices), never salary ("tankhwa / salary" = salary).
"total / all / list of work orders" means ALL of them; only "open / pending / baqi" means not completed.
Read the recent chat and the NEW message. Return ONLY a JSON object:
{{"request": "<the new message as ONE clear, complete English request. Resolve follow-ups (list, aur kal ka, iska,
  same for IT, wo wala ...) from the chat. Turn relative dates into the exact dates given above (a period as
  "from YYYY-MM-DD to YYYY-MM-DD"). Fix spelling / voice mistakes. Keep names, IDs and numbers
  exactly. Do NOT answer it.>",
 "topics": [any of: attendance, leave, reports, salary, automation, web, wo, system, sql, overview, sales, stock, action, tools (the ERP's tools / screens)],
 "small_talk": <true only for greetings / thanks / chit-chat with no data needed>}}
Topics: attendance = present/absent/late/checkin/checkout/overtime hours; leave = leave balance/applications;
reports = a named report or register; salary = salary/payroll/overtime amount/what-if costs; automation = do something
regularly or later, reminders, email; web = general world knowledge; wo = work orders / machines / completion;
system = apps/version/company; sql = needs joins or day/month-wise grouping;
overview = several of these at once / summary / khulasa / "sab ki list"; sales = sale / bikri / invoices / customers /
effect of an event (long march, strike, closed city) on sales; stock = stock / maal / inventory of an item;
action = the user wants to CHANGE data (remove / hata do / delete / cancel, duplicate attendance, mark attendance,
update / badal do a field). Add the topic of the data too (e.g. attendance). Asking ABOUT cancelled records
("how many cancelled", "cancelled kitne", "kitne cancel hue", or just "cancelled" after a count question) is NOT
action: it is a question - use the topic of the data (e.g. wo) and write the request as "how many ... are cancelled"."""


# ---------------------------------------------------------------- dates worked out in code (the AI got them wrong)

def date_ranges(today=None):
    """Exact dates for the usual Urdu / English words (week = Monday to Sunday)."""
    t = getdate(today or nowdate())
    week_start = add_days(t, -t.weekday())
    month_start = t.replace(day=1)
    last_month_end = add_days(month_start, -1)
    return {
        "today": t, "yesterday": add_days(t, -1), "parson": add_days(t, -2), "tomorrow": add_days(t, 1),
        "this_week": (week_start, t), "last_week": (add_days(week_start, -7), add_days(week_start, -1)),
        "this_month": (month_start, t), "last_month": (last_month_end.replace(day=1), last_month_end),
        "last_7_days": (add_days(t, -6), t), "last_30_days": (add_days(t, -29), t),
    }


def date_line(today=None):
    d = date_ranges(today)

    def r(k):
        return f"{d[k][0]} to {d[k][1]}"

    return (f"Dates: aaj/today {d['today']}; kal (past) / yesterday {d['yesterday']}; parson (past) / day before "
            f"yesterday {d['parson']}; kal (future) / tomorrow {d['tomorrow']}; is hafte / this week {r('this_week')}; "
            f"pichle hafte / last week {r('last_week')}; is mahine / this month {r('this_month')}; pichle mahine / "
            f"last month {r('last_month')}; last 7 days {r('last_7_days')}. A period ALWAYS needs both ends: "
            f"use ['between', [from, to]], never only '>=' or only '<='.")


# ---------------------------------------------------------------- 1. understanding step

def understand(question, past, page_rule=""):
    """-> {"request", "topics", "small_talk"} or None (then the normal way is used)."""
    if str(frappe.conf.get("ats_ai_understand", 1)) == "0":
        return None
    today = getdate(nowdate())
    chat = []
    for m in (past or [])[-4:]:
        chat.append(("User: " if m["role"] == "user" else "Assistant: ") + cstr(m.get("content"))[:300])
    page = ""
    if page_rule:
        line = next((x for x in page_rule.splitlines() if x.startswith("The page the user has open")), "")
        page = (line[:200] + " Use this page ONLY if the new message points to it (is / iska / yeh / this / "
                "is list / is record); otherwise ignore the page completely.")
    prompt = UNDERSTAND_PROMPT.format(today=today.isoformat(), weekday=today.strftime("%A"), page=page,
                                     dates=date_line(today))
    content = ("Recent chat:\n" + "\n".join(chat) + "\n\n" if chat else "") + "NEW message: " + cstr(question)[:800]
    try:
        reply = llm.chat(prompt, [{"role": "user", "content": content}], [], fast=True)
        raw = cstr(reply.get("text"))
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            return None
        data = json.loads(match.group(0))
        request = cstr(data.get("request")).strip()
        topics = [t for t in (data.get("topics") or []) if t in TOPICS]
        if not request:
            return None
        return {"request": request[:600], "topics": topics, "small_talk": bool(data.get("small_talk"))}
    except Exception:
        return None


# ---------------------------------------------------------------- 2. ERP names + glossary

def _names():
    """Departments / branches / designations of this ERP (cached 10 minutes)."""
    cache_key = "ats_ai_erp_names"
    data = frappe.cache().get_value(cache_key)
    if data:
        return data
    data = []
    for doctype, label_field in (("Department", "department_name"), ("Branch", "branch"),
                                 ("Designation", "designation_name")):
        try:
            meta = frappe.get_meta(doctype)
            fields = ["name"] + ([label_field] if meta.get_field(label_field) else [])
            for r in frappe.get_all(doctype, fields=fields, limit_page_length=2000):
                data.append([doctype, r.name, cstr(r.get(label_field) or r.name)])
        except Exception:
            pass
    frappe.cache().set_value(cache_key, data, expires_in_sec=600)
    return data


def _initials(text):
    words = [w for w in re.findall(r"[A-Za-z]+", text) if w.lower() not in ("and", "of", "the", "&")]
    return "".join(w[0] for w in words).lower() if len(words) >= 2 else ""


def glossary():
    if not frappe.db.exists("DocType", GLOSSARY):
        return []
    data = frappe.cache().get_value("ats_ai_glossary")
    if data is None:
        data = [[cstr(r.term), cstr(r.meaning)] for r in frappe.get_all(
            GLOSSARY, filters={"enabled": 1}, fields=["term", "meaning"], limit_page_length=500)]
        frappe.cache().set_value("ats_ai_glossary", data, expires_in_sec=600)
    return data


def erp_hints(question):
    """Lines like: "cp" = Department "CONCRETE PLANT - NSA"."""
    text = " " + re.sub(r"[^\w\s-]", " ", cstr(question).lower()) + " "
    words = set(text.split())
    hints = []
    for term, meaning in glossary():
        t = term.lower().strip()
        if t and re.search(r"(?<![\w])" + re.escape(t) + r"(?![\w])", text):
            hints.append(f'"{term}" means: {meaning}')
    found = {}
    for doctype, name, label in _names():
        base = re.sub(r"\s+-\s+[A-Z0-9]{2,8}$", "", label).strip()
        low = base.lower()
        hit = None
        if len(low) >= 2 and re.search(r"(?<![\w])" + re.escape(low) + r"(?![\w])", text):
            hit = low
        else:
            ini = _initials(base)
            if len(ini) >= 2 and ini in words:
                hit = ini
            elif len(low) >= 5:
                first = low.split()[0]
                if len(first) >= 5 and first in words:
                    hit = first
        if hit:
            found.setdefault((hit, doctype), []).append(name)
    for (hit, doctype), names in found.items():
        if len(names) <= 4:
            hints.append(f'"{hit}" = {doctype} ' + " / ".join(f'"{n}"' for n in names))
    return hints[:12]


def remember_term(term, meaning):
    """Save a company word for the assistant (System Manager only)."""
    from ats_assistant.assistant.tools import ToolError

    if "System Manager" not in frappe.get_roles():
        raise ToolError("Only a System Manager can teach new company words. Ask your admin.")
    if not frappe.db.exists("DocType", GLOSSARY):
        raise ToolError("Glossary is not installed yet (run bench migrate).")
    term, meaning = cstr(term).strip()[:80], cstr(meaning).strip()[:300]
    if not term or not meaning:
        raise ToolError("Give the word and its meaning.")
    name = frappe.db.get_value(GLOSSARY, {"term": term})
    if name:
        frappe.db.set_value(GLOSSARY, name, {"meaning": meaning, "enabled": 1})
    else:
        frappe.get_doc({"doctype": GLOSSARY, "term": term, "meaning": meaning, "enabled": 1}).insert(
            ignore_permissions=True)
    frappe.cache().delete_value("ats_ai_glossary")
    return {"saved": True, "term": term, "meaning": meaning,
            "note": "From now on the assistant understands this word for everyone."}


# ---------------------------------------------------------------- 3. number check

NUM = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?(?![\w])")


def _nums(text):
    out = set()
    for m in NUM.findall(cstr(text)):
        try:
            v = float(m.replace(",", ""))
        except ValueError:
            continue
        out.add(round(v, 2))
        out.add(round(v))
    return out


def unknown_numbers(answer, messages, question):
    """Big numbers in the answer that are in no tool result, question or date (likely made up)."""
    known = _nums(question)
    for m in messages:
        if m.get("role") == "tool" or m.get("role") == "user":
            known |= _nums(m.get("content"))
    today = getdate(nowdate())
    for d in range(-400, 40):
        day = add_days(today, d)
        known |= {day.year, day.day, day.month}
    out = []
    for m in NUM.findall(cstr(answer)):
        try:
            v = float(m.replace(",", ""))
        except ValueError:
            continue
        if v < 100 or 1900 <= v <= 2100:
            continue  # small counts, list sizes, years are fine
        if round(v, 2) in known or round(v) in known:
            continue
        # rounding the AI may do (e.g. 182243.6 -> 182,244 or 182,243.60)
        if any(abs(v - k) <= max(1, abs(k) * 0.0005) for k in known if k >= 100):
            continue
        out.append(m)
    return out[:8]
