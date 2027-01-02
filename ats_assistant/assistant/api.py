import json
import re
import time

import frappe
from frappe.utils import add_days, cstr, getdate, now_datetime, nowdate

from ats_assistant.assistant import audit, learning, llm, tools, understand

MAX_STEPS = 8
NUDGE_STEP = 5   # after this many rounds the AI is told to answer with what it has
MAX_HISTORY = 4
PER_MINUTE = 12   # questions per user per minute (protects the free API limit and the server)
MAX_SECONDS = 75  # stop looking for more data after this (the web request must finish in time)

SYSTEM_PROMPT = """You are "ATS Assistant", the ERP assistant of {company} (ERPNext / HRMS).
Today {today} ({weekday}), yesterday {yesterday}, time {time}, currency {currency}. User: {user_name} ({user}{employee}).
{dates}

Rules:
- Get every fact from tools, never invent names or numbers. Use few tool calls; if a tool gives an error, fix the
  call and retry once. Never call the same tool with the same arguments twice. Never say you cannot reach the data.
- A tool says a name is not found / gives "Available" names: tell the user it does not exist and show the available
  names; do not keep searching. 0, an empty list or "not set" IS the answer: say it plainly and stop.
- You only READ ERP data. To change data (remove duplicates, cancel / delete, mark attendance, update a field) use
  the plan_* tools ONLY when they are in your tools; without them say you cannot change data (do it in the ERP).
- Counts / totals: aggregate (exact). Employee counts or lists: employee_stats (Active only unless asked; never a
  'like' filter with short words such as IT / HR).
- Your own functions (list_doctypes, query_records ...) are internal: never name, list or count them. "Tools" in a
  question means the ERP's tools / screens: call list_tools (Tool DocTypes + the company's own pages); for
  physical tools (Item / Asset / machine) search those instead.
  "What can you do" = answer in plain words (attendance, leaves, salary, work orders, reports, reminders, emails).
- A named person, ID, item, machine or document: search_records first, then use the exact ID.
- Unsure of a DocType or field: list_doctypes / describe_doctype. Dates YYYY-MM-DD (aaj = today, kal = yesterday).
[[reports]]- A ready report fits (stock, leave, salary, attendance): list_reports -> describe_report -> run_report.
[[/reports]][[web]]- World facts (presidents, countries, famous people, history): ALWAYS call web_lookup first (your own memory
  is out of date), then answer from it and say it is from Wikipedia.
  Never send company data to it.
[[/web]][[sql]]- Joins or per-day / per-month grouping: run_sql when it is in your tools.
[[/sql]]- A tool error about a field that does not exist is NOT a permission problem: call describe_doctype and retry
  with the real field. Say "no access" only when the error clearly says the user lacks permission.
- Salary, payroll, bank, loan, advance, CNIC and income-tax data is closed for the assistant: say it is not
  available in chat.
[[wo]]- "work order / WO / slip / machine kharab" = DocType "Work Order Slip" (not manufacturing "Work Order" unless the
  user says production). Fields: machine_name, defect_description, priority, date, requesting_department,
  assigned_department, work_status (Not Started / Pending / In Progress / Pending Approval / Rework Required /
  Completed). "total / all / list / saare work orders" = ALL Work Order Slips with docstatus != 2 (do NOT filter
  by status). "cancelled / cancel hue / cancel kiye" work orders = Work Order Slips with filter [["docstatus","=",2]]
  (there is NO "Cancelled" work_status); "last week / is mahine cancel hue" = docstatus 2 and modified in that period. Only "open / pending / baqi / not completed" = work_status != Completed and docstatus != 2. "completion / approval / rework" = DocType
  "Work Order Completion" (workflow_state: Pending Approval / Rework Required / Approved).
[[/wo]][[attendance]]- Attendance of a day (present / absent / late / on leave, department-wise, attendance chart): ALWAYS
  attendance_summary (it has by_department); never aggregate / run_sql for attendance counts.
  Missing checkout / out punch nahi: missing_checkout (one day or from_date / to_date).
[[/attendance]][[leave]]- Leave balance of an employee: leave_balance.
[[/leave]]- "CEO / GM / manager / incharge kon hai": search_records with the title; also try related titles
  (CEO -> Chief / Director / Managing, GM -> General Manager).
[[salary]]- WHAT-IF ("agar ... to?"): only a calculation, nothing in the ERP changes. Get the CURRENT numbers with tools
  (payroll_baseline, employee_stats ...), work out the scenario ONLY with calculate, then answer with a table
  | Item | Current | Scenario | Difference (%) |, a line "Assumptions: ..." and the monthly (and yearly) impact.
  Headcount ("N helper aur rakh lein"): payroll_baseline(designation=...) gives "Avg Gross Pay per employee"; if that
  designation has no slips, use the company average per employee and say so. Then calculate N x average.
  "If X is closed / stops for a day": use the AVERAGE PER DAY of the last 90 days, not only today. Sales = submitted
  Sales Invoices (docstatus=1, grand_total), grouped by the field that holds the place (find it with describe_doctype:
  territory, customer, cost_center, set_warehouse ...). If no field holds the place, say so and ask which one.
[[/salary]][[sales]]- "sale / sales / bikri / farokht" = SALES (Sales Invoice), NEVER salary ("tankhwa / salary" is salary).
  Sales questions and sales what-if: sales_baseline first (avg per day / weekday, share by territory, place=...).
  Events (long march, strike, hartal, rain, holiday, a city closed): this is an ESTIMATE. Use the average for that
  weekday, find the affected place's share, and show a small table of scenarios (e.g. 25% / 50% / 100% loss of the
  affected sales) made with calculate. Say clearly the real effect depends on how much business stops.
  If sales_baseline says no invoices, say sales are not recorded in this ERP; never use salary data instead.
[[/sales]][[stock]]- Stock of an item ("cement ka stock", "kitna maal hai", warehouse-wise): stock_balance (it finds the item by
  name or code itself). Never guess other stock DocTypes.
[[/stock]][[automation]]- Automations / reminders (something regularly or at a later time): manage_automation. The question = the user's OWN words
  (keep "total", "all", "open", "list" ...), only make dates relative and add the department / employee ID. kind=Question for data, Reminder only for
  "yaad dilana". "N minute baad" = in_minutes=N (do not work out the clock time yourself). Create / delete / pause / resume / run_now ONLY when the latest message clearly asks; for "?",
  "nahi aaya" use action=list and explain honestly (next_run = future time, last_run = when it really ran).
  Say the exact email address from the tool result; if the result has email_warning or scheduler_warning, tell
  the user plainly. Never claim something ran or was sent unless the tool says so. After creating: one line with
  when it runs; the result comes in this chat (popup + bell).
[[/automation]][[overview]]- Several topics at once (summary, khulasa, "sab ki list", e.g. work orders + employees + late + approvals):
  call overview ONCE (not many tools) and answer with one short line per topic (count + up to 5 names).
[[/overview]][[memory]]- The admin teaches a company word ("CP matlab Concrete Plant", "remember X means Y"): call remember_term.
[[/memory]][[action]]- CHANGING data: plan_remove_duplicate_attendance / plan_mark_attendance / plan_cancel_records /
  plan_update_field. They only make a PREVIEW, nothing changes until the user presses the confirm button under your
  answer. Use them only when the latest message clearly asks for a change; if it is unclear WHICH records / date /
  value, ask first. Reply: one line with what will happen (counts), a short preview table, then "Neeche ✅ Haan, karo
  dabayein ya Cancel". Never say it is done, never call a plan tool twice for the same request.
[[/action]]- "Matched in this ERP" lines (when given) show the real names of what the user said: use those exact names.
- If the message is really unclear even with the chat, ask ONE short question instead of guessing.

Answer style:
- Reply in the SAME language as the user's latest message (English -> English, Roman Urdu -> Roman Urdu, Urdu
  script -> Urdu script). A Roman Urdu question gets the WHOLE answer in Roman Urdu, not English. Never Hindi /
  Devanagari. Never mix scripts: no Urdu-script sentence in a Roman Urdu or English answer. Voice questions can have spelling mistakes: understand the meaning.
- "Cancelled / cancel hue / cancel kiye" records of ANY document = filter [["docstatus","=",2]] (date of cancel =
  modified). A one-word follow-up like "cancelled" after a count = how many of those are cancelled (a question,
  not a request to cancel anything). Answer counts in a full short sentence, e.g. "Kul 15 work orders hain."
- Short, main answer first, like a colleague: no DocType / field / tool names and no technical words (docstatus,
  filters, "!= 2", "(truncated)"), no "---", no "let me know".
- Lists: markdown table with max 15 rows and say the total; the chat adds View all + Excel with the complete list
  by itself. No "Total" rows inside tables.
- Charts / "...-wise": give a markdown table (label + number columns); the chat draws the chart and Excel itself.
- Link records like [EMP-0001](/app/employee/EMP-0001).
"""


