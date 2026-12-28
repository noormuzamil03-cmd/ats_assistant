"""Changes made from the chat - always in two steps, System Manager only.

1. plan_*()      called by the AI. Works out EXACTLY which records will change and returns a preview.
                 Nothing in the ERP changes. The plan is kept on the server for 15 minutes.
2. run_action()  called ONLY by the user's "Haan, karo" button in the chat (never by the AI).
                 Does the work record by record (each one saved on its own), skips records that changed
                 after the preview, and returns a report: what was cancelled / deleted / created / updated,
                 what failed and why. The report is saved in ATS AI Log.

"Remove" = Cancel for submitted records (they stay in the ERP as Cancelled) and Delete for drafts
(a deleted draft can be restored from "Deleted Document").

site_config:
    ats_ai_action_roles : roles that may change data from the chat (default ["System Manager"])
"""

import time

import frappe
from frappe.utils import cint, cstr, date_diff, getdate, nowdate

PLAN_MINUTES = 15
MAX_ROWS = 1000
BLOCKED_MODULES = {"Core", "Custom", "Desk", "Email", "Integrations", "Website", "Workflow", "Printing",
                   "Automation", "Social", "Geo", "Contacts"}
BLOCKED_DOCTYPES = {"User", "Role", "DocType", "Employee", "Company", "ATS AI Automation", "ATS AI Log",
                    "ATS AI Glossary", "Salary Structure", "Salary Structure Assignment", "Bank Account"}
NO_UPDATE_TYPES = {"Table", "Table MultiSelect", "Password", "Attach", "Attach Image", "Code", "HTML",
                   "Button", "Signature", "Geolocation", "JSON"}
OP_LABEL = {"cancel": "Cancel", "delete": "Delete (draft)", "create": "Create", "update": "Update", "keep": "Rakha (keep)"}


class ActionError(Exception):
    pass


def _tool_error(msg):
    from ats_assistant.assistant.tools import ToolError
    return ToolError(msg)


def allowed():
    roles = frappe.conf.get("ats_ai_action_roles") or ["System Manager"]
    return frappe.session.user == "Administrator" or bool(set(roles) & set(frappe.get_roles()))


def _need_allowed():
    if not allowed():
        raise _tool_error("Only a System Manager can change data from the chat. Tell the user to do it in the ERP "
                          "or ask the admin.")


def _check_doctype(doctype):
    doctype = cstr(doctype).strip()
    if not doctype or not frappe.db.exists("DocType", doctype):
        raise _tool_error(f"DocType '{doctype}' does not exist. Use list_doctypes to find the right one.")
    meta = frappe.get_meta(doctype)
    if doctype in BLOCKED_DOCTYPES or meta.module in BLOCKED_MODULES or meta.istable or meta.issingle:
        raise _tool_error(f"'{doctype}' cannot be changed from the chat (system / master data). Do it in the ERP.")
    return meta


def _save_plan(kind, title, rows, preview_cols, extra=None):
    """Keep the plan on the server; register it so the chat shows the confirm button."""
    work = [r for r in rows if r.get("op") not in (None, "keep", "skip")]
    if not work:
        return None
    plan_id = frappe.generate_hash(length=14)
    plan = {"id": plan_id, "user": frappe.session.user, "kind": kind, "title": cstr(title)[:140],
            "rows": rows, "created": time.time(), "cols": preview_cols, "extra": extra or {}}
    frappe.cache().set_value(f"ats_ai_action:{plan_id}", plan, expires_in_sec=PLAN_MINUTES * 60)
    counts = {}
    for r in work:
        counts[r["op"]] = counts.get(r["op"], 0) + 1
    summary = {"id": plan_id, "title": plan["title"], "count": len(work),
               "ops": {OP_LABEL.get(k, k): v for k, v in counts.items()}, "minutes": PLAN_MINUTES}
    store = getattr(frappe.local, "ats_ai_actions", None)
    if store is not None:
        store.append(summary)
    return summary