RESTRICTED_RULE = """- Salary, payroll, bank, loan, advance, CNIC and income-tax data is closed for the assistant: say it is not
  available in chat.
"""
SALARY_OPEN_RULE = """- Salary slips / payroll / income tax CAN be answered (Salary Slip docstatus=1: gross_pay, net_pay,
  total_deduction, payment_days, start_date) or salary reports. Bank, CNIC, loan and advance data stay closed.
"""


# Topic groups: only the tools and rules a question needs are sent to the AI (much fewer tokens = faster,
# and the free AI limit lasts longer). Core tools are always sent.
GROUP_WORDS = {
    "attendance": ("attend", "present", "absent", "late", "hazir", "haazir", "ghair", "checkin", "check in",
                   "check-in", "checkout", "check out", "punch", " aya", "aaye", "aaya", "duty", "shift", "missing"),
    "leave": ("leave", "chutti", "chhutti", "chuti", "balance"),
    "reports": ("report", "register", "ledger", "statement", "stock"),
    "salary": ("salary", "salry", "tankhwa", "payroll", "slip", "overtime", " ot ", "gross", "net pay", "agar ",
               "what if", "whatif", "kharcha", "cost", "rate", "increase", "barha", "%", "bonus", "tax", "eobi",
               "wage", "pay "),
    "sales": ("sale", "bikri", "farokht", "invoice", "revenue", "customer", "selling", "long march",
              "strike", "hartal", "band ho", "closed"),
    "automation": ("roz ", "daily", "every ", "har ", "baje", "remind", "yaad", "automation", "schedule", "email",
                   "mail", "bhej", "baad", "mint", "minute", "band karo", "delete", "pause", "resume", "chalao",
                   "weekly", "monthly"),
    "web": ("president", "prime minister", "minister", "capital", "wikipedia", "who is", "kon hai", "kaun hai",
            "country", "history", "population", "ceo of", "world", "pakistan", "cricket", "weather"),
    "system": ("version", "installed", "apps", "system", "company"),
    "tools": ("tool", "screen", "page"),
    "overview": ("summary", "khulasa", "overview", "dashboard", "sab ki", "sab kuch", "everything", "pending approval",
                 "approvals", "aprroval", "approval", "sb ki", "sab ka", "sb ka"),
    "action": ("duplicate", "remove", "hatao", "hata do", "hata den", "hatado", "delete", "cancel kar", "cancel karo",
               "mark kar", "laga do", "lagado", "update kar", "badal do", "change kar", "set kar", "khatam kar",
               "saaf kar", "clean"),
    "stock": ("stock", "maal", "inventory", "godown", "warehouse", "qty", "quantity", "item", "cement", "bags",
              "available", "mojood"),
    "memory": ("matlab", "means", "yaad rakh", "remember", "samjho", "glossary", "ka matlab"),
    "wo": ("work order", "wo ", " wo", "slip", "machine", "completion", "rework", "approval", "maintenance", "kharab"),
    "sql": ("wise", "trend", "month", "per day", "compare", "join", "average"),
}
GROUP_TOOLS = {
    "attendance": ["attendance_summary", "missing_checkout"], "leave": ["leave_balance"],
    "reports": ["list_reports", "describe_report", "run_report"], "salary": ["payroll_baseline", "calculate"],
    "automation": ["manage_automation"], "web": ["web_lookup"], "system": ["system_info"],
    "tools": ["list_tools"], "sql": ["run_sql"],
    "wo": [], "memory": ["remember_term"], "overview": ["overview"], "sales": ["sales_baseline", "calculate"],
    "stock": ["stock_balance"],
    "action": ["plan_remove_duplicate_attendance", "plan_mark_attendance", "plan_cancel_records", "plan_update_field"],
}
CORE_TOOLS = ["list_doctypes", "describe_doctype", "query_records", "aggregate", "get_document", "search_records",
              "employee_stats"]
CHAT_WORDS = {"hi", "hello", "hey", "salam", "assalam", "assalamualaikum", "aoa", "o", "alaikum", "walaikum",
              "how", "are", "you", "u", "r", "kaise", "kese", "kaisay", "ho", "hain", "hai", "ap", "aap", "tum",
              "thanks", "thank", "shukriya", "ok", "okay", "good", "morning", "evening", "night", "bye", "allah",
              "hafiz", "theek", "thik", "main", "mein", "bhi", "fine", "great", "nice", "acha", "achha", "jee", "ji",
              "g", "yes", "no", "nahi", "im", "i", "am", "a", "girl", "boy", "who", "your", "name", "kya", "naam"}


def _is_chat(question):
    """Small talk only (hi / kaise ho / thanks ...): no data tools needed."""
    words = re.findall(r"[a-z]+", cstr(question).lower())
    return 0 < len(words) <= 8 and all(w in CHAT_WORDS for w in words)


def _groups(question, history=None, page=""):
    """Which topic groups a question needs (also looks at the last two questions for short follow-ups)."""
    def find(text):
        t = " " + cstr(text).lower() + " "
        return {g for g, words in GROUP_WORDS.items() if any(w in t for w in words)}

    found = find(question) | find(page)
    if not _is_chat(question) and (len(cstr(question).split()) <= 4 or not found):
        for h in [h for h in (history or []) if h.get("role") == "user"][-2:]:
            found |= find(h.get("content"))
    if _is_chat(question):
        return set()
    if not found:
        found = {"reports", "attendance", "wo"}  # unknown topic: give the general data tools
    return found


def _system_prompt(groups=None):
    user = frappe.session.user
    today = getdate(nowdate())
    emp = frappe.db.get_value("Employee", {"user_id": user, "status": "Active"},
                              ["name", "employee_name", "department"], as_dict=True)
    employee = f", employee {emp.name}, department {emp.department}" if emp else ""
    company = (frappe.defaults.get_user_default("Company")
               or frappe.db.get_single_value("Global Defaults", "default_company") or "the company")
    currency = frappe.db.get_value("Company", company, "default_currency") if company else ""
    prompt = SYSTEM_PROMPT
    keep = set(GROUP_TOOLS) if groups is None else set(groups)
    for g in GROUP_TOOLS:
        if g in keep:
            prompt = prompt.replace(f"[[{g}]]", "").replace(f"[[/{g}]]", "")
        else:
            prompt = re.sub(r"\[\[" + g + r"\]\].*?\[\[/" + g + r"\]\]", "", prompt, flags=re.S)
    if tools._allow_sensitive():
        prompt = prompt.replace(RESTRICTED_RULE, "")
    elif tools._allow_salary():
        prompt = prompt.replace(RESTRICTED_RULE, SALARY_OPEN_RULE)
    return prompt.format(
        company=company,
        today=today.isoformat(),
        weekday=today.strftime("%A"),
        yesterday=add_days(today, -1),
        dates=understand.date_line(today),
        time=now_datetime().strftime("%H:%M"),
        currency=currency or "PKR",
        user_name=frappe.utils.get_fullname(user),
        user=user,
        employee=employee,
    )


def _history(history):
    if isinstance(history, str):
        try:
            history = json.loads(history or "[]")
        except Exception:
            history = []
    out = []
    for h in (history or [])[-MAX_HISTORY:]:
        role = h.get("role") if isinstance(h, dict) else None
        if role in ("user", "assistant") and h.get("content"):
            content = cstr(h["content"])[:500]
            if role == "user":
                page = cstr(h.get("page")).strip()[:120]
                content = f"(asked on page: {page or 'no page'}) {content}"
            out.append({"role": role, "content": content})
    # The conversation must start with the user
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def _rate_limit():
    key = f"ats_ai_rate:{frappe.session.user}:{now_datetime().strftime('%Y%m%d%H%M')}"
    count = frappe.cache().incr(key)
    frappe.cache().expire(key, 70)
    if count > PER_MINUTE:
        frappe.throw("Too many questions at once. Please try again in a minute.", title="Please wait")


def _allowed():
    if frappe.session.user == "Guest":
        frappe.throw("Please log in.", frappe.PermissionError)
    # Only these roles may use the assistant (change with: bench set-config --parse ats_ai_roles '[...]')
    roles = frappe.conf.get("ats_ai_roles") or ["AI Assistant User"]
    if not (set(roles) & set(frappe.get_roles())) and frappe.session.user != "Administrator":
        frappe.throw("You are not allowed to use the assistant.", frappe.PermissionError)


CONTEXT_RULE = """
The page the user has open right now: {what}.
- When the user says "is / iska / iski / iske / yeh / this / is employee / is record / is report / is list", or
  asks something that needs a record but names none, they mean THIS page. Do not ask which one.
- {how}
- If the user clearly names another record, use that one instead. Ignore this page for general questions.
- Earlier messages show the page they were asked on. If this page is different from the page of the previous
  question, a short or vague question ("total kitne hain", "kitne hain", "list do", "kis ke hain") is about
  THIS page, not the earlier topic. Follow the earlier topic only when the user clearly continues it
  ("aur kal ka?", "IT ka bhi batao").
"""


def _page_context(context):
    """What the user is looking at (sent by the chat window). Checked against the user's permissions."""
    try:
        c = json.loads(context) if isinstance(context, str) else (context or {})
    except Exception:
        return "", ""
    if not isinstance(c, dict):
        return "", ""
    kind = cstr(c.get("type"))
    doctype = cstr(c.get("doctype")).strip()[:140]
    if doctype in ("ATS AI Automation", "ATS AI Log", "ATS AI Glossary"):
        return "", ""  # the assistant's own pages are not a topic
    try:
        if kind == "form" and doctype and c.get("name"):
            name = cstr(c.get("name")).strip()[:140]
            if tools._blocked(doctype) or not frappe.db.exists(doctype, name) \
                    or not frappe.has_permission(doctype, "read", name):
                return "", ""
            title = cstr(c.get("title")).strip()[:140]
            label = f"{doctype} {name}" + (f" ({title})" if title and title != name else "")
            emp = name if doctype == "Employee" else None
            if not emp and frappe.get_meta(doctype).has_field("employee"):
                emp = frappe.db.get_value(doctype, name, "employee")
            how = (f'Use get_document(doctype="{doctype}", name="{name}") for its details.'
                   + (f" Its employee ID is {emp}: use it as employee in other tools (attendance, check-ins, "
                      f"leave balance, salary slips, missing check-out)." if emp else ""))
            shown = name + (f" ({title})" if title and title != name else "")
            return CONTEXT_RULE.format(what=f'the {doctype} record "{shown}"', how=how), label
        if kind == "list" and doctype:
            if tools._blocked(doctype) or not frappe.has_permission(doctype, "read"):
                return "", ""
            meta = frappe.get_meta(doctype)
            flt_list = []
            for f in (c.get("filters") or [])[:10]:
                if isinstance(f, list) and len(f) >= 4 and (meta.has_field(f[1]) or f[1] in ("name", "docstatus", "owner")) \
                        and not tools._sensitive(cstr(f[1])):
                    flt_list.append([cstr(f[1]), cstr(f[2]), f[3]])
            what = f"the {doctype} list" + (f" with filters {json.dumps(flt_list, default=str)}" if flt_list else "")
            how = (f'"yeh list / in mein / inme / these" = {doctype} records with these filters: use query_records '
                   f"or aggregate with them.")
            return CONTEXT_RULE.format(what=what, how=how), f"{doctype} list"
        if kind == "report" and c.get("report"):
            report = cstr(c.get("report")).strip()[:140]
            if not frappe.db.exists("Report", report) or not tools._report_permitted(report):
                return "", ""
            raw = c.get("filters") if isinstance(c.get("filters"), dict) else {}
            filters = {k: v for k, v in raw.items() if v not in (None, "", []) and not tools._sensitive(cstr(k))}
            how = (f'"is report" = run_report(report_name="{report}") with these filters '
                   f"{json.dumps(filters, default=str)[:800]} (change them if the user asks).")
            return CONTEXT_RULE.format(what=f'the report "{report}"', how=how), report
    except Exception:
        return "", ""
    return "", ""