def _preview(kind_title, rows, cols, summary, skipped_note=""):
    """What the AI gets back (it shows this to the user)."""
    from ats_assistant.assistant.tools import offer

    table = [{c: r.get(c) for c in cols} for r in rows]
    offer(kind_title + " - preview", table, columns=cols)
    out = {
        "preview_only": True,
        "nothing_changed_yet": True,
        "title": kind_title,
        "will_change": summary["count"] if summary else 0,
        "by_action": summary["ops"] if summary else {},
        "rows_preview": table[:25],
        "rows_total": len(table),
        "instructions": ("NOTHING has changed yet. Show the counts and a short preview table to the user, then say: "
                         "'Neeche ✅ Haan, karo button dabayein (15 minute tak) - ya Cancel'. Never say it is done.")
        if summary else "Nothing needs to change. Tell the user plainly.",
    }
    if skipped_note:
        out["skipped"] = skipped_note
    return out


def _range(date=None, from_date=None, to_date=None, max_days=62):
    if date:
        from_date = to_date = date
    from_date = getdate(from_date or to_date or nowdate())
    to_date = getdate(to_date or from_date)
    if to_date < from_date:
        from_date, to_date = to_date, from_date
    if date_diff(to_date, from_date) > max_days:
        raise _tool_error(f"Choose at most {max_days} days at once.")
    return from_date, to_date


def _resolve(doctype, value):
    from ats_assistant.assistant.tools import _resolve_names
    names = _resolve_names(doctype, value)
    if not names:
        raise _tool_error(f"No {doctype} matches '{value}'.")
    return names


def _find_employees(values):
    """Employee IDs from IDs or names the user said."""
    out, missing = [], []
    for v in values or []:
        v = cstr(v).strip()
        if not v:
            continue
        if frappe.db.exists("Employee", v):
            out.append(v)
            continue
        hits = frappe.get_all("Employee", filters={"employee_name": ["like", f"%{v}%"], "status": "Active"},
                              pluck="name", limit_page_length=5)
        if len(hits) == 1:
            out.append(hits[0])
        elif hits:
            raise _tool_error(f"'{v}' matches several employees: {', '.join(hits)}. Ask the user which one.")
        else:
            missing.append(v)
    if missing:
        raise _tool_error("Employee not found: " + ", ".join(missing))
    return out


# ---------------------------------------------------------------- 1. duplicate attendance

def plan_remove_duplicate_attendance(date=None, from_date=None, to_date=None, department=None, employee=None):
    _need_allowed()
    a, b = _range(date, from_date, to_date)
    filters = {"docstatus": ["!=", 2], "attendance_date": ["between", [a, b]]}
    if department:
        filters["department"] = ["in", _resolve("Department", department)]
    if employee:
        filters["employee"] = ["in", _find_employees([employee])]
    recs = frappe.get_all("Attendance", filters=filters,
                          fields=["name", "employee", "employee_name", "department", "attendance_date", "status",
                                  "in_time", "out_time", "docstatus", "creation", "modified"],
                          order_by="employee, attendance_date, creation", limit_page_length=0)
    groups = {}
    for r in recs:
        groups.setdefault((r.employee, cstr(r.attendance_date)), []).append(r)
    rows = []
    for (emp, day), items in sorted(groups.items()):
        if len(items) < 2:
            continue

        def score(r):
            punches = (1 if r.in_time else 0) + (1 if r.out_time else 0)
            return (-punches, -cint(r.docstatus), cstr(r.creation))

        items.sort(key=score)
        for i, r in enumerate(items):
            op = "keep" if i == 0 else ("cancel" if r.docstatus == 1 else "delete")
            rows.append({"Employee": r.employee, "Name": r.employee_name, "Date": day, "Record": r.name,
                         "Status": r.status, "In": cstr(r.in_time)[11:16], "Out": cstr(r.out_time)[11:16],
                         "Action": OP_LABEL[op], "op": op, "doctype": "Attendance", "name": r.name,
                         "modified": cstr(r.modified)})
    if len(rows) > MAX_ROWS:
        raise _tool_error(f"Too many duplicates ({len(rows)}). Choose a shorter period or one department.")
    period = f"{a}" if a == b else f"{a} to {b}"
    title = f"Duplicate attendance hatana ({period})"
    summary = _save_plan("dup_attendance", title, rows, ["Employee", "Name", "Date", "Record", "Status", "In", "Out", "Action"])
    out = _preview(title, rows, ["Employee", "Name", "Date", "Record", "Status", "In", "Out", "Action"], summary)
    out["employees_with_duplicates"] = len({(r["Employee"], r["Date"]) for r in rows})
    out["rule"] = ("For each employee and day ONE record is kept: the one with check-in/out; if equal the submitted "
                   "one; if equal the oldest. The others are cancelled (submitted) or deleted (draft).")
    return out