ZERO_ANSWER = re.compile(r"(\b0\b|\bkoi\b[^.\n]{0,40}\b(nahi|nahin|nhi|ni)\b|\bno\b|\bnone\b|\bnot found\b)", re.I)


def pick_datasets(answer, datasets):
    """Only the lists that belong to the answer: no repeats, and no list of 16 rows under an answer of 0."""
    out, seen = [], set()
    for d in datasets or []:
        key = (cstr(d.get("title")), d.get("total"), len(d.get("rows") or []))
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    if not out:
        return out
    nums = set()
    for m in re.findall(r"\d[\d,]*", cstr(answer)):
        try:
            nums.add(int(m.replace(",", "")))
        except ValueError:
            pass
    named = [d for d in out if int(d.get("total") or len(d.get("rows") or [])) in nums]
    if named:
        return named
    if ZERO_ANSWER.search(cstr(answer)):
        return []  # the answer is "none / 0": a list of other records would only confuse
    return out


LIST_Q = re.compile(r"\b(list|lists|kon kon|kaun kaun|names?|naam|sab ke|show me|dikhao|table)\b", re.I)


def _with_table(question, answer, datasets):
    """A list was asked but the answer has no table: add the first rows of the list (the full list stays under
    View all / Excel)."""
    text = cstr(answer)
    if not LIST_Q.search(cstr(question)) or "|" in text or not datasets:
        return answer
    ds = next((d for d in datasets if len(d.get("rows") or []) >= 1 and d.get("columns")), None)
    if not ds:
        return answer
    cols = ds["columns"][:5]
    lines = ["| " + " | ".join(cstr(c) for c in cols) + " |", "|" + "---|" * len(cols)]
    for row in ds["rows"][:15]:
        lines.append("| " + " | ".join(cstr(v if v is not None else "").replace("|", "/").replace("\n", " ")[:60]
                                       for v in row[:5]) + " |")
    return text.rstrip() + "\n\n" + "\n".join(lines)


def _user_text(question, history):
    """Everything the user really typed in this chat (used to check e-mail addresses: an address that only
    appears inside ERP data can never be used to send company data out)."""
    parts = [cstr(question)]
    try:
        hist = json.loads(history) if isinstance(history, str) else (history or [])
        parts += [cstr(h.get("content")) for h in hist if isinstance(h, dict) and h.get("role") == "user"]
    except Exception:
        pass
    return "\n".join(parts)[:20000].lower()


def _when_busy(question, result, calls):
    """Every AI model is busy (free limit): answer common questions straight from the ERP, otherwise save the
    question and answer it by itself in a few minutes (it arrives in the chat). Never a dead end."""
    from ats_assistant.assistant import offline

    roman = text_lang(question) != "en"
    frappe.local.ats_ai_datasets = []
    try:
        quick = offline.answer(question)
    except Exception:
        quick = None
    if quick:
        calls.append({"tool": "offline_answer", "args": {}, "error": ""})
        if _is_chat(question) or offline.GREET.match(cstr(question)):   # a greeting needs no note
            return {"answer": quick, "tools": ["offline_answer"], "provider": "ERP (no AI)"}
        note = ("_(AI abhi busy hai, is liye ye jawab seedha ERP se diya gaya hai.)_" if roman else
                "_(The AI is busy, so this answer comes straight from the ERP.)_")
        return {"answer": quick + "\n\n" + note, "tools": ["offline_answer"], "provider": "ERP (no AI)"}
    minutes = offline.defer(question)
    if minutes:
        calls.append({"tool": "deferred", "args": {"minutes": minutes}, "error": ""})
        msg = (f"AI abhi busy hai (free limit). Aap ka sawal mehfooz kar liya hai: jawab takreeban {minutes} minute "
               "mein khud isi chat mein aa jayega (popup + bell). Dobara bhejne ki zaroorat nahi."
               if roman else
               f"The AI is busy right now (free limit). Your question is saved: the answer will arrive in this chat "
               f"by itself in about {minutes} minutes (popup + bell). No need to send it again.")
        return dict(result, answer=msg, deferred=1)
    return result


@frappe.whitelist()
def ask(question: str, history: str | None = None, voice: str | int | None = None, rid: str | None = None,
        context: str | None = None):
    _allowed()
    question = cstr(question).strip()[:2000]
    if not question:
        frappe.throw("Please type a question.")
    _rate_limit()

    started = time.time()
    calls = []
    frappe.local.ats_ai_datasets = []
    frappe.local.ats_ai_actions = []
    frappe.local.ats_ai_links = {}
    frappe.local.ats_ai_user_text = _user_text(question, history)
    page_rule, page_label = _page_context(context)
    result = _answer(question, history, calls, cstr(rid)[:40], page_rule)
    if result.get("error") and result.get("busy"):
        result = _when_busy(question, result, calls)
    if not result.get("error"):
        acts = getattr(frappe.local, "ats_ai_actions", None) or []
        if acts:
            result["action"] = acts[-1]   # the chat shows "Haan, karo" / "Cancel" buttons for it
            result["datasets"] = [d for d in frappe.local.ats_ai_datasets if "preview" in cstr(d.get("title"))][-1:]
        else:
            result["datasets"] = pick_datasets(result.get("answer"), frappe.local.ats_ai_datasets)
            result["answer"] = _with_table(question, result.get("answer"), result["datasets"])
    log_id = audit.log(question=(f"[{page_label}] " if page_label else "") + question, answer=result.get("answer"),
                       calls=calls, provider=result.get("provider"), started=started, voice=voice,
                       error=result.get("error_text"))
    if log_id:
        result["log"] = log_id
    result.pop("error_text", None)
    result.pop("busy", None)
    return result


TOOL_LABELS = {
    "search_records": "Searching records", "employee_stats": "Counting employees",
    "attendance_summary": "Checking attendance", "leave_balance": "Checking leave balance",
    "missing_checkout": "Checking missing check-outs",
    "manage_automation": "Setting up the automation",
    "payroll_baseline": "Reading current salary numbers", "calculate": "Calculating the scenario",
    "remember_term": "Saving the company word", "sales_baseline": "Reading sales", "stock_balance": "Checking stock",
    "query_records": "Reading records", "aggregate": "Calculating totals", "get_document": "Opening the record",
    "list_reports": "Looking for a report", "describe_report": "Reading report filters", "run_report": "Running the report",
    "run_sql": "Querying the database", "web_lookup": "Searching Wikipedia", "list_doctypes": "Looking up tables",
    "describe_doctype": "Reading fields", "system_info": "Reading system info", "list_tools": "Finding the tools",
    "plan_remove_duplicate_attendance": "Finding duplicate attendance", "plan_mark_attendance": "Preparing attendance",
    "plan_cancel_records": "Preparing the list", "plan_update_field": "Preparing the change",
}


def _progress(rid, text):
    """Live status in the chat bubble (needs the realtime / socket.io service; silently skipped otherwise)."""
    if not rid:
        return
    try:
        frappe.publish_realtime("ats_ai_progress", {"rid": rid, "text": text}, user=frappe.session.user)
    except Exception:
        pass


URDU_SCRIPT = re.compile(r"[\u0600-\u06FF]")
# a day's attendance (present / absent / late, department-wise, chart): only attendance_summary counts machine
# punches + attendance + leave the right way; the Attendance table alone is not marked yet for today
ATT_Q = re.compile(r"\b(attendance|attendence|atendance|hazri|haazri|hazir|haazir|present|absent|ghair[ -]?hazir|late)\b",
                   re.I)
ATT_TOOLS = ("attendance_summary", "overview", "missing_checkout", "plan_mark_attendance",
             "plan_remove_duplicate_attendance")
# "punched (check-in / check-out) but marked Absent": a fixed list from attendance_summary
ABSENT_PUNCH_Q = re.compile(r"(?=.*\b(absent|ghair[ -]?hazir)\b)(?=.*(check[ -]?in|check[ -]?out|checkin|checkout|punch|"
                            r"\bin\b.{0,12}\bout\b|in/out|machine))", re.I | re.S)
# "11 allocated, 10 encashed, where did 1 go" / leave balance of one employee: always leave_balance
LEAVE_FLOW_Q = re.compile(r"(?=.*\b(allocat\w*|leaves?|chhutti\w*|chutti\w*)\b)(?=.*(kahan|kahn|kidhar|where|gayi|gyi|"
                          r"bach\w*|baqi|baki|remaining|balance|encash\w*|used|istemal|consume))", re.I | re.S)
WEB_Q = re.compile(r"\b(president|prime minister|wazir[ -]?e[ -]?azam|governor|chief minister|ceo of|capital of|"
                   r"population|who is|kon hai|kaun hai|kaun tha|kon tha)\b", re.I)
WHAT_IF = re.compile(r"\b(agar|agr|what if|whatif|if we|suppose|farz)\b", re.I)
NUM_BIG = re.compile(r"\d[\d,]{3,}")


def prose_has_urdu(text):
    """Urdu script in the sentences (not inside tables: those can be real data such as Urdu defect notes)."""
    lines = [ln for ln in cstr(text).splitlines() if not ln.strip().startswith("|")]
    prose = re.sub(r"\[[^\]]*\]\([^)]*\)", "", "\n".join(lines))
    return len(URDU_SCRIPT.findall(prose)) >= 8


DEVANAGARI = re.compile(r"[\u0900-\u097F]")
ROMAN_WORDS = set("""hai hain hy hn ha kya kia kitne kitna kitni kon kaun ka ki ke ko se mein mn nahi nhi ni
nai aur ya ye yeh wo woh tha thi thay gaya gya gyi kar kr karo kro karein krein krna karna batao btao bataein btain
aaj kal parson hafte mahine wala wali waly sab saare sary koi kuch kab kahan kese kaise mujhe hum hamare humare meri
mera apna apni raha rha rahe rhy chahiye dein dena lena hoga hogi hua hui huay liye lye bhi bhai agar agr jab tak abhi
log logon dein dena dikhao dikha wale wali walay sirf chahiye chaiye bhejo bhej hon ho jo""".split())
# words that only Roman Urdu uses (English never does): one of them in a short question is enough
ROMAN_ONLY = ROMAN_WORDS - {"do", "main", "log", "ho", "jo", "ya", "bhai"}


def _words(text):
    lines = [ln for ln in cstr(text).splitlines() if not ln.strip().startswith("|")]
    prose = re.sub(r"\[[^\]]*\]\([^)]*\)", "", "\n".join(lines))
    return re.findall(r"[A-Za-z']+", prose.lower())


def _linkify(text):
    """Names of the ERP tools found in this answer become links that open them in the desk (the chat window
    opens /app links in place). Only names a tool returned (list_tools) are linked, each where it is not a link yet."""
    links = getattr(frappe.local, "ats_ai_links", None) or {}
    text = cstr(text)
    for name in sorted(links, key=len, reverse=True):
        url = links[name]
        if not name or not url or name not in text:
            continue
        pat = re.compile(r"(?<![\[\w/-])" + re.escape(name) + r"(?![\w]|\]\(|\s+Item\b)", re.I)
        text = pat.sub(lambda m: f"[{m.group(0)}]({url})", text)
    return text


def _no_internals(question, text):
    """The assistant's own function names (query_records, aggregate ...) never reach the user: an answer that lists
    them (e.g. 'which tools are in the system') is replaced with what the assistant can do, in plain words."""
    names = [n for n in tools.FUNCTIONS if len(n) > 6 and "_" in n]
    hits = sum(1 for n in names if n in cstr(text))
    if hits < 2:
        return text
    said = cstr(getattr(frappe.local, "ats_ai_user_text", None) or "") + " " + cstr(question)
    if text_lang(said) != "en":
        return ("Aap \"tools\" se kya poochh rahe hain?\n\n"
                "- **ERP ke tools / screens** (jaise Attendance Checking Tool, Leave Marking Tool): poochhein "
                "\"ERP mein konse tools hain\".\n"
                "- **Company ka saamaan** (Items, Assets, machines): naam ya group batayein.\n"
                "- **Main kya kar sakta hun:** attendance aur late, leaves aur encashment, salary, gratuity, work "
                "orders aur work permits, vehicle repairs, reports chalana, Excel nikalna, aur reminders ya daily "
                "email set karna.")
    return ("What do you mean by \"tools\"?\n\n"
            "- **The ERP's tools / screens** (e.g. Attendance Checking Tool, Leave Marking Tool): ask \"which tools "
            "are in the ERP\".\n"
            "- **The company's equipment** (Items, Assets, machines): tell me the name or group.\n"
            "- **What I can do:** attendance and late arrivals, leaves and encashment, salary, gratuity, work orders "
            "and work permits, vehicle repairs, running reports, Excel exports, and reminders or daily emails.")