# ---------------------------------------------------------------- 2. mark attendance

STATUSES = ["Present", "Absent", "Half Day", "Work From Home"]


def plan_mark_attendance(date, status="Absent", department=None, employees=None):
    """Attendance for employees who have NO attendance on that day (existing records are never changed)."""
    _need_allowed()
    day = getdate(date or nowdate())
    if day > getdate(nowdate()):
        raise _tool_error("Attendance cannot be marked for a future date.")
    status = cstr(status).strip().title().replace("Wfh", "Work From Home")
    if status not in STATUSES:
        raise _tool_error(f"Status must be one of {', '.join(STATUSES)} (leave needs a Leave Application).")
    filters = {"status": "Active"}
    if department:
        filters["department"] = ["in", _resolve("Department", department)]
    if employees:
        if isinstance(employees, str):
            employees = [x for x in employees.replace(" aur ", ",").split(",")]
        filters["name"] = ["in", _find_employees(employees)]
    emps = frappe.get_all("Employee", filters=filters,
                          fields=["name", "employee_name", "department", "company", "holiday_list",
                                  "date_of_joining", "relieving_date"], limit_page_length=0)
    have = set(frappe.get_all("Attendance", filters={"attendance_date": day, "docstatus": ["!=", 2]},
                              pluck="employee", limit_page_length=0))
    leaves = set(frappe.get_all("Leave Application", filters={"docstatus": 1, "status": "Approved",
                                                              "from_date": ["<=", day], "to_date": [">=", day]},
                                pluck="employee", limit_page_length=0)) if frappe.db.exists("DocType", "Leave Application") else set()
    hol_cache = {}

    def is_holiday(e):
        hl = e.holiday_list or frappe.get_cached_value("Company", e.company, "default_holiday_list")
        if not hl:
            return False
        if hl not in hol_cache:
            hol_cache[hl] = {getdate(d) for d in frappe.get_all("Holiday", filters={"parent": hl}, pluck="holiday_date")}
        return day in hol_cache[hl]

    rows, skipped = [], {"already has attendance": 0, "holiday": 0, "approved leave": 0, "not joined / left": 0}
    for e in emps:
        if e.name in have:
            skipped["already has attendance"] += 1
            continue
        if (e.date_of_joining and getdate(e.date_of_joining) > day) or (e.relieving_date and getdate(e.relieving_date) < day):
            skipped["not joined / left"] += 1
            continue
        if e.name in leaves:
            skipped["approved leave"] += 1
            continue
        if is_holiday(e):
            skipped["holiday"] += 1
            continue
        rows.append({"Employee": e.name, "Name": e.employee_name, "Department": e.department, "Date": str(day),
                     "Action": f"Create {status}", "op": "create", "doctype": "Attendance",
                     "data": {"employee": e.name, "attendance_date": str(day), "status": status, "company": e.company}})
    if len(rows) > MAX_ROWS:
        raise _tool_error(f"Too many employees ({len(rows)}). Choose one department.")
    title = f"Attendance '{status}' lagana ({day})"
    cols = ["Employee", "Name", "Department", "Date", "Action"]
    summary = _save_plan("mark_attendance", title, rows, cols)
    note = ", ".join(f"{k}: {v}" for k, v in skipped.items() if v)
    return _preview(title, rows, cols, summary, skipped_note=(note + " (these are not touched)") if note else "")