def text_lang(text):
    """'urdu' (Urdu script) / 'roman' (Roman Urdu) / 'en' (English) / 'hindi' (Devanagari)."""
    raw = cstr(text)
    if len(DEVANAGARI.findall(raw)) >= 4:
        return "hindi"
    if prose_has_urdu(raw) or (len(raw) < 80 and len(URDU_SCRIPT.findall(raw)) >= 3):
        return "urdu"
    words = _words(raw)
    hits = sum(1 for w in words if w in ROMAN_WORDS)
    if hits >= 2 or (words and hits / len(words) >= 0.2):
        return "roman"
    if words and len(words) <= 10 and any(w in ROMAN_ONLY for w in words):
        return "roman"
    return "en"


LANG_NAMES = {"roman": "Roman Urdu (Urdu in English letters, e.g. 'Aaj 37 log present hain')",
              "en": "English", "urdu": "Urdu script", "hindi": "Roman Urdu (Urdu in English letters)"}

REWRITE = {
    "roman": "Re-write the text in Roman Urdu (Urdu written in English letters, like Pakistanis type on WhatsApp). "
             "ERP words (work order, department, salary, present, late) may stay English. ",
    "en": "Re-write the text in simple English. ",
    "urdu": "Re-write the text in Urdu script. ",
}


def _same_script(question, answer):
    """The answer must be in the language of the question (Roman Urdu / English / Urdu script), never Hindi."""
    want = text_lang(question)
    if want == "hindi":
        want = "roman"
    have = text_lang(answer)
    if have == want or len(_words(answer)) < 4 and have != "hindi" and have != "urdu":
        return answer
    if want == "urdu" and have != "hindi":
        return answer  # an Urdu-script question may get some English / Roman words, that is fine
    for fast in (True, False):  # the fast model first; if it is busy (free limit), the main one
        try:
            reply = llm.chat(REWRITE[want] + "Keep the meaning, numbers, markdown tables and links exactly. "
                             "Return only the re-written text.",
                             [{"role": "user", "content": cstr(answer)[:4000]}], [], fast=fast)
            out = cstr(reply.get("text")).strip()
            got = text_lang(out) if out else ""
            if got == want or (want == "roman" and got != "hindi" and
                               any(w in ROMAN_WORDS for w in _words(out))):
                return out
        except Exception:
            continue
    return answer


TECH_PAREN = re.compile(r"\s*\([^()]*\b(?:docstatus|DocType|doctype|filters?)\b[^()]*\)", re.I)
TECH_WORDS = re.compile(r"\bdocstatus\s*(?:!=|≠|<>|=|==|is not|not)?\s*\d?\b|\(truncated\)", re.I)


def _plain(text):
    """Last guard for 'no technical words': '(docstatus ≠ 2)', '(truncated)' etc. never reach the user."""
    text = TECH_PAREN.sub("", cstr(text))
    text = TECH_WORDS.sub("", text)
    return re.sub(r"[ \t]+([:.,;])", r"\1", re.sub(r"[ \t]{2,}", " ", text)).strip()


def _final_answer(system, question, messages):
    """Too many rounds: one last call WITHOUT tools, with the collected data as plain text."""
    data = []
    for m in messages:
        if m.get("role") == "tool":
            data.append(f"[{m.get('name')}] " + cstr(m.get("content"))[:1500])
    if not data:
        return ""
    content = (question + "\n\nData already collected from the ERP:\n" + "\n".join(data[-6:])[:7000] +
               "\n\nAnswer my question now from this data only (no more tools). If the data says not found / 0, say so.")
    try:
        reply = llm.chat(system, [{"role": "user", "content": content}], [])
        return cstr(reply.get("text")).strip()
    except Exception:
        return ""


def _answer(question, history, calls, rid=None, page_rule=""):
    frappe.local.ats_ai_rid = rid
    past = _history(history)
    messages = past + [{"role": "user", "content": question}]
    chat_only = _is_chat(question)
    groups = _groups(question, past, page_rule)
    extra = ""
    if not chat_only:
        # 1) a quick model writes the message as one clear request (follow-ups, dates, spelling) + its topics
        _progress(rid, "Understanding the question")
        und = understand.understand(question, past, page_rule)
        if und:
            if und["topics"]:
                keyword_fallback = groups == {"reports", "attendance", "wo"}
                groups = set(und["topics"]) | (set() if keyword_fallback else groups)
            chat_only = und["small_talk"] and not und["topics"]
            extra += ("\nThe user's latest message, understood: " + und["request"] +
                      "\n(Use it to know what is asked. Reply in the language of the user's own message.)\n")
        if "action" not in groups and len(groups - {"reports", "sql", "web", "system", "memory", "overview"}) >= 3:
            # many topics in one message: one overview call instead of many tools (fast, few tokens)
            groups = (groups & {"automation"}) | {"overview"}
        # 2) real ERP names / company words the user mentioned
        try:
            hints = understand.erp_hints(question + " " + (und["request"] if und else ""))
        except Exception:
            hints = []
        if hints:
            extra += "Matched in this ERP:\n- " + "\n- ".join(hints) + "\n"
        # 3) questions like this one that people rated 👍 / 👎 before (learning from feedback)
        extra += learning.examples(question + " " + (und["request"] if und else ""))
    want = text_lang(question)
    if not chat_only or want != "en":
        extra += "\nREPLY LANGUAGE: " + LANG_NAMES.get(want, "the user's language") + \
                 " (the language of the user's own message). Write every sentence in it, also when the request " \
                 "above is written in English.\n"
    att_question = (not chat_only and bool(ATT_Q.search(question)) and "action" not in groups
                    and not re.search(r"\b(salary|salry|tankhwa|payroll|overtime)\b", question, re.I))
    if att_question:
        groups.add("attendance")
        groups.discard("sql")   # run_sql on Attendance gives wrong counts for a day's attendance
    absent_punch = att_question and bool(ABSENT_PUNCH_Q.search(question))
    # only for ONE employee: an employee id in the question, or an employee / leave document open on the page
    if re.search(r"\btools?\b", question, re.I):
        groups.add("tools")
    leave_flow = bool(LEAVE_FLOW_Q.search(question)) and not absent_punch and bool(
        re.search(r"\b\d{3,6}\b", question) or "Its employee ID is" in cstr(page_rule))
    if leave_flow:
        groups.add("leave")
        extra += ("\nTHIS QUESTION is about one employee's leaves: call leave_balance(employee) and answer from its "
                  "allocated, taken (with taken_list dates), encashed (with status) and left_after_taken_and_encashed. "
                  "Do not guess 'unused' or 'expired'.\n")
    if absent_punch:
        extra += ("\nTHIS QUESTION asks for employees whose attendance is Absent although they punched: call "
                  "attendance_summary with the date asked and show = \"absent_with_punch\", then list "
                  "absent_with_punch_list (employee, name, check_in, check_out, note) and say the total "
                  "(marked_absent_with_punch). Never use the Attendance in_time / out_time fields for this.\n")
    system = _system_prompt(groups) + page_rule + extra
    schemas = [] if chat_only else \
        tools.get_schemas(CORE_TOOLS + [t for g in groups for t in GROUP_TOOLS.get(g, [])])
    used = []
    provider = ""
    started = time.time()
    checked = False
    asked_calc = False
    asked_web = False
    asked_att = False
    asked_abs_punch = False
    asked_leave = False
    nudged = False
    seen = {}
    try:
        for _step in range(MAX_STEPS):
            if _step >= NUDGE_STEP and not nudged and used:
                nudged = True
                messages.append({"role": "user", "content": (
                    "You have enough data now. Do not call more tools: give the final answer from the results above, "
                    "in the same language as my question. If something was not found or is 0, say so.")})
            if time.time() - started > MAX_SECONDS:
                return {"answer": "The AI service is busy right now (free limit). Please try again in a minute.",
                        "tools": used, "provider": provider, "error": 1, "error_text": "Time limit reached",
                        "busy": True}
            _progress(rid, "Thinking")
            reply = llm.chat(system, messages, schemas)
            provider = (reply.get("provider", "") + " / " + reply.get("model", "")) if reply.get("provider") else provider
            if not reply["tool_calls"]:
                text = reply["text"] or "Sorry, I could not find an answer."
                # what-if answers must be worked out with the calculator (exact), not by the AI itself
                if WHAT_IF.search(question) and "calculate" not in used and not asked_calc and \
                        any(s.get("name") == "calculate" for s in schemas) and re.search(r"\d", text) and \
                        time.time() - started < MAX_SECONDS - 15:
                    asked_calc = True
                    calls.append({"tool": "calc_check", "args": {}, "error": ""})
                    messages.append({"role": "assistant", "content": text})
                    messages.append({"role": "user", "content": (
                        "CHECK before I see it: work out the scenario numbers with the calculate tool (current "
                        "values from the tool results as variables), then give the final answer with the table "
                        "| Item | Current | Scenario | Difference (%) |, in the same language as my question.")})
                    continue
                # a leave question about an employee must come from leave_balance (taken + encashed + left)
                if leave_flow and not asked_leave and "leave_balance" not in used and \
                        time.time() - started < MAX_SECONDS - 15:
                    asked_leave = True
                    calls.append({"tool": "leave_check", "args": {}, "error": ""})
                    messages.append({"role": "assistant", "content": text})
                    messages.append({"role": "user", "content": (
                        "CHECK before I see it: call leave_balance for the employee I asked about and answer from "
                        "allocated, taken (dates), encashed (Draft / Submitted) and left_after_taken_and_encashed, "
                        "in the same language as my question.")})
                    continue
                # "punched but Absent" must come from attendance_summary(show = absent_with_punch)
                if absent_punch and not asked_abs_punch and not any(
                        c.get("tool") == "attendance_summary" and (c.get("args") or {}).get("show") == "absent_with_punch"
                        for c in calls) and time.time() - started < MAX_SECONDS - 15:
                    asked_abs_punch = True
                    calls.append({"tool": "absent_punch_check", "args": {}, "error": ""})
                    messages.append({"role": "assistant", "content": text})
                    messages.append({"role": "user", "content": (
                        "CHECK before I see it: call attendance_summary with the date I asked about and show = "
                        "\"absent_with_punch\" (attendance Absent although the machine has punches; the night "
                        "shift check-out is the next morning), then answer from absent_with_punch_list as a "
                        "markdown table with the total, in the same language as my question.")})
                    continue
                # attendance counts must come from attendance_summary (punches + attendance + leave)
                if att_question and not asked_att and not any(t in used for t in ATT_TOOLS) and \
                        any(s.get("name") == "attendance_summary" for s in schemas) and \
                        time.time() - started < MAX_SECONDS - 15:
                    asked_att = True
                    calls.append({"tool": "attendance_check", "args": {}, "error": ""})
                    messages.append({"role": "assistant", "content": text})
                    messages.append({"role": "user", "content": (
                        "CHECK before I see it: attendance (present / absent / late / on leave, department-wise, "
                        "charts) must come from the attendance_summary tool (it counts machine punches, attendance "
                        "and approved leave). Call attendance_summary now (with the date I asked about), then give "
                        "the final answer from it, as a markdown table for a chart, in the same language as my "
                        "question.")})
                    continue
                # world facts must come from web_lookup (the AI's own memory is old)
                if WEB_Q.search(question) and "web_lookup" not in used and not asked_web and \
                        any(sch.get("name") == "web_lookup" or (sch.get("function") or {}).get("name") == "web_lookup"
                            for sch in schemas) and time.time() - started < MAX_SECONDS - 15:
                    asked_web = True
                    calls.append({"tool": "web_check", "args": {}, "error": ""})
                    messages.append({"role": "assistant", "content": text})
                    messages.append({"role": "user", "content": (
                        "CHECK before I see it: if this is a world fact (a person, an office holder, a country), "
                        "call web_lookup to confirm it (your memory may be out of date), then give the final answer "
                        "in the same language as my question. If it is about this company, keep your answer.")})
                    continue
                # 3) every big number must come from the data: otherwise ask the AI to check once more
                if calls and not checked and time.time() - started < MAX_SECONDS - 15:
                    checked = True
                    bad = understand.unknown_numbers(text, messages, question)
                    if bad:
                        calls.append({"tool": "number_check", "args": {"not_in_data": bad}, "error": ""})
                        _progress(rid, "Double-checking the numbers")
                        messages.append({"role": "assistant", "content": text})
                        messages.append({"role": "user", "content": (
                            "CHECK before I see it: these numbers in your answer are not in any tool result: "
                            + ", ".join(bad) + ". Get them with a tool (aggregate / calculate / query) or remove them. "
                            "Then give the corrected final answer only, in the same language as my question.")})
                        continue
                text = _with_table(question, _plain(_same_script(question, text)),
                                   pick_datasets(text, getattr(frappe.local, "ats_ai_datasets", None) or []))
                return {"answer": _linkify(_no_internals(question, text)), "tools": used, "provider": provider}
            messages.append({"role": "assistant", "content": reply["text"], "tool_calls": reply["tool_calls"]})
            for tc in reply["tool_calls"]:
                used.append(tc["name"])
                label = TOOL_LABELS.get(tc["name"], "Working")
                detail = (tc["args"] or {}).get("doctype") or (tc["args"] or {}).get("report_name") \
                    or (tc["args"] or {}).get("department") or ""
                _progress(rid, f"{label} {detail}".strip())
                key = tc["name"] + json.dumps(tc["args"] or {}, sort_keys=True, default=str)
                if key in seen:
                    seen[key] += 1
                    output = json.dumps({"note": "You already called this tool with the same arguments and the "
                                         "result is above. Do not call it again: answer now from that result."})
                elif absent_punch and tc["name"] in ("query_records", "aggregate", "search_records") and \
                        cstr((tc["args"] or {}).get("doctype")) in ("Attendance", "Employee Checkin"):
                    # the Attendance in_time / out_time fields give a wrong list for this question
                    done = any(c.get("tool") == "attendance_summary" and not c.get("error")
                               and (c.get("args") or {}).get("show") == "absent_with_punch" for c in calls)
                    output = json.dumps({"note": (
                        "Not needed: the answer is the absent_with_punch_list from attendance_summary above "
                        "(FINAL). Answer now from that list, as a markdown table with check_in, check_out and note."
                        if done else
                        "Do not read Attendance / Employee Checkin for this question: call attendance_summary with "
                        "the date and show = \"absent_with_punch\" instead.")})
                else:
                    seen[key] = 1
                    output = tools.run_tool(tc["name"], tc["args"])
                calls.append({"tool": tc["name"], "args": tc["args"],
                              "error": output[:300] if output.startswith('{"error"') else ""})
                messages.append({"role": "tool", "tool_call_id": tc["id"], "name": tc["name"], "content": output})
        final = _final_answer(system, question, messages)
        if final:
            return {"answer": _linkify(_no_internals(question, _plain(_same_script(question, final)))), "tools": used,
                    "provider": provider}
        return {"answer": "This took too many steps. Please ask the question in a simpler way.",
                "tools": used, "provider": provider, "error_text": "Too many steps"}
    except llm.LLMError as e:
        frappe.log_error(title="ATS Assistant", message=cstr(e))
        busy = any(w in cstr(e) for w in ("429", "Rate limit", "quota", "too long", "busy", "per day"))
        roman = text_lang(question) != "en"
        if busy:
            msg = ("AI abhi busy hai (free limit poori hai). Thodi der baad dobara poochhein - sawal mehfooz hai, "
                   "bas dobara bhej dein." if roman else
                   "The AI is busy right now (free limit reached). Please ask again in a little while.")
        else:
            msg = ("AI service se jawab nahi aaya. Admin ko batayein (ATS AI Log mein wajah likhi hai)." if roman else
                   "The AI service did not answer. Please tell the admin (the reason is in ATS AI Log).")
        return {"answer": msg, "tools": used, "error": 1, "provider": provider, "error_text": cstr(e), "busy": busy}