# ---------------------------------------------------------------- 3. cancel / delete records

def plan_cancel_records(doctype, names=None, filters=None):
    """Submitted records -> Cancel, drafts -> Delete. Max 200, only records the user may cancel / delete."""
    _need_allowed()
    from ats_assistant.assistant.tools import _filters

    meta = _check_doctype(doctype)
    doctype = meta.name
    if not names and not filters:
        raise _tool_error("Say which records (IDs) or a clear filter. 'All' records are never cancelled at once.")
    if isinstance(names, str):
        names = [x.strip() for x in names.replace(" aur ", ",").split(",") if x.strip()]
    if not names:
        names = frappe.get_list(doctype, filters=_filters(filters), pluck="name", limit_page_length=201)
    if len(names) > 200:
        raise _tool_error("More than 200 records - choose fewer at once.")
    title_field = meta.title_field if meta.title_field and meta.title_field != "name" else None
    rows = []
    for n in names:
        if not frappe.db.exists(doctype, n):
            rows.append({"Record": n, "Title": "", "Now": "not found", "Action": "Skip", "op": "skip",
                         "reason": "not found"})
            continue
        d = frappe.db.get_value(doctype, n, ["name", "docstatus", "modified"] + ([title_field] if title_field else []), as_dict=True)
        if d.docstatus == 2:
            op, now, reason = "skip", "Cancelled", "already cancelled"
        elif d.docstatus == 1:
            ok = meta.is_submittable and frappe.has_permission(doctype, "cancel", n)
            op, now, reason = ("cancel", "Submitted", "") if ok else ("skip", "Submitted", "no cancel permission")
        else:
            ok = frappe.has_permission(doctype, "delete", n)
            op, now, reason = ("delete", "Draft", "") if ok else ("skip", "Draft", "no delete permission")
        rows.append({"Record": n, "Title": cstr(d.get(title_field)) if title_field else "", "Now": now,
                     "Action": OP_LABEL.get(op, "Skip") + (f" ({reason})" if reason else ""), "op": op,
                     "doctype": doctype, "name": n, "modified": cstr(d.modified)})
    title = f"{doctype}: cancel / delete ({len(rows)})"
    cols = ["Record", "Title", "Now", "Action"]
    summary = _save_plan("cancel_records", title, rows, cols)
    return _preview(title, rows, cols, summary)


# ---------------------------------------------------------------- 4. update one field

def plan_update_field(doctype, field, value, names=None, filters=None):
    _need_allowed()
    from ats_assistant.assistant.tools import _filters, _sensitive

    meta = _check_doctype(doctype)
    doctype = meta.name
    df = meta.get_field(cstr(field).strip())
    if not df:
        raise _tool_error(f"'{field}' is not a field of {doctype}. Call describe_doctype('{doctype}').")
    if df.fieldtype in NO_UPDATE_TYPES or df.read_only or df.fetch_from or _sensitive(df.fieldname):
        raise _tool_error(f"Field '{df.label}' cannot be changed from the chat.")
    if df.fieldtype == "Link" and value not in (None, ""):
        if not frappe.db.exists(df.options, value):
            try:
                hit = _resolve(df.options, value)
            except Exception:
                hit = []
            if len(hit) != 1:
                raise _tool_error(f"'{value}' is not a {df.options}." + (f" Did you mean: {', '.join(hit[:5])}?" if hit else ""))
            value = hit[0]
    if df.fieldtype == "Select":
        opts = [o for o in cstr(df.options).split("\n") if o]
        if opts and value not in opts:
            raise _tool_error(f"'{value}' is not allowed for {df.label}. Options: {', '.join(opts)}")
    if df.fieldtype in ("Int", "Check"):
        value = cint(value)
    if isinstance(names, str):
        names = [x.strip() for x in names.replace(" aur ", ",").split(",") if x.strip()]
    if not names and not filters:
        raise _tool_error("Say which records (IDs) or a clear filter.")
    if not names:
        names = frappe.get_list(doctype, filters=_filters(filters), pluck="name", limit_page_length=501)
    if len(names) > 500:
        raise _tool_error("More than 500 records - choose fewer at once.")
    rows = []
    for n in names:
        d = frappe.db.get_value(doctype, n, ["name", "docstatus", "modified", df.fieldname], as_dict=True)
        if not d:
            rows.append({"Record": n, "Now": "", "New": value, "Action": "Skip (not found)", "op": "skip"})
            continue
        op, reason = "update", ""
        if cstr(d.get(df.fieldname)) == cstr(value):
            op, reason = "skip", "already this value"
        elif d.docstatus == 2:
            op, reason = "skip", "cancelled"
        elif d.docstatus == 1 and not df.allow_on_submit:
            op, reason = "skip", "submitted - this field cannot change after submit"
        elif not frappe.has_permission(doctype, "write", n):
            op, reason = "skip", "no write permission"
        rows.append({"Record": n, "Now": cstr(d.get(df.fieldname)), "New": cstr(value),
                     "Action": "Update" if op == "update" else f"Skip ({reason})", "op": op, "doctype": doctype,
                     "name": n, "modified": cstr(d.modified), "field": df.fieldname, "value": value})
    title = f"{doctype}: '{df.label}' = {value} ({len(rows)})"
    cols = ["Record", "Now", "New", "Action"]
    summary = _save_plan("update_field", title, rows, cols)
    return _preview(title, rows, cols, summary)


# ---------------------------------------------------------------- run (only from the confirm button)

def _plan(plan_id):
    plan = frappe.cache().get_value(f"ats_ai_action:{cstr(plan_id)[:20]}")
    if not plan or plan.get("user") != frappe.session.user:
        return None
    return plan


def cancel(plan_id):
    plan = _plan(plan_id)
    if plan:
        frappe.cache().delete_value(f"ats_ai_action:{plan['id']}")
    return {"answer": "Theek hai, kuch nahi badla. (" + (plan["title"] if plan else "plan") + " cancel)"}


def run(plan_id):
    if not allowed():
        frappe.throw("Only a System Manager can change data from the chat.", frappe.PermissionError)
    plan = _plan(plan_id)
    if not plan:
        frappe.throw("Yeh preview purana ho gaya (15 minute) ya pehle hi chal chuka hai. Sawal dobara poochhein.")
    frappe.cache().delete_value(f"ats_ai_action:{plan['id']}")   # one time only
    frappe.local.ats_ai_datasets = []
    started = time.time()
    results = []
    for r in plan["rows"]:
        op = r.get("op")
        if op in (None, "keep", "skip"):
            results.append(dict(r, Result="—" if op == "keep" else "Skip" + (f": {r.get('reason')}" if r.get("reason") else "")))
            continue
        try:
            dt, name = r.get("doctype"), r.get("name")
            if op in ("cancel", "delete", "update"):
                if not frappe.db.exists(dt, name):
                    raise ActionError("record not found any more")
                if cstr(frappe.db.get_value(dt, name, "modified")) != cstr(r.get("modified")):
                    raise ActionError("record changed after the preview - not touched")
            if op == "cancel":
                doc = frappe.get_doc(dt, name)
                if doc.docstatus != 1:
                    raise ActionError("not submitted any more")
                doc.cancel()
                res = "✅ Cancelled"
            elif op == "delete":
                if frappe.db.get_value(dt, name, "docstatus") != 0:
                    raise ActionError("not a draft any more")
                frappe.delete_doc(dt, name)
                res = "✅ Deleted (restore: Deleted Document)"
            elif op == "create":
                data = dict(r["data"])
                if dt == "Attendance" and frappe.db.exists("Attendance", {"employee": data["employee"],
                                                                         "attendance_date": data["attendance_date"],
                                                                         "docstatus": ["!=", 2]}):
                    raise ActionError("attendance already exists now")
                doc = frappe.get_doc(dict(data, doctype=dt)).insert()
                if frappe.get_meta(dt).is_submittable:
                    doc.submit()
                r = dict(r, Record=doc.name, name=doc.name)
                res = "✅ Created " + doc.name
            elif op == "update":
                doc = frappe.get_doc(dt, name)
                doc.set(r["field"], r["value"])
                doc.save()
                res = "✅ Updated"
            else:
                raise ActionError("unknown step")
            frappe.db.commit()
        except Exception as e:
            frappe.db.rollback()
            msg = cstr(e) if isinstance(e, ActionError) else frappe.utils.strip_html(cstr(e))[:160]
            res = "❌ Failed: " + (msg or type(e).__name__)
        results.append(dict(r, Result=res))
    report = _report(plan, results, time.time() - started)
    log_id = None
    try:
        from ats_assistant.assistant import audit
        calls = [{"tool": "run_action:" + plan["kind"], "args": {"plan": plan["id"], "rows": len(plan["rows"])},
                  "error": ""}]
        log_id = audit.log(question="[CHANGE] " + plan["title"], answer=report, calls=calls, started=started)
        frappe.db.commit()
    except Exception:
        pass
    return {"answer": report, "datasets": frappe.local.ats_ai_datasets, "log": log_id}