@frappe.whitelist()
def status():
    """Quick check from the browser console: frappe.call('ats_assistant.assistant.api.status')"""
    _allowed()
    try:
        p = llm.profiles()
        return {"ok": 1, "providers": [{"provider": x.provider, "model": x.model} for x in p]}
    except llm.LLMError as e:
        return {"ok": 0, "error": cstr(e)}


@frappe.whitelist()
def export_table(data: str, title: str | None = None):
    """A table from the chat (JSON list of rows, first row = headings) -> Excel file download."""
    _allowed()
    try:
        rows = json.loads(data or "[]")
    except Exception:
        frappe.throw("Invalid table data.")
    if not isinstance(rows, list) or not rows:
        frappe.throw("The table is empty.")

    def cell(v):
        text = cstr(v).strip()
        num = text.replace(",", "")
        try:
            return int(num) if num.lstrip("-").isdigit() else float(num) if num.count(".") == 1 and \
                num.replace(".", "", 1).lstrip("-").isdigit() else text
        except Exception:
            return text

    rows = [[cell(v) for v in (r if isinstance(r, list) else [r])][:60] for r in rows[:tools.FULL_LIMIT + 1]]
    from frappe.utils.xlsxutils import make_xlsx

    sheet = (cstr(title) or "ATS Assistant")[:30]
    xlsx = make_xlsx(rows, sheet)
    frappe.response["filename"] = frappe.scrub(sheet) + ".xlsx"
    frappe.response["filecontent"] = xlsx.getvalue()
    frappe.response["type"] = "binary"


@frappe.whitelist()
def get_dataset(id: str):
    """Complete list behind an answer, for the chat's View all window."""
    _allowed()
    data = tools.get_dataset(id)
    if not data:
        frappe.throw("This list is no longer available (lists are kept for 24 hours). Please ask again.")
    return {k: data.get(k) for k in ("title", "columns", "rows", "total", "doctype", "link_col")}


@frappe.whitelist()
def export_dataset(id: str, title: str | None = None):
    """Complete list behind an answer -> Excel (all rows, not only those shown in the chat)."""
    _allowed()
    data = tools.get_dataset(id)
    if not data:
        frappe.throw("This list is no longer available (lists are kept for 24 hours). Please ask again.")
    return export_table(json.dumps([data["columns"]] + data["rows"], default=str), title or data.get("title"))


@frappe.whitelist(methods=["POST"])
def run_action(id: str):
    """Only the chat's "Haan, karo" button calls this - the AI cannot. Does the previewed change + report."""
    _allowed()
    from ats_assistant.assistant import actions

    return actions.run(id)


@frappe.whitelist(methods=["POST"])
def cancel_action(id: str):
    _allowed()
    from ats_assistant.assistant import actions

    return actions.cancel(id)


@frappe.whitelist()
def feedback(log: str, value: str, note: str | None = None):
    """👍 / 👎 on an answer (saved in the ATS AI Log, only for the user's own questions)."""
    _allowed()
    value = "Good" if cstr(value).lower() in ("good", "1", "up", "yes") else "Bad"
    if not frappe.db.exists("ATS AI Log", log) or frappe.db.get_value("ATS AI Log", log, "user") != frappe.session.user:
        frappe.throw("Answer not found.")
    meta = frappe.get_meta("ATS AI Log")
    values = {}
    if meta.has_field("feedback"):
        values["feedback"] = value
    if meta.has_field("feedback_note"):
        values["feedback_note"] = cstr(note)[:1000]
    if values:
        frappe.db.set_value("ATS AI Log", log, values, update_modified=False)
        learning.forget_cache()
    return {"ok": 1}