def _report(plan, results, secs):
    from ats_assistant.assistant.tools import offer

    done = [r for r in results if cstr(r.get("Result")).startswith("✅")]
    failed = [r for r in results if cstr(r.get("Result")).startswith("❌")]
    skipped = [r for r in results if cstr(r.get("Result")).startswith("Skip")]
    kept = [r for r in results if r.get("op") == "keep"]
    by_op = {}
    for r in done:
        by_op[OP_LABEL.get(r["op"], r["op"])] = by_op.get(OP_LABEL.get(r["op"], r["op"]), 0) + 1
    cols = [c for c in plan["cols"] if c != "Action"] + ["Action", "Result"]
    rows = [{c: r.get(c) for c in cols} for r in results]
    offer(plan["title"] + " - report", rows, columns=cols, doctype=None)

    lines = [f"**Report: {plan['title']}**", ""]
    lines.append(f"- ✅ Kamyab: **{len(done)}**" + (" (" + ", ".join(f"{k}: {v}" for k, v in by_op.items()) + ")" if by_op else ""))
    if failed:
        lines.append(f"- ❌ Fail: **{len(failed)}** (wajah table mein)")
    if skipped:
        lines.append(f"- ⏭ Chhoda (skip): **{len(skipped)}**")
    if kept:
        lines.append(f"- 📌 Rakha gaya (asal record): **{len(kept)}**")
    lines.append(f"- ⏱ {secs:.0f} second · {frappe.utils.get_fullname(frappe.session.user)} · "
                 f"{frappe.utils.now_datetime().strftime('%d-%m-%Y %H:%M')}")
    lines.append("")
    show = (failed + done + skipped + kept)[:20]
    head = cols
    lines.append("| " + " | ".join(head) + " |")
    lines.append("|" + "---|" * len(head))
    for r in show:
        cells = []
        for c in head:
            v = cstr(r.get(c)).replace("|", "/")
            if c == "Record" and r.get("doctype") and r.get("name") and not v.startswith("["):
                v = f"[{v}](/app/{frappe.scrub(r['doctype']).replace('_', '-')}/{r.get('name')})"
            cells.append(v)
        lines.append("| " + " | ".join(cells) + " |")
    if len(results) > len(show):
        lines.append("")
        lines.append(f"Poori list ({len(results)} rows) View all / Excel mein hai.")
    if any(r.get("op") == "cancel" for r in done):
        lines.append("")
        lines.append("Cancel kiye gaye records ERP mein 'Cancelled' ki shakal mein mojood hain (mitaye nahi gaye).")
    return "\n".join(lines)
