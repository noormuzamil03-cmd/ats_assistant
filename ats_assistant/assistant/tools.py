"""Read-only data tools for the ATS Assistant.

Every tool runs as the logged-in user, so Frappe's normal permissions
(roles, user permissions, permission_query_conditions) decide what the
assistant can see. Nothing here writes to the database.
"""

import json
from datetime import timedelta
import os
import re

import frappe
from frappe.utils import add_days, cint, cstr, flt, get_datetime, getdate, nowdate

MAX_ROWS = 100         # rows sent back to the AI per call
MAX_SCAN = 100000      # rows scanned for counts / sums
MAX_RESULT_CHARS = 4000
FULL_LIMIT = 20000     # rows kept for the chat's "View all" / Excel buttons (never sent to the AI)
CHAT_ROWS = 500        # rows sent to the browser with the answer; the rest is loaded on "View all" / Excel
DATASET_HOURS = 24     # how long the complete list stays available for View all / Excel
MAX_CELLS = 300000     # a kept list is cut to this many cells (rows x columns) so the ERP cache stays small

# Never readable through the assistant (system / security data)
BLOCKED_DOCTYPES = {
    "User", "Access Log", "Activity Log", "Error Log", "Error Snapshot", "Version",
    "Deleted Document", "OAuth Bearer Token", "OAuth Client", "OAuth Authorization Code",
    "Session Default Settings", "Email Account", "Email Queue", "Integration Request",
    "Scheduled Job Log", "System Console", "Server Script", "Client Script",
    "Personal Data Download Request", "Personal Data Deletion Request", "Token Cache",
    "Social Login Key", "LDAP Settings", "Connected App", "User Social Login",
}
SENSITIVE = re.compile(r"(password|passwd|secret|token|api_key|private_key|otp)", re.I)
LAYOUT_TYPES = {"Section Break", "Column Break", "Tab Break", "HTML", "Button", "Fold",
                "Heading", "Image", "HTML Editor"}
NUMERIC_TYPES = {"Int", "Float", "Currency", "Percent", "Duration"}
AGG_FUNCS = {"count", "sum", "avg", "min", "max"}

# ---- Sensitive HR / payroll / bank data: never sent to the AI ----
# Turn off only on purpose: bench --site SITE set-config ats_ai_allow_sensitive 1
SENSITIVE_DOCTYPES = {
    "Salary Slip", "Salary Detail", "Salary Slip Timesheet", "Salary Slip Leave", "Salary Slip Loan",
    "Salary Structure", "Salary Structure Assignment", "Payroll Entry", "Payroll Employee Detail",
    "Additional Salary", "Salary Withholding", "Retention Bonus", "Employee Incentive",
    "Employee Benefit Application", "Employee Benefit Claim", "Employee Tax Exemption Declaration",
    "Employee Tax Exemption Proof Submission", "Leave Encashment", "Gratuity", "Employee Advance",
    "Loan", "Loan Application", "Loan Repayment", "Loan Disbursement", "Bank Account", "Bank Transaction",
}
SENSITIVE_FIELD = re.compile(
    r"(ctc|salary|gross_pay|net_pay|base_gross|basic_pay|income_tax|bank_ac|bank_name|iban|"
    r"account_no|cnic|passport|pan_number|encashment_amount|loan|advance_amount)", re.I)
SENSITIVE_REPORT = re.compile(r"(salary|payroll|payslip|encashment|gratuity|loan|bank|income tax|ctc|advance)", re.I)

# ---- Salary / payroll: open by default (bench --site SITE set-config ats_ai_allow_salary 0 closes it)
# Bank account, CNIC, passport, loan and advance data stay blocked.
SALARY_DOCTYPES = {
    "Salary Slip", "Salary Detail", "Salary Slip Timesheet", "Salary Slip Leave", "Salary Structure",
    "Salary Structure Assignment", "Payroll Entry", "Payroll Employee Detail", "Additional Salary",
    "Salary Withholding", "Retention Bonus", "Employee Incentive", "Leave Encashment", "Gratuity",
}
OTHER_PRIVATE_FIELD = re.compile(r"(bank_ac|bank_name|iban|account_no|cnic|passport|pan_number|loan|advance_amount)", re.I)
OTHER_PRIVATE_REPORT = re.compile(r"(loan|bank|advance)", re.I)


def _allow_sensitive():
    return bool(frappe.conf.get("ats_ai_allow_sensitive"))


def _allow_salary():
    # Salary / payroll is open by default; close it with: bench --site SITE set-config ats_ai_allow_salary 0
    return _allow_sensitive() or str(frappe.conf.get("ats_ai_allow_salary", 1)) != "0"


def _blocked(doctype):
    doctype = cstr(doctype).strip()
    extra = set(frappe.conf.get("ats_ai_blocked_doctypes") or [])
    if doctype in BLOCKED_DOCTYPES or doctype in extra:
        return True
    if doctype not in SENSITIVE_DOCTYPES or _allow_sensitive():
        return False
    return not (_allow_salary() and doctype in SALARY_DOCTYPES)


def _sensitive(fieldname):
    fieldname = cstr(fieldname)
    if SENSITIVE.search(fieldname):
        return True
    if not SENSITIVE_FIELD.search(fieldname) or _allow_sensitive():
        return False
    # salary fields are open when salary is allowed; bank / CNIC / loan fields stay closed
    return not _allow_salary() or bool(OTHER_PRIVATE_FIELD.search(fieldname))


def _report_blocked(name):
    if _allow_sensitive():
        return False
    if SENSITIVE_REPORT.search(cstr(name)):
        if not _allow_salary() or OTHER_PRIVATE_REPORT.search(cstr(name)):
            return True
    ref = frappe.db.get_value("Report", name, "ref_doctype")
    return bool(ref and _blocked(ref))


class ToolError(Exception):
    pass


# ---------------- helpers ----------------

def _check_doctype(doctype, parent_doctype=None):
    doctype = cstr(doctype).strip()
    if not doctype or not frappe.db.exists("DocType", doctype):
        raise ToolError(f"DocType '{doctype}' not found. Use list_doctypes to find the right name.")
    if _blocked(doctype):
        raise ToolError(f"'{doctype}' is not available to the assistant.")
    meta = frappe.get_meta(doctype)
    if meta.istable:
        if not parent_doctype:
            raise ToolError(
                f"'{doctype}' is a child table. Pass parent_doctype (the main DocType it belongs to)."
            )
        _check_doctype(parent_doctype)
    elif not frappe.has_permission(doctype, "read"):
        raise ToolError(f"You do not have permission to read '{doctype}'.")
    return meta


def _safe_fields(meta, fields):
    allowed = {"name", "creation", "modified", "owner", "docstatus", "parent", "idx"}
    out = []
    for f in fields or []:
        f = cstr(f).strip()
        if not f or _sensitive(f):
            continue
        df = meta.get_field(f)
        if f in allowed or (df and df.fieldtype != "Password" and df.fieldtype not in LAYOUT_TYPES):
            out.append(f)
        else:
            import difflib

            names = [d.fieldname for d in meta.fields if d.fieldtype not in LAYOUT_TYPES and not _sensitive(d.fieldname)]
            labels = {cstr(d.label).lower(): d.fieldname for d in meta.fields
                      if d.label and d.fieldtype not in LAYOUT_TYPES and not _sensitive(d.fieldname)}
            close = difflib.get_close_matches(f, names, n=4, cutoff=0.45)
            close += [labels[x] for x in difflib.get_close_matches(f.lower().replace("_", " "), list(labels), n=3,
                                                                   cutoff=0.45)]
            hint = (" Similar fields: " + ", ".join(dict.fromkeys(close)) + ".") if close else ""
            raise ToolError(f"Field '{f}' does not exist in {meta.name}.{hint} Use describe_doctype('{meta.name}') "
                            "for the real field names.")
    return out


def _decode(value, depth=0):
    """Text that holds a list / object -> the real list / object, however the AI wrapped it:
    JSON ('["a","=",1]'), JSON inside JSON ('"[\\"a\\", ...]"'), escaped quotes ('[\\"a\\", \\"=\\", 1]'),
    Python style ("['a', '=', 1]"). Plain text (SQL-like) comes back unchanged. Lists / dicts are decoded inside."""
    if depth > 4:
        return value
    if isinstance(value, (list, tuple)):
        return [_decode(x, depth + 1) for x in value]
    if isinstance(value, dict):
        return {k: _decode(v, depth + 1) for k, v in value.items()}   # keys stay text ('["a","=",1]' keys: see below)
    if not isinstance(value, str):
        return value
    t = value.strip()
    if not t or t[:1] not in "[{\"'\\":
        return value
    tries = [t]
    if "\\\"" in t or "\\'" in t:
        tries.append(t.replace('\\"', '"').replace("\\'", "'"))
    for cand in tries:
        try:
            data = json.loads(cand)
        except Exception:
            try:
                import ast

                data = ast.literal_eval(cand)
            except Exception:
                continue
        if isinstance(data, str) and data != value:
            return _decode(data, depth + 1)
        if isinstance(data, (list, tuple, dict)):
            return _decode(list(data) if isinstance(data, tuple) else data, depth + 1)
    return value


def _filters(value):
    if not value:
        return {}
    return _fix_between(_normal_filters(_decode(value)))


OPERATORS = {"=", "!=", ">", "<", ">=", "<=", "like", "not like", "in", "not in", "between", "is", "timespan",
             "descendants of", "ancestors of", "not descendants of", "not ancestors of", "descendants of (inclusive)"}
SQLISH = re.compile(r"""^\s*`?([A-Za-z_][\w.]*)`?\s*(!=|<>|>=|<=|==|=|>|<|not\s+like|like|not\s+in|in|is\s+not|is|between)"""
                    r"""\s*(.*?)\s*$""", re.I)
JOINERS = {"and", "&&", "&", ","}


def _unquote(v):
    v = cstr(v).strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"`":
        v = v[1:-1]
    return v


def _from_sql(text):
    """"work_status != 'Completed'" / "date between '2026-01-01' and '2026-01-31'" -> [field, op, value]."""
    m = SQLISH.match(cstr(text))
    if not m:
        return None
    field, op, rest = m.group(1).split(".")[-1], re.sub(r"\s+", " ", m.group(2).lower()), m.group(3)
    op = {"<>": "!=", "==": "="}.get(op, op)
    if op in ("is", "is not"):
        null = "null" in rest.lower() or "not set" in rest.lower() or rest.strip() in ("", "''")
        return [field, "is", ("not set" if op == "is" else "set") if null else "set"]
    if op == "between":
        parts = re.split(r"\s+and\s+", rest, flags=re.I)
        return [field, "between", [_unquote(parts[0]), _unquote(parts[-1])]]
    if op in ("in", "not in"):
        items = [_unquote(x) for x in rest.strip().strip("()[]").split(",") if x.strip()]
        return [field, op, items]
    return [field, op, _unquote(rest)]


def _is_doctype(v):
    try:
        return isinstance(v, str) and bool(frappe.db.exists("DocType", v))
    except Exception:
        return False


def _row(f):
    """One filter row in any shape -> [field, op, value] or [doctype, field, op, value]."""
    f = list(f)
    if len(f) == 1:
        return _row_from_text(f[0])
    if len(f) == 2:
        if isinstance(f[1], (list, tuple)) and f[1] and cstr(f[1][0]).lower() in OPERATORS:
            return [f[0], *f[1]] if len(f[1]) == 2 else [f[0], f[1][0], list(f[1][1:])]
        return [f[0], "=", f[1]]
    if len(f) >= 4 and _is_doctype(f[0]):
        return _row(f[1:]) and [f[0]] + _row(f[1:])
    op = cstr(f[1]).lower().strip()
    if op == "between" and len(f) >= 4:
        return [f[0], "between", [f[2], f[-1]]]
    if len(f) == 3:
        return [f[0], {"<>": "!=", "==": "="}.get(op, f[1]), f[2]]
    raise ToolError(f"Filter {json.dumps(f, default=str)[:120]} is not understood: use [field, operator, value].")


def _row_from_text(text):
    t = cstr(text).strip()
    decoded = _decode(t)
    if isinstance(decoded, list):
        return _row(decoded)
    if t.startswith("["):
        try:
            return _row(json.loads(t))
        except ToolError:
            raise
        except Exception:
            pass
    row = _from_sql(t)
    if not row:
        raise ToolError(f"Filter '{t[:80]}' is not understood: use [field, operator, value], "
                        "e.g. [[\"work_status\", \"!=\", \"Completed\"]].")
    return row


def _split_and(text):
    """'a >= 1 and b <= 2' -> ['a >= 1', 'b <= 2'], but 'd between x and y' stays one part."""
    parts, out = re.split(r"\s+and\s+", cstr(text), flags=re.I), []
    for p in parts:
        if out and re.search(r"\bbetween\b", out[-1], re.I) and not re.search(r"\bbetween\b.+\band\b", out[-1], re.I):
            out[-1] = out[-1] + " and " + p
        else:
            out.append(p)
    return [p for p in out if p.strip()]


def _text_rows(text):
    """Any filter text -> rows: '["a","=",1], ["b","=",2]' / "a != 1 and b = 2" / one row."""
    t = cstr(text).strip()
    decoded = _decode(t)
    if isinstance(decoded, (list, dict)):
        return _normal_filters(decoded) if isinstance(decoded, list) else \
            [[k, *v] if isinstance(v, list) and v and cstr(v[0]).lower() in OPERATORS else [k, "=", v]
             for k, v in decoded.items()]
    if t.startswith("["):
        for candidate in (t, "[" + t + "]", "[" + t.replace('\\"', '"') + "]"):
            try:
                data = json.loads(candidate)
            except Exception:
                continue
            if isinstance(data, list) and data and all(isinstance(x, list) for x in data):
                return [_row(x) for x in data]
            if isinstance(data, list):
                return [_row(data)]
    return [_row_from_text(p) for p in _split_and(t)]


def _walk(items):
    """A flat or mixed list: ["docstatus","!=",2,"start_date",">=","2026-12-01", ["x","=",1], "and", ...]."""
    out, i, n = [], 0, len(items)
    while i < n:
        x = items[i]
        if isinstance(x, dict):
            d = _normal_filters(x)
            if isinstance(d, dict):
                out += [[k, *v] if isinstance(v, (list, tuple)) and v and cstr(v[0]).lower() in OPERATORS
                        else [k, "=", v] for k, v in d.items()]
            else:
                out += d
            i += 1
        elif isinstance(x, (list, tuple)):
            x = list(x)
            if any(cstr(y).lower() in JOINERS for y in x if not isinstance(y, (list, tuple, dict))) or \
                    any(isinstance(y, (list, dict)) and not (k == len(x) - 1 or (k == 1 and len(x) == 2))
                        for k, y in enumerate(x)):
                out += _walk(x)     # several rows packed in one list
            else:
                out.append(_row(x))
            i += 1
        elif cstr(x).lower().strip() in JOINERS:
            i += 1
        elif isinstance(x, str) and (x.strip().startswith(("[", "{")) or (len(x.split()) >= 2 and SQLISH.match(x))):
            if x.strip().startswith("{"):
                try:
                    out += _normal_filters([json.loads(x)])
                    i += 1
                    continue
                except Exception:
                    pass
            out += _text_rows(x)
            i += 1
        elif i + 2 < n + 1 and i + 1 < n and cstr(items[i + 1]).lower().strip() in OPERATORS and i + 2 < n:
            op = cstr(items[i + 1]).lower().strip()
            if op == "between" and isinstance(items[i + 2], (list, tuple)):
                out.append([x, "between", list(items[i + 2])])
                i += 3
            elif op == "between" and i + 3 < n:
                out.append([x, "between", [items[i + 2], items[i + 3]]])
                i += 4
            else:
                out.append([x, op, items[i + 2]])
                i += 3
        elif i + 1 < n and isinstance(items[i + 1], (list, tuple)) and items[i + 1] and \
                cstr(items[i + 1][0]).lower() in OPERATORS:
            out.append(_row([x, list(items[i + 1])]))
            i += 2
        elif i + 1 < n and not isinstance(items[i + 1], (list, tuple, dict)) and \
                cstr(items[i + 1]).lower() not in OPERATORS:
            out.append([x, "=", items[i + 1]])
            i += 2
        else:
            raise ToolError(f"Filter near '{cstr(x)[:40]}' is not understood: use [[field, operator, value], ...], "
                            "e.g. [[\"docstatus\", \"=\", 1], [\"start_date\", \">=\", \"2026-12-01\"]].")
    return out


def _normal_filters(value):
    """Every shape the AI sends -> a list of [field, operator, value] rows (or a dict, unchanged):
    ["docstatus", "!=", 2]                          one row without the outer list
    [["a", "=", 1], "and", ["b", "!=", 2]]           "and" between rows
    ["a", "=", 1, "and", "b", "!=", 2]               one flat list
    "work_status != 'Completed' and docstatus != 2"  SQL-like text
    [{"status": "Open"}], ["status", ["in", [..]]]   dict rows / value with operator
    ["date", "between", "2026-01-01", "2026-01-31"]  between with two loose dates
    Anything else -> a clear error for the AI (never a crash)."""
    if isinstance(value, dict):
        if any(cstr(k).strip().startswith("[") for k in value):   # {'["a","=",1]': ...} -> rows
            rows = []
            for k, v in value.items():
                rows += _text_rows(k) if cstr(k).strip().startswith("[") else [[k, "=", v]]
            return rows
        if any(isinstance(v, str) and re.search(r"\s+and\s+", v, re.I) and not re.search(r"\bbetween\b", v, re.I)
               and re.match(r"^\s*(!=|<>|>=|<=|>|<|=)", v) for v in value.values()):
            rows = []
            for k, v in value.items():
                if isinstance(v, str) and re.match(r"^\s*(!=|<>|>=|<=|>|<|=)", v):
                    rows += _text_rows(f"{k} {v}")
                else:
                    rows.append([k, *v] if isinstance(v, (list, tuple)) and v and cstr(v[0]).lower() in OPERATORS
                                else [k, "=", v])
            return rows
        out = {}
        for k, v in value.items():
            if isinstance(v, str) and SQLISH.match(f"{k} {v}") and re.match(r"^\s*(!=|<>|>=|<=|>|<|not |like |is |in )",
                                                                          v, re.I):
                row = _from_sql(f"{k} {v}")
                out[k] = row[1:] if row else v
            else:
                out[k] = v
        return out
    if isinstance(value, str):
        return _text_rows(value)
    if not isinstance(value, (list, tuple)):
        raise ToolError("filters must be an object like {\"status\": \"Active\"} or a list like [[field, operator, value]].")
    value = list(value)
    if not value:
        return []
    # one row without the outer list: ["status", ["in", [...]]] / ["Work Order Slip", "docstatus", "!=", 2]
    if isinstance(value[0], str) and (" " not in value[0].strip() or _is_doctype(value[0])) \
            and not value[0].strip().startswith(("[", "{")) \
            and 2 <= len(value) <= 4 and not any(cstr(x).lower() in JOINERS for x in value
                                                 if not isinstance(x, (list, tuple, dict))):
        if not (len(value) == 4 and not _is_doctype(value[0]) and cstr(value[1]).lower() != "between"):
            return [_row(value)]
    return _walk(value)


DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?")


def _two_ends(v):
    """'between' needs exactly [from, to]: repair "2026-10-12 to 2026-10-18", one date, or 3+ values."""
    if isinstance(v, str):
        found = DATE_RE.findall(v)
        return [found[0], found[-1]] if found else v
    if isinstance(v, (list, tuple)):
        flat = []
        for x in v:
            flat.extend(_two_ends(x) if isinstance(x, (list, tuple)) else [x])
        flat = [x for x in flat if x not in (None, "")]
        if len(flat) == 1:
            return [flat[0], flat[0]]
        if len(flat) > 2:
            return [flat[0], flat[-1]]
        return flat
    return v


def _fix_between(filters):
    try:
        if isinstance(filters, dict):
            for k, v in list(filters.items()):
                if isinstance(v, (list, tuple)) and len(v) >= 2 and cstr(v[0]).lower() == "between":
                    filters[k] = ["between", _two_ends(list(v[1:]) if len(v) > 2 else v[1])]
        elif isinstance(filters, list):
            for i, f in enumerate(filters):
                if isinstance(f, (list, tuple)):
                    f = list(f)
                    for j in (1, 2):
                        if len(f) > j + 1 and cstr(f[j]).lower() == "between":
                            f = f[:j + 1] + [_two_ends(f[j + 1:] if len(f) > j + 2 else f[j + 1])]
                            break
                    filters[i] = f
    except Exception:
        pass
    return filters


STANDARD_FIELDS = {"name", "creation", "modified", "modified_by", "owner", "docstatus", "idx", "parent",
                   "parenttype", "parentfield", "_assign", "_user_tags", "_comments", "_liked_by"}


def _check_filters(meta, filters):
    """Every filter field must exist; otherwise say which fields are close (Frappe would only say
    'permission denied', which misleads the AI)."""
    import difflib

    items = []
    if isinstance(filters, dict):
        items = list(filters.keys())
    elif isinstance(filters, list):
        for f in filters:
            if isinstance(f, (list, tuple)) and f:
                items.append(f[1] if len(f) >= 4 else f[0])
    for field in items:
        field = cstr(field).strip()
        if not field or "." in field or "`" in field or field in STANDARD_FIELDS or meta.has_field(field):
            continue
        names = [d.fieldname for d in meta.fields if d.fieldtype not in LAYOUT_TYPES]
        labels = {cstr(d.label).lower(): d.fieldname for d in meta.fields if d.label}
        close = difflib.get_close_matches(field, names, n=4, cutoff=0.5)
        close += [labels[x] for x in difflib.get_close_matches(field.lower(), list(labels), n=3, cutoff=0.5)]
        hint = ("Similar fields: " + ", ".join(dict.fromkeys(close)) + ". ") if close else ""
        raise ToolError(f"'{field}' is not a field of {meta.name}. {hint}"
                        f"Call describe_doctype('{meta.name}') to see the real fields, then try again.")


def _jsonable(value):
    return json.loads(json.dumps(value, default=str))


def _label(key):
    key = cstr(key)
    return key if (" " in key or key[:1].isupper()) else key.replace("_", " ").title()


def offer(title, rows, columns=None, doctype=None):
    """Keep the complete rows of a result for the chat's 'View all' / Excel buttons.
    The whole list is kept on the server (cache, 24 h); the browser gets the first rows + an id."""
    try:
        if not rows:
            return
        store = getattr(frappe.local, "ats_ai_datasets", None)
        if store is None:
            return
        if columns is None:
            columns = list(dict.fromkeys(k for r in rows[:50] for k in r.keys()))
        keep = max(CHAT_ROWS, min(FULL_LIMIT, MAX_CELLS // max(1, len(columns))))
        data = _jsonable([[r.get(c) for c in columns] for r in rows[:keep]])
        labels = [_label(c) for c in columns]
        ds_id = frappe.generate_hash(length=12)
        link_col = None
        if doctype and "name" in columns:
            link_col = columns.index("name")
        full = {"title": cstr(title)[:80], "columns": labels, "rows": data, "total": len(rows),
                "doctype": doctype or "", "link_col": link_col, "user": frappe.session.user}
        frappe.cache().set_value(f"ats_ai_ds:{ds_id}", full, expires_in_sec=DATASET_HOURS * 3600)
        store.append({"id": ds_id, "title": full["title"], "columns": labels, "rows": data[:CHAT_ROWS],
                      "total": len(rows), "kept": len(data), "doctype": doctype or "", "link_col": link_col})
        del store[:-8]
    except Exception:
        pass


def get_dataset(ds_id):
    """The complete list behind an answer (only for the user who asked)."""
    data = frappe.cache().get_value(f"ats_ai_ds:{cstr(ds_id)[:20]}")
    if not data or data.get("user") != frappe.session.user:
        return None
    return data


# ---------------- tools ----------------

def list_doctypes(search=""):
    search = cstr(search).strip()
    if len(search) < 2:
        raise ToolError("Give at least 2 letters to search, e.g. 'leave', 'stock', 'salary'.")
    fields = ["name", "module", "istable", "issingle"]
    rows = frappe.get_all("DocType", filters=[["name", "like", f"%{search}%"]],
                          fields=fields, limit_page_length=60)
    seen = {r.name for r in rows}
    rows += [r for r in frappe.get_all("DocType", filters=[["module", "like", f"%{search}%"]],
                                       fields=fields, limit_page_length=60) if r.name not in seen]
    out, child = [], []
    for r in rows:
        if _blocked(r.name):
            continue
        if r.istable:
            # rows inside another document (e.g. "Attendance Tool Item"): not a page / tool / list of their own
            child.append(r.name)
        elif frappe.has_permission(r.name, "read"):
            out.append({"doctype": r.name, "module": r.module, "single": bool(r.issingle)})
        if len(out) >= 30:
            break
    result = {"doctypes": out, "count": len(out)}
    if child:
        result["child_tables"] = child[:20]
        result["note"] = ("child_tables are only rows inside other documents: never count or list them as "
                          "doctypes, tools or pages")
    return result


def describe_doctype(doctype):
    meta = frappe.get_meta(cstr(doctype).strip()) if frappe.db.exists("DocType", cstr(doctype).strip()) else None
    if not meta:
        raise ToolError(f"DocType '{doctype}' not found. Use list_doctypes.")
    if _blocked(meta.name):
        raise ToolError(f"'{meta.name}' is not available to the assistant.")
    fields = []
    for df in meta.fields:
        if df.fieldtype in LAYOUT_TYPES or df.fieldtype == "Password" or _sensitive(df.fieldname):
            continue
        item = [df.fieldname, df.label or "", df.fieldtype]
        if df.fieldtype in ("Link", "Table", "Table MultiSelect", "Dynamic Link"):
            item.append(df.options or "")
        elif df.fieldtype == "Select" and df.options:
            item.append(" | ".join(o for o in df.options.split("\n") if o)[:200])
        fields.append(item)
    return {
        "doctype": meta.name,
        "child_table": bool(meta.istable),
        "single": bool(meta.issingle),
        "submittable": bool(meta.is_submittable),
        "title_field": meta.title_field or "name",
        "note": "docstatus: 0=Draft, 1=Submitted, 2=Cancelled" if meta.is_submittable else "",
        "fields [fieldname, label, type, options]": fields,
    }


def _not_cancelled(meta, filters):
    """Cancelled documents are not counted / listed unless the question filters on docstatus itself
    (so 'total work orders' is the same in chat, automations and the list view)."""
    if not meta.is_submittable or meta.istable:
        return filters, False
    if "cancel" in json.dumps(filters, default=str).lower():
        return filters, False   # the question is about cancelled records (e.g. workflow state "Cancelled")
    if isinstance(filters, dict):
        if "docstatus" in filters:
            return filters, False
        return dict(filters, docstatus=["!=", 2]), True
    if isinstance(filters, list):
        if any((isinstance(f, (list, tuple)) and len(f) >= 2 and "docstatus" in (f[0], f[1])) for f in filters):
            return filters, False
        return list(filters) + [["docstatus", "!=", 2]], True
    return filters, False


AGG_FIELD = re.compile(r"^\s*(count|sum|avg|min|max)\s*\(\s*`?([\w*]+)`?\s*\)(?:\s+as\s+\w+)?\s*$", re.I)


def query_records(doctype, filters=None, fields=None, order_by=None, limit=20, parent_doctype=None):
    # "sum(net_pay) as total" inside fields = a total: answer it with aggregate (exact, in the database)
    wanted = [cstr(f) for f in (fields or [])] if isinstance(fields, (list, tuple)) else \
        [x.strip() for x in cstr(fields).split(",") if x.strip()]
    aggs = [AGG_FIELD.match(f) for f in wanted if AGG_FIELD.match(f)]
    if aggs:
        plain = [f for f in wanted if not AGG_FIELD.match(f)]
        m = aggs[0]
        fn, fld = m.group(1).lower(), m.group(2)
        res = aggregate(doctype, function=fn, field=None if fn == "count" or fld == "*" else fld, filters=filters,
                        group_by=plain[0] if plain else None, parent_doctype=parent_doctype)
        if len(aggs) > 1:
            res["note_more"] = "Only the first total was worked out; ask aggregate again for the others."
        return res
    fields = wanted or None
    meta = _check_doctype(doctype, parent_doctype)
    if meta.issingle:
        return get_document(meta.name, meta.name)
    fields = _safe_fields(meta, fields or ["name"]) or ["name"]
    filters = _filters(filters)
    _check_filters(meta, filters)
    if not parent_doctype:
        filters, skipped = _not_cancelled(meta, filters)
    else:
        skipped = False
    limit = max(1, min(cint(limit) or 20, MAX_ROWS))
    kwargs = {"filters": filters}
    if parent_doctype:
        kwargs["parent_doctype"] = parent_doctype

    full = frappe.get_list(meta.name, fields=fields, order_by=order_by or "modified desc",
                           limit_page_length=FULL_LIMIT, **kwargs)
    rows = full[:limit]
    total = len(full) if len(full) < FULL_LIMIT else _db_count(meta.name, kwargs)
    offer(meta.name, full, doctype=meta.name)
    out = {"doctype": meta.name, "total_matching": total, "returned": len(rows), "rows": _jsonable(rows)}
    if skipped:
        out["note"] = "Cancelled records are not included (say 'cancelled not counted' only if it matters)."
    return out


def _db_count(doctype, kwargs):
    """Exact number of matching records, counted by the database (user permissions apply)."""
    r = frappe.get_list(doctype, fields=["count(name) as n"], limit_page_length=1, **kwargs)
    return cint(r[0].get("n")) if r else 0


def _db_aggregate(meta, function, field, group_by, kwargs, top):
    """count / sum / avg / min / max worked out by the database (exact for any size, permissions apply).
    Returns None if this Frappe version cannot do it; then the rows are added up in Python."""
    # fields are checked by _safe_fields; child tables are joined with their parent, so name the table
    col = (lambda f: f"`tab{meta.name}`.`{f}`") if kwargs.get("parent_doctype") else (lambda f: f)
    expr = f"count({col('name')})" if function == "count" else f"{function}({col(field)})"
    try:
        if group_by:
            rows = frappe.get_list(meta.name, fields=[f"{col(group_by)} as grp", f"{expr} as value"],
                                   group_by=col(group_by), limit_page_length=0, order_by=None, **kwargs)
        else:
            rows = frappe.get_list(meta.name, fields=[f"{expr} as value"], limit_page_length=1, order_by=None,
                                   **kwargs)
    except Exception:
        frappe.db.rollback()
        return None

    def num(v):
        if v is None:
            return 0
        if function in ("min", "max") and not isinstance(v, (int, float)):
            try:
                return flt(v) if cstr(v).replace(".", "", 1).lstrip("-").isdigit() else v
            except Exception:
                return v
        return cint(v) if function == "count" else round(flt(v), 2)

    result = {"doctype": meta.name, "function": function, "field": field, "exact": True}
    if not group_by:
        result["value"] = num(rows[0].get("value")) if rows else 0
        return result
    ranked = sorted(((cstr(r.get("grp")) or "(not set)", num(r.get("value"))) for r in rows),
                    key=lambda x: -flt(x[1]) if isinstance(x[1], (int, float)) else 0)
    top = max(1, min(cint(top) or 25, MAX_ROWS))
    if function == "count":
        result["value"] = sum(v for _k, v in ranked)
    elif function == "sum":
        result["value"] = round(sum(flt(v) for _k, v in ranked), 2)
    else:
        whole = _db_aggregate(meta, function, field, None, kwargs, top)
        result["value"] = whole["value"] if whole else None
    result["group_by"] = group_by
    result["groups_total"] = len(ranked)
    result["groups"] = [{"group": k, "value": v} for k, v in ranked[:top]]
    offer(f"{function.title()} by {group_by}", [{_label(group_by): k, _label(field or "count"): v} for k, v in ranked])
    return result


def aggregate(doctype, function="count", field=None, filters=None, group_by=None,
              parent_doctype=None, top=25):
    meta = _check_doctype(doctype, parent_doctype)
    function = cstr(function).lower().strip()
    if function not in AGG_FUNCS:
        raise ToolError("function must be one of: count, sum, avg, min, max")
    if function != "count" and not field:
        raise ToolError(f"'{function}' needs a numeric field.")
    want = [f for f in (field, group_by) if f]
    want = _safe_fields(meta, want) if want else []
    for f in (field, group_by):
        if f and f not in want:
            raise ToolError(f"'{f}' is restricted for the assistant.")
    fields = list(dict.fromkeys(["name"] + want))

    kwargs = {"filters": _filters(filters)}
    _check_filters(meta, kwargs["filters"])
    skipped = False
    if parent_doctype:
        kwargs["parent_doctype"] = parent_doctype
    else:
        kwargs["filters"], skipped = _not_cancelled(meta, kwargs["filters"])
    exact = _db_aggregate(meta, function, field, group_by, kwargs, top)
    if exact is not None:
        if skipped:
            exact["note"] = "Cancelled records are not included."
        return _jsonable(exact)
    rows = frappe.get_list(meta.name, fields=fields, limit_page_length=MAX_SCAN, **kwargs)

    def calc(items):
        if function == "count":
            return len(items)
        vals = [flt(r.get(field)) for r in items if r.get(field) not in (None, "")]
        if not vals:
            return 0
        if function == "sum":
            return round(sum(vals), 2)
        if function == "avg":
            return round(sum(vals) / len(vals), 2)
        return min(vals) if function == "min" else max(vals)

    result = {"doctype": meta.name, "function": function, "field": field,
              "rows_scanned": len(rows), "value": calc(rows)}
    if skipped:
        result["note"] = "Cancelled records are not included."
    if len(rows) >= MAX_SCAN:
        result["warning"] = f"Only the first {MAX_SCAN} rows were scanned; add filters for an exact answer."
    if group_by:
        groups = {}
        for r in rows:
            groups.setdefault(cstr(r.get(group_by)) or "(not set)", []).append(r)
        ranked = sorted(((k, calc(v)) for k, v in groups.items()), key=lambda x: -flt(x[1]))
        top = max(1, min(cint(top) or 25, MAX_ROWS))
        result["group_by"] = group_by
        result["groups_total"] = len(ranked)
        result["groups"] = [{"group": k, "value": v} for k, v in ranked[:top]]
    return _jsonable(result)


def get_document(doctype, name):
    doctype = cstr(doctype).strip()
    if _blocked(doctype) or not frappe.db.exists("DocType", doctype):
        raise ToolError(f"DocType '{doctype}' not available.")
    if not frappe.db.exists(doctype, name):
        raise ToolError(f"{doctype} '{name}' not found. Use query_records to search by another field.")
    if not frappe.has_permission(doctype, "read", name):
        raise ToolError(f"You do not have permission to open {doctype} {name}.")
    doc = frappe.get_doc(doctype, name)
    meta = frappe.get_meta(doctype)
    skip = {"doctype", "_user_tags", "_comments", "_assign", "_liked_by", "_seen", "lft", "rgt",
            "old_parent", "amended_from"}
    out = {"doctype": doctype, "name": doc.name}
    for df in meta.fields:
        if df.fieldtype in LAYOUT_TYPES or df.fieldtype == "Password" or _sensitive(df.fieldname):
            continue
        if df.fieldname in skip:
            continue
        val = doc.get(df.fieldname)
        if val in (None, "", 0, []) and df.fieldtype not in NUMERIC_TYPES:
            continue
        if df.fieldtype in ("Table", "Table MultiSelect"):
            rows = []
            for child in (val or [])[:30]:
                rows.append({k: v for k, v in child.as_dict().items()
                             if v not in (None, "") and k not in (
                                 "name", "parent", "parentfield", "parenttype", "doctype",
                                 "owner", "creation", "modified", "modified_by", "docstatus")
                             and not _sensitive(k)})
            out[df.fieldname] = rows
            if len(val or []) > 30:
                out[df.fieldname + "_note"] = f"showing 30 of {len(val)} rows"
        else:
            out[df.fieldname] = val
    out["docstatus"] = doc.docstatus
    return _jsonable(out)


# ---------------- reports ----------------

def _report_permitted(name):
    if _report_blocked(name):
        return False
    try:
        return frappe.get_doc("Report", name).is_permitted()
    except Exception:
        return False


def list_reports(search=""):
    search = cstr(search).strip()
    filters = {"disabled": 0, "report_type": ["in", ["Script Report", "Query Report"]]}
    if search:
        filters["name"] = ["like", f"%{search}%"]
    rows = frappe.get_all("Report", filters=filters,
                          fields=["name", "ref_doctype", "report_type", "module"],
                          order_by="name", limit_page_length=80)
    out = [r for r in rows if _report_permitted(r.name)][:30]
    return {"reports": _jsonable(out)}


FILTER_KEY = re.compile(r"""["']?(fieldname|label|fieldtype|options|default|reqd)["']?\s*:\s*(?:__\(\s*)?(["'`])((?:\\.|(?!\2).)*)\2""", re.S)
FILTER_REQD = re.compile(r"""["']?reqd["']?\s*:\s*(1|true)""")


def _filters_from_js(js):
    out = []
    for block in re.findall(r"\{[^{}]*?fieldname[^{}]*?\}", js or "", re.S):
        item = {}
        for key, _q, val in FILTER_KEY.findall(block):
            item[key] = val.replace("\\n", " | ")
        if FILTER_REQD.search(block):
            item["reqd"] = 1
        if item.get("fieldname"):
            out.append(item)
    return out


def describe_report(report_name):
    if not frappe.db.exists("Report", report_name):
        raise ToolError(f"Report '{report_name}' not found. Use list_reports.")
    if not _report_permitted(report_name):
        raise ToolError(f"You do not have permission for report '{report_name}'.")
    rep = frappe.get_doc("Report", report_name)
    filters = []
    if rep.is_standard == "Yes" and rep.report_type == "Script Report":
        try:
            folder = frappe.get_module_path(rep.module, "report", frappe.scrub(rep.name))
            path = os.path.join(folder, frappe.scrub(rep.name) + ".js")
            if os.path.exists(path):
                with open(path) as fh:
                    filters = _filters_from_js(fh.read())
        except Exception:
            pass
    if not filters and rep.get("javascript"):
        filters = _filters_from_js(rep.javascript)
    if not filters and rep.get("filters"):
        filters = [{"fieldname": f.fieldname, "label": f.label, "fieldtype": f.fieldtype,
                    "options": f.options, "default": f.default} for f in rep.filters]
    return {"report": rep.name, "type": rep.report_type, "ref_doctype": rep.ref_doctype,
            "filters": filters,
            "hint": "Dates as YYYY-MM-DD. Leave optional filters out. Use run_report next."}


def _col_info(col):
    if isinstance(col, dict):
        return (col.get("fieldname") or frappe.scrub(col.get("label") or ""),
                col.get("label") or col.get("fieldname"), col.get("fieldtype") or "Data")
    parts = cstr(col).split(":")
    label = parts[0]
    ftype = (parts[1].split("/")[0] if len(parts) > 1 and parts[1] else "Data")
    return frappe.scrub(label), label, ftype


def run_report(report_name, filters=None, limit=30):
    if not frappe.db.exists("Report", report_name):
        raise ToolError(f"Report '{report_name}' not found. Use list_reports.")
    if not _report_permitted(report_name):
        raise ToolError(f"You do not have permission for report '{report_name}'.")
    from frappe.desk.query_report import run

    filters = _filters(filters)
    try:
        res = run(report_name, filters=filters, ignore_prepared_report=True)
    except TypeError:
        res = run(report_name, filters=filters)
    if res.get("prepared_report") and not res.get("result"):
        raise ToolError("This is a background (prepared) report; it cannot be run from chat.")

    cols = [_col_info(c) for c in (res.get("columns") or [])]
    cols = [c for c in cols if not _sensitive(c[0]) and not _sensitive(c[1] or "")]
    data = res.get("result") or []
    rows = []
    for row in data:
        if isinstance(row, dict):
            rows.append({label: row.get(fn) for fn, label, _t in cols if row.get(fn) not in (None, "")})
        elif isinstance(row, (list, tuple)):
            rows.append({cols[i][1]: v for i, v in enumerate(row) if i < len(cols) and v not in (None, "")})
    totals = {}
    for fn, label, ftype in cols:
        if ftype in NUMERIC_TYPES:
            totals[label] = round(sum(flt(r.get(label)) for r in rows), 2)
    limit = max(1, min(cint(limit) or 30, MAX_ROWS))
    offer(report_name, rows, [label for _f, label, _t in cols])
    return _jsonable({
        "report": report_name,
        "columns": [label for _f, label, _t in cols],
        "total_rows": len(rows),
        "column_totals_all_rows": totals,
        "rows": rows[:limit],
        "note": f"showing {min(limit, len(rows))} of {len(rows)} rows" if len(rows) > limit else "",
    })


def system_info():
    """Installed apps with versions, site companies and basic counts."""
    apps = []
    for app in frappe.get_installed_apps():
        try:
            version = frappe.get_attr(app + ".__version__")
        except Exception:
            version = ""
        apps.append({"app": app, "version": version})
    return {
        "installed_apps": apps,
        "installed_apps_count": len(apps),
        "companies": frappe.get_all("Company", pluck="name"),
        "active_employees": frappe.db.count("Employee", {"status": "Active"})
        if frappe.has_permission("Employee", "read") else "no permission",
    }


STANDARD_APPS = ("frappe", "erpnext", "hrms", "payments", "india_compliance", "print_designer")


def list_tools(search=None):
    """The tools / screens of this ERP for the user: 'Tool' DocTypes (Rename Tool, Shift Assignment Tool ...) and
    the Pages made in the company's own apps (Attendance Checking Tool, Leave Marking Tool ...) plus any other page
    called a tool. Child tables are not tools. Only what the user may open."""
    word = cstr(search).strip().lower()
    mods = {m.name: m.app_name for m in frappe.get_all("Module Def", fields=["name", "app_name"])}
    installed = set(frappe.get_installed_apps())
    doctypes = []
    for d in frappe.get_all("DocType", filters={"name": ["like", "%Tool%"], "istable": 0},
                            fields=["name", "module"], order_by="module, name"):
        if _blocked(d.name) or not frappe.has_permission(d.name, "read"):
            continue
        if word and word not in d.name.lower():
            continue
        doctypes.append({"tool": d.name, "app": mods.get(d.module, ""), "module": d.module,
                         "open": f"/app/{frappe.scrub(d.name).replace('_', '-')}"})
    pages, seen = [], set()
    for pg in frappe.get_all("Page", fields=["name", "title", "module"], order_by="module, title"):
        app = mods.get(pg.module, "")
        title = cstr(pg.title or pg.name).strip()
        custom = app and app not in STANDARD_APPS and app in installed
        if not (custom or "tool" in (pg.name + " " + title).lower()):
            continue
        if word and word not in (pg.name + " " + title).lower():
            continue
        try:
            if not frappe.get_doc("Page", pg.name).is_permitted():
                continue
        except Exception:
            continue
        key = title.lower()
        if key in seen:   # two pages with the same title: one entry
            continue
        seen.add(key)
        pages.append({"tool": title, "app": app, "module": pg.module, "open": f"/app/{pg.name}"})
    # the chat turns these names into links that open the tool (see api._linkify)
    links = getattr(frappe.local, "ats_ai_links", None)
    if links is None:
        links = frappe.local.ats_ai_links = {}
    for t in doctypes + pages:
        links[t["tool"]] = t["open"]
    return {"tool_doctypes": doctypes, "company_pages": pages,
            "count": {"tool_doctypes": len(doctypes), "company_pages": len(pages),
                      "total": len(doctypes) + len(pages)},
            "note": "Answer with both groups and the total; the 'open' path opens the tool."}


# ---------------- search & SQL ----------------

def _existing_fields(meta, fields):
    std = {"name", "creation", "modified", "owner", "docstatus"}
    return [f for f in fields if f in std or meta.get_field(f)]


def search_records(text, doctype=None, limit=15):
    """Find records by a name / word: employees first, then Frappe global search."""
    text = cstr(text).strip()
    if len(text) < 2:
        raise ToolError("Give at least 2 letters to search.")
    limit = max(1, min(cint(limit) or 15, 50))
    like = f"%{text}%"
    doctype = cstr(doctype).strip() or None
    out = []

    # 1) Employees by name / ID / attendance (card) ID
    if (not doctype or doctype == "Employee") and not _blocked("Employee") \
            and frappe.has_permission("Employee", "read"):
        meta = frappe.get_meta("Employee")
        fields = _existing_fields(meta, ["name", "employee_name", "attendance_device_id", "department",
                                         "designation", "branch", "employment_type", "status", "user_id"])
        or_filters = [["employee_name", "like", like], ["name", "like", like]]
        for extra in ("attendance_device_id", "designation", "department"):
            if meta.get_field(extra):
                or_filters.append([extra, "like", like])
        for r in frappe.get_list("Employee", fields=fields, or_filters=or_filters,
                                 order_by="status asc, employee_name asc", limit_page_length=limit):
            out.append(dict(r, doctype="Employee"))

    # 2) A specific DocType: match name or title field
    if doctype and doctype != "Employee":
        meta = _check_doctype(doctype)
        title = meta.title_field if meta.title_field and meta.get_field(meta.title_field) else None
        or_filters = [["name", "like", like]] + ([[title, "like", like]] if title else [])
        fields = ["name"] + ([title] if title else [])
        for r in frappe.get_list(meta.name, fields=fields, or_filters=or_filters,
                                 order_by="modified desc", limit_page_length=limit):
            out.append(dict(r, doctype=meta.name))

    # 3) Global search over every searchable DocType
    if not doctype and len(out) < limit:
        try:
            from frappe.utils.global_search import search as global_search
            hits = global_search(text, start=0, limit=limit * 2)
        except Exception:
            hits = []
        for h in hits:
            dt, name = h.get("doctype"), h.get("name")
            if not dt or dt == "Employee" or _blocked(dt):
                continue
            try:
                if not frappe.has_permission(dt, "read", name):
                    continue
            except Exception:
                continue
            out.append({"doctype": dt, "name": name, "content": cstr(h.get("content"))[:160]})
            if len(out) >= limit:
                break

    if not out:
        return {"matches": [], "hint": "Nothing found. Try another spelling, a shorter word, "
                                       "or query_records with a 'like' filter on a specific DocType."}
    return {"matches": _jsonable(out[:limit])}


SQL_BAD = re.compile(
    r"\b(insert|update|delete|replace|merge|drop|alter|create|truncate|rename|grant|revoke|lock|unlock|"
    r"handler|call|do|load_file|sleep|benchmark|outfile|dumpfile|set|use|kill|shutdown|flush|analyze|"
    r"optimize|repair|prepare|execute|deallocate|load|into|procedure)\b|@@|;|--|/\*|#", re.I)
SQL_SYSTEM = re.compile(r"(information_schema|performance_schema|\bmysql\s*\.|\bsys\s*\.|`?__)", re.I)
SQL_TABLES = re.compile(r"`(tab[^`]+)`|\b(tab[A-Za-z0-9_]+)\b")


def _sql_allowed():
    if frappe.conf.get("ats_ai_disable_sql"):
        return False
    if frappe.session.user == "Administrator":
        return True
    roles = set(frappe.conf.get("ats_ai_sql_roles") or ["System Manager"])
    return bool(roles & set(frappe.get_roles()))


def run_sql(query, limit=50):
    """Read-only SELECT on the ERP database (MariaDB). Only for System Managers."""
    if not _sql_allowed():
        raise ToolError("run_sql is not allowed for this user. Use query_records / aggregate / run_report.")
    q = cstr(query).strip().rstrip(";").strip()
    if not re.match(r"^(select|with)\b", q, re.I):
        raise ToolError("Only a single SELECT query is allowed.")
    if SQL_BAD.search(q) or SQL_SYSTEM.search(q):
        raise ToolError("Query not allowed: use one plain SELECT (no ;, comments, variables or write words).")
    for a, b in SQL_TABLES.findall(q):
        table = a or b
        if _blocked(table[3:]):
            raise ToolError(f"Table '{table}' is not available to the assistant.")
    for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", q):
        if _sensitive(word):
            raise ToolError(f"Column '{word}' is restricted for the assistant.")
    limit = max(1, min(cint(limit) or 50, MAX_ROWS))
    if not re.search(r"\blimit\s+\d+(\s*(,|offset)\s*\d+)?\s*$", q, re.I):
        q = f"{q} LIMIT {limit}"
    timeout = max(1, cint(frappe.conf.get("ats_ai_sql_timeout") or 15))

    # Frappe always keeps a transaction open, so "SET TRANSACTION READ ONLY" fails (1568). Instead a new
    # read-only transaction is started (the query is SELECT-only anyway; this is a second safety net).
    frappe.db.rollback()
    try:
        try:
            frappe.db.sql("START TRANSACTION READ ONLY")
        except Exception:
            frappe.db.rollback()
        rows = frappe.db.sql(f"SET STATEMENT max_statement_time={timeout} FOR {q}", as_dict=True)
    except Exception as e:
        raise ToolError(f"SQL error: {cstr(e)[:300]}")
    finally:
        frappe.db.rollback()

    rows = [{k: v for k, v in r.items() if not _sensitive(k)} for r in rows]
    offer("Query result", rows)
    return _jsonable({"returned": len(rows), "rows": rows[:limit],
                      "note": "" if len(rows) <= limit else f"showing {limit} rows"})


# ---------------- employees & general knowledge ----------------

def _resolve_names(doctype, text):
    """Exact names of Department / Branch / Designation that match what the user said.
    'IT' -> 'IT - ATS' (whole word), never 'QUALITY' or 'SECURITY'."""
    text = cstr(text).strip()
    if not text:
        return []
    meta = frappe.get_meta(doctype)
    label_field = {"Department": "department_name", "Branch": "branch", "Designation": "designation_name"}.get(doctype)
    fields = ["name"] + ([label_field] if label_field and meta.get_field(label_field) else [])
    rows = frappe.get_all(doctype, fields=fields, limit_page_length=0)
    low = text.lower()
    # drop filler words: "it department", "daily wages branch", "hr wale"
    low = re.sub(r"\b(department|departments|deptt?|branch|branches|section|designation|wale|wala|walay|ka|ki|ke|"
                 r"mein|main|ke log|staff|employees?)\b", " ", low)
    low = re.sub(r"\s+", " ", low).strip() or text.lower()

    def labels(r):
        out = [cstr(r.name)]
        if len(fields) > 1 and r.get(fields[1]):
            out.append(cstr(r.get(fields[1])))
        out.append(cstr(r.name).split(" - ")[0])  # "IT - ATS" -> "IT"
        return [x.strip().lower() for x in out if x]

    exact = [r.name for r in rows if low in labels(r)]
    if exact:
        return exact
    word = re.compile(r"(?<![a-z0-9])" + re.escape(low) + r"(?![a-z0-9])")
    words = [r.name for r in rows if any(word.search(x) for x in labels(r))]
    if words:
        return words
    if len(low) >= 4:
        part = [r.name for r in rows if any(low in x for x in labels(r))]
        if part:
            return part
    # short forms: "HR" -> "Human Resources", "IT" -> "Information Technology", "QC" -> "Quality Control"
    if 2 <= len(low) <= 5 and " " not in low:
        def initials(x):
            ws = [w for w in re.findall(r"[a-z]+", x.split(" - ")[0]) if w not in ("and", "of", "the")]
            return "".join(w[0] for w in ws) if len(ws) >= 2 else ""
        short = [r.name for r in rows if any(initials(x) == low for x in labels(r))]
        if short:
            return short
    return []


def employee_stats(department=None, branch=None, designation=None, status="Active",
                   group_by=None, list_employees=False):
    """Exact employee count (and optional list) by department / branch / designation."""
    if _blocked("Employee") or not frappe.has_permission("Employee", "read"):
        raise ToolError("You do not have permission to read Employee.")
    meta = frappe.get_meta("Employee")
    filters = {}
    status = cstr(status).strip() or "Active"
    if status.lower() != "all":
        filters["status"] = status
    resolved = {}
    for field, doctype, value in (("department", "Department", department),
                                  ("branch", "Branch", branch),
                                  ("designation", "Designation", designation)):
        if not value:
            continue
        names = _resolve_names(doctype, value)
        if not names:
            options = frappe.get_all(doctype, pluck="name", limit_page_length=60)
            raise ToolError(f"No {doctype} matches '{value}'. Available: {', '.join(options)}")
        filters[field] = ["in", names]
        resolved[field] = names

    group_by = cstr(group_by).strip() or None
    if group_by and (_sensitive(group_by) or not meta.get_field(group_by)):
        raise ToolError(f"Cannot group by '{group_by}'.")
    if not group_by and len(resolved.get("department", [])) > 1:
        group_by = "department"
    fields = ["name", "employee_name"] + _existing_fields(meta, ["department", "designation", "branch"])
    if group_by and group_by not in fields:
        fields.append(group_by)
    rows = frappe.get_list("Employee", filters=filters, fields=fields,
                           order_by="employee_name asc", limit_page_length=MAX_SCAN)
    result = {"status": status, "matched": resolved, "total": len(rows)}
    offer("Employees" + (" - " + ", ".join(sum(resolved.values(), [])) if resolved else ""), rows,
          ["name", "employee_name"] + [f for f in ("department", "designation", "branch") if f in fields])
    if group_by:
        groups = {}
        for r in rows:
            key = cstr(r.get(group_by)) or "(not set)"
            groups[key] = groups.get(key, 0) + 1
        result["by_" + group_by] = dict(sorted(groups.items(), key=lambda x: -x[1]))
    if cint(list_employees):
        result["employees"] = [{k: r.get(k) for k in fields} for r in rows[:MAX_ROWS]]
        if len(rows) > MAX_ROWS:
            result["note"] = f"showing {MAX_ROWS} of {len(rows)} employees"
    return _jsonable(result)


WIKI_API = "https://{lang}.wikipedia.org/w/api.php"


def web_lookup(query, lang="en"):
    """General knowledge from Wikipedia (current office holders, countries, definitions...).
    Never used for company data."""
    if frappe.conf.get("ats_ai_disable_web"):
        raise ToolError("Web lookup is switched off on this site.")
    import requests

    query = cstr(query).strip()[:200]
    if len(query) < 2:
        raise ToolError("Give a search text.")
    lang = "en"  # English Wikipedia only: the Urdu one is often years out of date (old office holders)
    url = WIKI_API.format(lang=lang)
    headers = {"User-Agent": "ATS-Assistant/1.0 (ERP chat assistant)"}
    try:
        found = requests.get(url, params={"action": "query", "list": "search", "srsearch": query,
                                          "srlimit": 3, "format": "json"}, headers=headers, timeout=12).json()
        titles = [h["title"] for h in (found.get("query") or {}).get("search", [])][:3]
        if not titles:
            return {"results": [], "note": "Nothing found on Wikipedia."}
        pages = requests.get(url, params={"action": "query", "prop": "extracts|info", "inprop": "url",
                                          "exintro": 1, "explaintext": 1, "exlimit": 3, "exchars": 1500,
                                          "titles": "|".join(titles), "redirects": 1, "format": "json"},
                             headers=headers, timeout=12).json()
    except Exception as e:
        raise ToolError(f"Wikipedia could not be reached: {cstr(e)[:150]}")
    out = []
    for page in ((pages.get("query") or {}).get("pages") or {}).values():
        if page.get("extract"):
            out.append({"title": page.get("title"), "summary": page["extract"][:1500],
                        "url": page.get("fullurl", "")})
    return {"source": "Wikipedia", "results": out,
            "note": "Use these facts (they are newer than your own knowledge) and mention Wikipedia."}


# ---------------- ready-made HR tools (standard HRMS DocTypes only) ----------------

def _readable(doctype):
    return frappe.db.exists("DocType", doctype) and not _blocked(doctype) and frappe.has_permission(doctype, "read")


def _hhmm(value):
    return get_datetime(value).strftime("%I:%M %p") if value else ""


def _seconds(value):
    """Shift start time (timedelta / 'HH:MM:SS') -> seconds after midnight."""
    if value is None:
        return None
    if hasattr(value, "total_seconds"):
        return int(value.total_seconds())
    parts = [int(float(x)) for x in cstr(value).split(":")[:3]] + [0, 0]
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def attendance_summary(date=None, department=None, branch=None, show=None, min_hours=None, limit=None):
    """Who is present / absent / late / on leave on one day, with department-wise counts."""
    if not _readable("Employee"):
        raise ToolError("You do not have permission to read Employee.")
    day = getdate(date) if date else getdate(nowdate())
    meta = frappe.get_meta("Employee")
    filters = {"status": "Active"}
    resolved = {}
    for field, doctype, value in (("department", "Department", department), ("branch", "Branch", branch)):
        if value:
            try:
                names = _resolve_names(doctype, value)
            except ToolError:
                if doctype != "Designation":
                    raise
                names = []
            if not names:
                if doctype == "Designation":
                    resolved["not_found"] = (f"No designation '{value}' in this ERP: these are COMPANY averages. "
                                             "Use 'Avg ... per employee' for the new staff and say so.")
                    continue
                raise ToolError(f"No {doctype} matches '{value}'.")
            filters[field] = ["in", names]
            resolved[field] = names
    fields = ["name", "employee_name"] + _existing_fields(meta, ["department", "designation", "default_shift", "company"])
    emps = {e.name: e for e in frappe.get_list("Employee", filters=filters, fields=fields, limit_page_length=MAX_SCAN)}
    ids = list(emps)
    result = {"date": str(day), "weekday": day.strftime("%A"), "matched": resolved, "active_employees": len(ids)}
    if not ids:
        return result

    # holiday?
    try:
        company = next((e.get("company") for e in emps.values() if e.get("company")), None) \
            or frappe.defaults.get_user_default("Company")
        holiday_list = frappe.get_cached_value("Company", company, "default_holiday_list") if company else None
        if holiday_list:
            holiday = frappe.db.get_value("Holiday", {"parent": holiday_list, "holiday_date": day}, "description")
            if holiday is not None:
                result["holiday"] = frappe.utils.strip_html(cstr(holiday)) or "Holiday"
    except Exception:
        pass

    # punches (machine check-ins)
    punches = {}
    punch_shift = {}
    if _readable("Employee Checkin"):
        c_meta = frappe.get_meta("Employee Checkin")
        has_start = bool(c_meta.get_field("shift_start"))
        c_fields = ["employee", "time", "log_type"] + _existing_fields(c_meta, ["shift", "shift_start"])
        # night shifts: a punch belongs to the day its shift STARTED (shift_start, filled by HRMS), so the
        # morning check-out of last night's shift does not make someone "present" today
        window = [f"{add_days(day, -1)} 12:00:00", f"{add_days(day, 1)} 12:00:00"] if has_start \
            else [f"{day} 00:00:00", f"{day} 23:59:59"]
        for c in frappe.get_list("Employee Checkin",
                                 filters={"employee": ["in", ids], "time": ["between", window]},
                                 fields=c_fields, order_by="time asc", limit_page_length=MAX_SCAN):
            belongs = getdate(c.get("shift_start")) if c.get("shift_start") else getdate(c.time)
            if belongs != day:
                continue
            if c.get("shift") and c.employee not in punch_shift:
                punch_shift[c.employee] = c.shift
            d = punches.setdefault(c.employee, {"first_in": None, "last_out": None})
            if c.log_type == "OUT":
                d["last_out"] = c.time
            elif c.log_type == "IN":
                d["first_in"] = d["first_in"] or c.time
            else:  # no IN/OUT on the machine: first punch = in, last punch = out
                d["first_in"] = d["first_in"] or c.time
                d["last_out"] = c.time

    # attendance records (marked later in the day / for past days)
    att = {}
    dup_att = set()
    if _readable("Attendance"):
        a_meta = frappe.get_meta("Attendance")
        a_fields = ["name", "employee", "status"] + _existing_fields(a_meta, ["late_entry", "early_exit", "leave_type"])
        for a in frappe.get_list("Attendance", filters={"employee": ["in", ids], "attendance_date": day, "docstatus": 1},
                                 fields=a_fields, limit_page_length=MAX_SCAN):
            # two attendance records on one day (e.g. Present for one shift, Absent for another): the employee
            # did come, so a Present / Half Day / WFH / On Leave record wins over Absent
            if a.employee in att:
                dup_att.add(a.employee)
                if a.status == "Absent":
                    continue
            att[a.employee] = a

    on_leave = {e for e, a in att.items() if a.status == "On Leave"}
    if _readable("Leave Application"):
        on_leave |= set(frappe.get_list("Leave Application",
                                        filters={"employee": ["in", ids], "status": "Approved", "docstatus": 1,
                                                 "from_date": ["<=", day], "to_date": [">=", day]},
                                        pluck="employee", limit_page_length=MAX_SCAN))
    everyone = set(ids)
    present = (set(punches) | {e for e, a in att.items() if a.status in ("Present", "Half Day", "Work From Home")}) & everyone
    on_leave = (on_leave & everyone) - present
    absent = set(ids) - present - on_leave
    # attendance says Absent although the machine has punches for this day's shift (check these records)
    marked_absent = {e for e, a in att.items() if a.status == "Absent"} & set(punches) & everyone
    # the ones that really did BOTH a check-in and a check-out (optionally at least min_hours apart)
    both = {e for e in marked_absent if punches[e]["first_in"] and punches[e]["last_out"]}
    gap_min = {e: int((get_datetime(punches[e]["last_out"]) - get_datetime(punches[e]["first_in"])).total_seconds()
                      // 60) for e in both}
    double = {e for e in both if gap_min[e] < 15}
    if flt(min_hours) > 0:
        in_and_out = {e for e in both if gap_min[e] >= flt(min_hours) * 60}
    else:
        in_and_out = both

    # late: attendance flag, otherwise first punch after shift start + grace
    late = {e for e, a in att.items() if cint(a.get("late_entry"))} & present
    shift_cache = {}
    for e in present - late:
        shift = punch_shift.get(e) or emps[e].get("default_shift")
        first_in = (punches.get(e) or {}).get("first_in")
        if not shift or not first_in:
            continue
        if shift not in shift_cache:
            row = frappe.db.get_value("Shift Type", shift, ["start_time", "late_entry_grace_period"], as_dict=True) or {}
            start = _seconds(row.get("start_time"))
            shift_cache[shift] = None if start is None else start + cint(row.get("late_entry_grace_period")) * 60
        limit = shift_cache[shift]
        t = get_datetime(first_in)
        if limit is not None and t.hour * 3600 + t.minute * 60 + t.second > limit:
            late.add(e)

    result.update({"present": len(present), "absent": len(absent), "on_leave": len(on_leave), "late": len(late & present),
                   "marked_absent_with_punch": len(marked_absent)})
    if dup_att:
        result["two_attendance_records_same_day"] = len(dup_att & everyone)
    if show and cstr(show).strip().lower() == "absent_with_punch":
        result["absent_with_punch_counts"] = {
            "check_in_and_check_out": len(in_and_out),
            "of_these_double_punch_within_15_min": len(double & in_and_out),
            "only_check_in_no_check_out": len({e for e in marked_absent if not punches[e]["last_out"]}),
            "only_check_out_no_check_in": len({e for e in marked_absent if not punches[e]["first_in"]}),
        }
        if flt(min_hours) > 0:
            result["absent_with_punch_counts"]["min_hours"] = flt(min_hours)
        result["answer_rule"] = ("FINAL: absent_with_punch_list = employees marked Absent although they did a "
                                 "check-in AND a check-out for this day's shift (night shift check-out is the next "
                                 "morning). Answer from this list and these counts; mention the double punches and "
                                 "the only-in / only-out counts. Do not query Attendance in_time / out_time.")
    if not resolved.get("department") or len(resolved["department"]) > 1:
        by_dept = {}
        for e, emp in emps.items():
            g = by_dept.setdefault(cstr(emp.get("department")) or "(not set)", {"present": 0, "absent": 0, "on_leave": 0})
            g["present" if e in present else "on_leave" if e in on_leave else "absent"] += 1
        result["by_department"] = dict(sorted(by_dept.items(), key=lambda x: -x[1]["present"])[:40])

    if result.get("by_department"):
        offer(f"Attendance by department - {day}",
              [{"Department": k, "Present": v["present"], "Absent": v["absent"], "On Leave": v["on_leave"]}
               for k, v in result["by_department"].items()])
    groups = {"present": present, "absent": absent, "late": late & present, "on_leave": on_leave,
              "absent_with_punch": in_and_out}
    show = cstr(show).strip().lower()
    if show in groups:
        rows = []
        for e in sorted(groups[show], key=lambda x: cstr(emps[x].get("employee_name"))):
            p = punches.get(e) or {}
            row = {"employee": e, "name": emps[e].get("employee_name"), "department": emps[e].get("department"),
                   "check_in": _hhmm(p.get("first_in")), "check_out": _hhmm(p.get("last_out"))}
            if show == "absent_with_punch":
                row["attendance"] = att[e].get("name")
                gap = None
                if p.get("first_in") and p.get("last_out"):
                    gap = int((get_datetime(p["last_out"]) - get_datetime(p["first_in"])).total_seconds() // 60)
                row["minutes_in_to_out"] = gap
                row["note"] = ("in and out within 15 min (double punch?)" if gap is not None and gap < 15
                               else "check-in and check-out")
            rows.append(row)
        result[show + "_list"] = rows[:MAX_ROWS]
        offer(f"{show.replace('_', ' ').title()} - {day}", rows)
        if len(rows) > MAX_ROWS:
            result["note"] = f"showing {MAX_ROWS} of {len(rows)}"
    result["counting_rule"] = ("present = machine check-in for this day's shift (night shift punches count for the "
                               "day the shift started) or attendance Present / Half Day / Work From Home; "
                               "on_leave = approved leave; absent = the rest of the active employees; "
                               "marked_absent_with_punch = attendance is Absent but the machine has punches for this "
                               "day's shift (the night shift check-out is the next morning); list them with "
                               "show = absent_with_punch, never with Attendance in_time / out_time")
    return _jsonable(result)


def leave_balance(employee, leave_type=None, date=None):
    """Remaining leaves of one employee (all leave types, or one)."""
    if not _readable("Leave Allocation"):
        raise ToolError("You do not have permission to read leave data.")
    emp = cstr(employee).strip()
    if not frappe.db.exists("Employee", emp):
        found = search_records(emp, doctype="Employee", limit=5).get("matches") or []
        if len(found) != 1:
            return {"error": "Please say which employee exactly.", "candidates": found}
        emp = found[0]["name"]
    if not frappe.has_permission("Employee", "read", emp):
        raise ToolError("You do not have permission for this employee.")
    day = getdate(date) if date else getdate(nowdate())
    allocations = frappe.get_list("Leave Allocation",
                                  filters={"employee": emp, "docstatus": 1, "from_date": ["<=", day], "to_date": [">=", day]},
                                  fields=["leave_type", "total_leaves_allocated", "from_date", "to_date"],
                                  limit_page_length=50)
    if leave_type:
        allocations = [a for a in allocations if cstr(leave_type).lower() in cstr(a.leave_type).lower()]
    latest_note = ""
    if not allocations and not date:
        # nothing running today (e.g. 1 January, before the new year's allocation is made): show the latest
        # allocation of each leave type, with its balance on its last day, instead of "no allocation"
        older = frappe.get_list("Leave Allocation",
                                filters={"employee": emp, "docstatus": 1, "to_date": ["<", day]},
                                fields=["leave_type", "total_leaves_allocated", "from_date", "to_date"],
                                order_by="to_date desc", limit_page_length=50)
        seen_types = set()
        for a in older:
            if a.leave_type in seen_types:
                continue
            if leave_type and cstr(leave_type).lower() not in cstr(a.leave_type).lower():
                continue
            seen_types.add(a.leave_type)
            allocations.append(a)
        if allocations:
            latest_note = (f"No allocation is running on {day} (the new period's allocation is not made yet). "
                           "These are the LATEST allocations, with the balance on their last day: say so.")
    try:
        from hrms.hr.doctype.leave_application.leave_application import get_leave_balance_on
    except Exception:
        get_leave_balance_on = None
    out = []
    for a in allocations:
        balance = None
        on_day = day if getdate(a.to_date) >= day else getdate(a.to_date)
        if get_leave_balance_on:
            try:
                balance = get_leave_balance_on(emp, a.leave_type, on_day)
            except Exception:
                balance = None
        if balance is None and frappe.db.exists("DocType", "Leave Ledger Entry"):
            balance = frappe.db.sql(
                """select sum(leaves) from `tabLeave Ledger Entry` where employee=%s and leave_type=%s
                   and docstatus=1 and is_expired=0 and from_date<=%s and to_date>=%s""",
                (emp, a.leave_type, a.to_date, a.from_date))[0][0]
        row = {"leave_type": a.leave_type, "allocated": flt(a.total_leaves_allocated),
               "balance": flt(balance), "period": f"{a.from_date} to {a.to_date}"}
        # where the allocated leaves went: taken (approved Leave Applications) + encashed (Leave Encashment,
        # Draft or Submitted) + left = allocated
        if _readable("Leave Application"):
            taken = frappe.get_list("Leave Application",
                                    filters={"employee": emp, "leave_type": a.leave_type, "docstatus": 1,
                                             "status": "Approved", "from_date": ["<=", a.to_date],
                                             "to_date": [">=", a.from_date]},
                                    fields=["name", "from_date", "to_date", "total_leave_days"], limit_page_length=100)
            row["taken"] = flt(sum(flt(x.total_leave_days) for x in taken))
            row["taken_list"] = [{"name": x.name, "from": str(x.from_date), "to": str(x.to_date),
                                  "days": flt(x.total_leave_days)} for x in taken]
        if _readable("Leave Encashment"):
            e_meta = frappe.get_meta("Leave Encashment")
            days_f = next((f for f in ("encashment_days", "encashable_days", "actual_encashable_days")
                           if e_meta.has_field(f)), None)
            if days_f:
                enc = frappe.get_list("Leave Encashment",
                                      filters={"employee": emp, "leave_type": a.leave_type, "docstatus": ["!=", 2],
                                               "encashment_date": ["between", [a.from_date, a.to_date]]},
                                      fields=["name", "docstatus", f"{days_f} as days"], limit_page_length=20)
                row["encashed"] = flt(sum(flt(x.days) for x in enc))
                row["encashment_list"] = [{"name": x.name, "days": flt(x.days),
                                           "status": "Draft" if x.docstatus == 0 else "Submitted"} for x in enc]
        if "taken" in row or "encashed" in row:
            row["left_after_taken_and_encashed"] = flt(row["allocated"] - row.get("taken", 0) - row.get("encashed", 0))
            row["how_to_read"] = ("allocated = taken (approved leave applications) + encashed (leave encashment, "
                                  "Draft counts too) + left_after_taken_and_encashed; use these, not a guess")
        out.append(row)
    return _jsonable({"employee": emp, "employee_name": frappe.db.get_value("Employee", emp, "employee_name"),
                      "date": str(day), "leaves": out,
                      "note": latest_note if out else "No leave allocation found for this employee."})


def missing_checkout(date=None, from_date=None, to_date=None, department=None, branch=None, employee=None):
    """Employees who punched IN but have no check-out (OUT) for a day or a date range (max 31 days)."""
    if not _readable("Employee") or not _readable("Employee Checkin"):
        raise ToolError("You do not have permission to read check-ins.")
    today = getdate(nowdate())
    if from_date or to_date:
        start = getdate(from_date or to_date)
        end = getdate(to_date or from_date)
    else:
        start = end = getdate(date) if date else today
    if start > end:
        start, end = end, start
    end = min(end, today)
    if (end - start).days > 30:
        raise ToolError("Please ask for 31 days or less.")

    # which employees
    filters = {}
    resolved = {}
    for field, doctype, value in (("department", "Department", department), ("branch", "Branch", branch)):
        if value:
            try:
                names = _resolve_names(doctype, value)
            except ToolError:
                if doctype != "Designation":
                    raise
                names = []
            if not names:
                if doctype == "Designation":
                    resolved["not_found"] = (f"No designation '{value}' in this ERP: these are COMPANY averages. "
                                             "Use 'Avg ... per employee' for the new staff and say so.")
                    continue
                raise ToolError(f"No {doctype} matches '{value}'.")
            filters[field] = ["in", names]
            resolved[field] = names
    if employee:
        emp_id = cstr(employee).strip()
        if not frappe.db.exists("Employee", emp_id):
            found = search_records(emp_id, doctype="Employee", limit=5).get("matches") or []
            if len(found) != 1:
                return {"error": "Please say which employee exactly.", "candidates": found}
            emp_id = found[0]["name"]
        filters["name"] = emp_id
        resolved["employee"] = emp_id
    meta = frappe.get_meta("Employee")
    fields = ["name", "employee_name"] + _existing_fields(meta, ["department", "default_shift"])
    emps = {e.name: e for e in frappe.get_list("Employee", filters=filters, fields=fields, limit_page_length=MAX_SCAN)}
    if not emps:
        return {"from_date": str(start), "to_date": str(end), "matched": resolved, "missing_checkout": 0}

    # punches: from the evening before the first day (night shifts) to the next noon after the last day
    c_meta = frappe.get_meta("Employee Checkin")
    c_fields = ["employee", "time", "log_type"] + _existing_fields(c_meta, ["shift"])
    c_filters = {"time": ["between", [f"{add_days(start, -1)} 12:00:00", f"{add_days(end, 1)} 14:00:00"]]}
    if filters:
        c_filters["employee"] = ["in", list(emps)]
    punches = {}
    for c in frappe.get_list("Employee Checkin", filters=c_filters, fields=c_fields,
                             order_by="time asc", limit_page_length=MAX_SCAN * 3):
        if c.employee in emps:
            punches.setdefault(c.employee, []).append(c)

    shifts = {}

    def shift_times(name):
        if not name:
            return None
        if name not in shifts:
            row = frappe.db.get_value("Shift Type", name, ["start_time", "end_time"], as_dict=True) or {}
            s, e = _seconds(row.get("start_time")), _seconds(row.get("end_time"))
            shifts[name] = None if s is None or e is None else (s, e)
        return shifts[name]

    now = get_datetime(frappe.utils.now_datetime())
    rows, still_on_duty = [], 0
    for emp, plist in punches.items():
        info = emps[emp]
        day = start
        while day <= end:
            base = get_datetime(f"{day} 00:00:00")
            shift = next((p.get("shift") for p in plist if p.get("shift") and getdate(p.time) == day), None) \
                or info.get("default_shift")
            st = shift_times(shift)
            night = bool(st and st[1] <= st[0])
            if night:  # e.g. 20:00 -> 08:00: the check-out is on the next morning
                w_start = base + timedelta(seconds=st[0] - 3 * 3600)
                w_end = base + timedelta(days=1, seconds=st[1] + 5 * 3600)
                shift_end = base + timedelta(days=1, seconds=st[1])
            else:
                w_start = base
                w_end = base + timedelta(days=1)
                shift_end = base + timedelta(seconds=st[1]) if st else \
                    base + timedelta(hours=20)
            day_p = [p for p in plist if w_start <= get_datetime(p.time) < w_end]
            day_after = add_days(day, 1)
            if day_p:
                # punches within 10 minutes of each other are one punch (double tap on the machine)
                distinct = [day_p[0]]
                for p in day_p[1:]:
                    if (get_datetime(p.time) - get_datetime(distinct[-1].time)).total_seconds() > 600:
                        distinct.append(p)
                typed = [p for p in day_p if p.log_type in ("IN", "OUT")]
                if typed:
                    missing = typed[-1].log_type == "IN"
                else:
                    missing = len(distinct) == 1
                if missing and now < shift_end + timedelta(minutes=30):
                    still_on_duty += 1  # the duty is not over yet: not missing (yet)
                elif missing:
                    first_in = next((p for p in day_p if p.log_type == "IN"), day_p[0])
                    rows.append({"Employee": emp, "Name": info.get("employee_name"),
                                 "Department": info.get("department"), "Date": str(day),
                                 "Check In": _hhmm(first_in.time), "Last Punch": _hhmm(day_p[-1].time),
                                 "Punches": len(distinct), "Shift": shift or ""})
            day = day_after

    rows.sort(key=lambda r: (r["Date"], cstr(r["Department"]), cstr(r["Name"])))
    result = {"from_date": str(start), "to_date": str(end), "matched": resolved,
              "missing_checkout": len(rows), "employees": len({r["Employee"] for r in rows})}
    if still_on_duty:
        result["still_on_duty_not_counted"] = still_on_duty
    by_dept = {}
    for r in rows:
        k = cstr(r["Department"]) or "(not set)"
        by_dept[k] = by_dept.get(k, 0) + 1
    if by_dept:
        result["by_department"] = dict(sorted(by_dept.items(), key=lambda x: -x[1])[:30])
    if start != end:
        per_emp = {}
        for r in rows:
            g = per_emp.setdefault(r["Employee"], {"Employee": r["Employee"], "Name": r["Name"],
                                                   "Department": r["Department"], "Days": 0})
            g["Days"] += 1
        top = sorted(per_emp.values(), key=lambda x: -x["Days"])
        result["most_often"] = top[:10]
        offer(f"Missing check-out by employee {start} to {end}", top)
    title = f"Missing check-out {start}" + ("" if start == end else f" to {end}")
    offer(title, rows)
    result["list"] = [{k: r[k] for k in ("Employee", "Name", "Department", "Date", "Check In")} for r in rows[:25]]
    if len(rows) > 25:
        result["note"] = f"showing 25 of {len(rows)}; the full list is under the answer (View all)"
    result["rule"] = ("missing check-out = the employee punched in but there is no OUT punch after the last IN "
                      "(machines without IN/OUT: only one punch that day). Night shifts are checked up to the "
                      "next morning. Today's employees whose shift has not ended yet are not counted.")
    return _jsonable(result)


# ---------------- what-if (read-only calculations) ----------------

PAYROLL_FIELDS = {  # Salary Slip field -> label (only the ones that exist on this site are used)
    "gross_pay": "Gross Pay", "net_pay": "Net Pay", "total_deduction": "Total Deduction",
    "custom_overtime_amount": "Overtime Amount", "custom_overtime_hours": "Overtime Hours",
    "custom_allowance": "Allowance", "custom_income_tax_amount": "Income Tax",
    "custom_less_duty_hours_amount": "Less Duty Hours Amount", "payment_days": "Payment Days",
}
RATE_FIELDS = {"custom_overtime_rate": "Avg Overtime Rate", "custom_per_day_rate": "Avg Per Day Rate",
               "custom_duty_hours": "Avg Duty Hours"}


def payroll_baseline(month=None, department=None, branch=None, designation=None, employment_type=None,
                     group_by=None):
    """Current salary numbers (from submitted salary slips) to base a what-if calculation on."""
    if not _allow_salary() and not _allow_sensitive():
        raise ToolError("Salary data is closed for the assistant on this site.")
    if not _readable("Salary Slip"):
        raise ToolError("You do not have permission to read salary slips.")
    meta = frappe.get_meta("Salary Slip")
    filters = {"docstatus": 1}
    if month:
        m = getdate(cstr(month)[:7] + "-01")
    else:
        last = frappe.get_list("Salary Slip", filters={"docstatus": 1}, pluck="start_date",
                               order_by="start_date desc", limit_page_length=1)
        if not last:
            return _employee_pay_baseline(department, branch, designation, employment_type, group_by)
        m = getdate(last[0]).replace(day=1)
    end = add_days(getdate(f"{m.year + (m.month == 12)}-{(m.month % 12) + 1:02d}-01"), -1)
    filters["start_date"] = ["between", [m, end]]
    resolved = {}
    for field, doctype, value in (("department", "Department", department), ("branch", "Branch", branch),
                                  ("designation", "Designation", designation)):
        if value:
            try:
                names = _resolve_names(doctype, value)
            except ToolError:
                if doctype != "Designation":
                    raise
                names = []
            if not names:
                if doctype == "Designation":
                    resolved["not_found"] = (f"No designation '{value}' in this ERP: these are COMPANY averages. "
                                             "Use 'Avg ... per employee' for the new staff and say so.")
                    continue
                raise ToolError(f"No {doctype} matches '{value}'.")
            if meta.has_field(field):
                filters[field] = ["in", names]
                resolved[field] = names
    sums = [f for f in PAYROLL_FIELDS if meta.has_field(f)]
    rates = [f for f in RATE_FIELDS if meta.has_field(f)]
    extra = [f for f in ("department", "designation", "branch", "employee") if meta.has_field(f)]
    slips = frappe.get_list("Salary Slip", filters=filters, fields=["name"] + extra + sums + rates,
                            limit_page_length=MAX_SCAN)
    if employment_type:
        types = {e.name: cstr(e.employment_type).lower() for e in frappe.get_list(
            "Employee", filters={"name": ["in", list({s.employee for s in slips})]},
            fields=["name", "employment_type"], limit_page_length=0)} if slips else {}
        slips = [s for s in slips if cstr(employment_type).lower() in types.get(s.employee, "")]
        resolved["employment_type"] = employment_type

    def summary(items):
        out = {"employees": len({s.get("employee") or s.name for s in items}), "slips": len(items)}
        for f in sums:
            out[PAYROLL_FIELDS[f]] = round(sum(flt(s.get(f)) for s in items), 2)
        for f in rates:
            vals = [flt(s.get(f)) for s in items if flt(s.get(f))]
            out[RATE_FIELDS[f]] = round(sum(vals) / len(vals), 2) if vals else 0
        if out["employees"]:
            for f in ("gross_pay", "net_pay", "custom_overtime_amount", "custom_overtime_hours"):
                if f in sums:
                    out["Avg " + PAYROLL_FIELDS[f] + " per employee"] = round(
                        out[PAYROLL_FIELDS[f]] / out["employees"], 2)
        return out

    if not slips and not (department or branch or employment_type) and not resolved.get("designation"):
        return _employee_pay_baseline(department, branch, designation, employment_type, group_by)
    result = {"month": m.strftime("%B %Y"), "matched": resolved, "total": summary(slips),
              "note": "Totals of submitted salary slips of this month. Use these as the CURRENT numbers."}
    group = cstr(group_by).strip().lower()
    if group in ("department", "designation", "branch") and group in extra:
        groups = {}
        for s in slips:
            groups.setdefault(cstr(s.get(group)) or "(not set)", []).append(s)
        rows = []
        for k, items in sorted(groups.items(), key=lambda x: -len(x[1])):
            row = {group.title(): k}
            row.update(summary(items))
            rows.append(row)
        result["by_" + group] = rows[:30]
        offer(f"Payroll {m.strftime('%b %Y')} by {group}", rows)
    return _jsonable(result)



EMPLOYEE_PAY_FIELDS = {"custom_gross_salary": "Gross Salary", "custom_basic_pay": "Basic Pay",
                       "custom_basic_salary": "Basic Salary", "ctc": "CTC (yearly)"}


def _employee_pay_baseline(department=None, branch=None, designation=None, employment_type=None, group_by=None):
    """No salary slips yet: base the what-if on the pay saved on the Employee records."""
    meta = frappe.get_meta("Employee")
    fields = [f for f in EMPLOYEE_PAY_FIELDS if meta.has_field(f)]
    if not fields:
        raise ToolError("No submitted salary slips and no pay field on the Employee records. Tell the user the "
                        "current salary numbers are not in the ERP yet, so the what-if cannot be worked out.")
    filters = {"status": "Active"}
    resolved = {}
    for field, doctype, value in (("department", "Department", department), ("branch", "Branch", branch),
                                  ("designation", "Designation", designation)):
        if value:
            try:
                names = _resolve_names(doctype, value)
            except ToolError:
                if doctype != "Designation":
                    raise
                names = []
            if not names:
                if doctype == "Designation":
                    resolved["not_found"] = (f"No designation '{value}' in this ERP: these are COMPANY averages. "
                                             "Use 'Avg ... per employee' for the new staff and say so.")
                    continue
                raise ToolError(f"No {doctype} matches '{value}'.")
            filters[field] = ["in", names]
            resolved[field] = names
    if employment_type:
        filters["employment_type"] = ["like", f"%{employment_type}%"]
        resolved["employment_type"] = employment_type
    extra = [f for f in ("department", "designation", "branch") if meta.has_field(f)]
    if not _readable("Employee"):
        raise ToolError("You do not have permission to read Employee.")
    emps = frappe.get_list("Employee", filters=filters, fields=["name"] + extra + fields, limit_page_length=MAX_SCAN)

    def summary(items):
        out = {"employees": len(items)}
        for f in fields:
            vals = [flt(e.get(f)) for e in items if flt(e.get(f))]
            label = EMPLOYEE_PAY_FIELDS[f]
            out[label + " total"] = round(sum(vals), 2)
            out["Avg " + label + " per employee"] = round(sum(vals) / len(vals), 2) if vals else 0
            out[label + " filled for"] = len(vals)
            if f == "ctc" and vals:
                out["Avg monthly CTC per employee"] = round(sum(vals) / len(vals) / 12, 2)
        return out

    result = {"source": "Employee records (no submitted salary slips yet)", "matched": resolved,
              "total": summary(emps),
              "note": "There are no submitted salary slips, so these are the pay amounts saved on Active Employee "
                      "records. Tell the user the numbers come from the employee records, not from payroll. "
                      "CTC is yearly; monthly = CTC / 12."}
    group = cstr(group_by).strip().lower()
    if group in extra:
        groups = {}
        for e in emps:
            groups.setdefault(cstr(e.get(group)) or "(not set)", []).append(e)
        rows = []
        for k, items in sorted(groups.items(), key=lambda x: -len(x[1])):
            row = {group.title(): k}
            row.update(summary(items))
            rows.append(row)
        result["by_" + group] = rows[:30]
    return _jsonable(result)


def stock_balance(item=None, warehouse=None):
    """Stock in hand (Bin) of one item (found by code or name) or of all items, warehouse-wise."""
    if not _readable("Bin"):
        raise ToolError("You do not have permission to read stock.")
    filters = {}
    found = []
    if item:
        text = cstr(item).strip()
        if frappe.db.exists("Item", text):
            found = [text]
        else:
            like = f"%{text}%"
            found = frappe.get_all("Item", filters=[["item_name", "like", like]], or_filters=None, pluck="name",
                                   limit_page_length=50) or frappe.get_all("Item", filters=[["name", "like", like]],
                                                                            pluck="name", limit_page_length=50)
        if not found:
            return {"item": text, "found": 0, "note": f"No item matches '{text}'. Ask the user for the item code."}
        filters["item_code"] = ["in", found]
    if warehouse:
        wh = frappe.get_all("Warehouse", filters=[["name", "like", f"%{cstr(warehouse).strip()}%"]], pluck="name",
                            limit_page_length=50)
        if not wh:
            return {"warehouse": warehouse, "note": f"No warehouse matches '{warehouse}'."}
        filters["warehouse"] = ["in", wh]
    rows = frappe.get_list("Bin", filters=filters, fields=["item_code", "warehouse", "actual_qty", "reserved_qty",
                           "projected_qty", "stock_value", "stock_uom"], limit_page_length=MAX_SCAN)
    rows = [r for r in rows if flt(r.actual_qty) or flt(r.projected_qty)]
    names = {}
    if rows:
        for r in frappe.get_all("Item", filters={"name": ["in", list({r.item_code for r in rows})]},
                                fields=["name", "item_name"], limit_page_length=0):
            names[r.name] = r.item_name
    by_item = {}
    for r in rows:
        g = by_item.setdefault(r.item_code, {"item_code": r.item_code, "item_name": names.get(r.item_code, ""),
                                              "uom": r.stock_uom, "actual_qty": 0, "projected_qty": 0,
                                              "stock_value": 0, "warehouses": 0})
        g["actual_qty"] += flt(r.actual_qty)
        g["projected_qty"] += flt(r.projected_qty)
        g["stock_value"] += flt(r.stock_value)
        g["warehouses"] += 1
    items = sorted(by_item.values(), key=lambda x: -x["actual_qty"])
    offer("Stock by warehouse", [{"Item": r.item_code, "Item Name": names.get(r.item_code, ""),
                                  "Warehouse": r.warehouse, "Qty": flt(r.actual_qty), "UOM": r.stock_uom,
                                  "Projected": flt(r.projected_qty), "Value": flt(r.stock_value)} for r in rows],
          doctype=None)
    return _jsonable({"items_matched": len(found) if item else None, "items_in_stock": len(items),
                      "items": [{k: (round(v, 2) if isinstance(v, float) else v) for k, v in x.items()}
                                for x in items[:15]],
                      "note": "" if items else "No stock found for this item / warehouse."})


SALES_GROUPS = ("territory", "customer_group", "customer", "cost_center", "company", "set_warehouse")


def sales_baseline(days=90, group_by="territory", place=None):
    """Typical SALES (submitted Sales Invoices) of the last N days: total, average per day and per weekday,
    last 7 days, and the share of each territory / customer group / customer ... Start of every sales what-if."""
    if not _readable("Sales Invoice"):
        raise ToolError("You do not have permission to read Sales Invoices.")
    days = max(7, min(cint(days) or 90, 730))
    end = add_days(getdate(nowdate()), -1)
    start = add_days(end, -(days - 1))
    meta = frappe.get_meta("Sales Invoice")
    groups = [g for g in SALES_GROUPS if meta.has_field(g)]
    fields = ["name", "posting_date", "grand_total"] + groups
    filters = {"docstatus": 1, "posting_date": ["between", [start, end]]}
    if meta.has_field("is_return"):
        filters["is_return"] = 0
    rows = frappe.get_list("Sales Invoice", filters=filters, fields=fields, limit_page_length=MAX_SCAN * 3)
    if not rows:
        return {"from": str(start), "to": str(end), "invoices": 0,
                "note": "No submitted sales invoices in this period: sales are not recorded in this ERP "
                        "(or under another document). Say so plainly; do not invent sales numbers."}
    matched = None
    if place:
        p = cstr(place).strip().lower()
        hits = {g: [r for r in rows if p in cstr(r.get(g)).lower()] for g in groups}
        best = max(hits, key=lambda g: len(hits[g])) if hits else None
        if best and hits[best]:
            amt = sum(flt(r.grand_total) for r in hits[best])
            matched = {"field": best, "values": sorted({cstr(r.get(best)) for r in hits[best]})[:10],
                       "invoices": len(hits[best]), "total": round(amt, 2), "avg_per_day": round(amt / days, 2)}
        else:
            matched = {"not_found": f"'{place}' is not in {', '.join(groups)} of any invoice. Ask the user how "
                                    "this place is recorded (territory, customer, cost center ...)."}
    total = sum(flt(r.grand_total) for r in rows)
    by_weekday = {}
    for r in rows:
        wd = getdate(r.posting_date).strftime("%A")
        by_weekday[wd] = by_weekday.get(wd, 0) + flt(r.grand_total)
    weeks = max(1, days / 7)
    week_from = add_days(end, -6)
    result = {
        "from": str(start), "to": str(end), "days": days, "invoices": len(rows),
        "total": round(total, 2), "avg_per_day": round(total / days, 2),
        "avg_per_weekday": {k: round(v / weeks, 2) for k, v in by_weekday.items()},
        "today": getdate(nowdate()).strftime("%A"),
        "last_7_days": round(sum(flt(r.grand_total) for r in rows if getdate(r.posting_date) >= week_from), 2),
    }
    g = cstr(group_by).strip().lower()
    if g in groups:
        agg = {}
        for r in rows:
            k = cstr(r.get(g)) or "(not set)"
            agg[k] = agg.get(k, 0) + flt(r.grand_total)
        top = sorted(agg.items(), key=lambda x: -x[1])
        result["by_" + g] = [{"name": k, "total": round(v, 2), "avg_per_day": round(v / days, 2),
                              "share_pct": round(v / total * 100, 1) if total else 0} for k, v in top[:12]]
        offer(f"Sales by {g} ({start} to {end})",
              [{g.replace("_", " ").title(): k, "Total": round(v, 2), "Avg per day": round(v / days, 2),
                "Share %": round(v / total * 100, 1) if total else 0} for k, v in top])
    if matched:
        result["place"] = matched
    result["fields_that_hold_a_place"] = groups
    return _jsonable(result)


_CALC_FUNCS = {"round": round, "min": min, "max": max, "abs": abs, "sum": lambda *a: sum(a)}


def _calc(node, names):
    import ast
    import operator as op

    ops = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv, ast.FloorDiv: op.floordiv,
           ast.Mod: op.mod, ast.Pow: op.pow}
    if isinstance(node, ast.Expression):
        return _calc(node.body, names)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in names:
            raise ToolError(f"Unknown name '{node.id}' - define it in variables first")
        return names[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in ops:
        right = _calc(node.right, names)
        if isinstance(node.op, ast.Pow) and abs(right) > 10:
            raise ToolError("Power too large")
        return ops[type(node.op)](_calc(node.left, names), right)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _calc(node.operand, names)
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _CALC_FUNCS \
            and not node.keywords and len(node.args) <= 50:
        return _CALC_FUNCS[node.func.id](*[_calc(a, names) for a in node.args])
    raise ToolError("Only numbers, + - * / ( ), round, min, max, abs and sum are allowed")


def calculate(steps, variables=None):
    """Exact arithmetic for what-if questions. steps = {"name": "expression", ...} worked out in order."""
    import ast

    names = {}
    for k, v in (variables or {}).items():
        try:
            names[cstr(k)] = float(cstr(v).replace(",", ""))
        except Exception:
            raise ToolError(f"Variable '{k}' must be a number")
    if isinstance(steps, list):
        steps = {cstr(x.get("name")): x.get("expression") for x in steps if isinstance(x, dict)}
    if not isinstance(steps, dict) or not steps:
        raise ToolError("Give steps as {name: expression}")
    out = {}
    for k, expr in list(steps.items())[:40]:
        expr = re.sub(r"(?<=\d),(?=\d{3}\b)", "", cstr(expr))  # 1,500 -> 1500 but round(x, 2) stays
        if len(expr) > 400:
            raise ToolError("Expression too long")
        val = _calc(ast.parse(expr, mode="eval"), names)
        names[cstr(k)] = val
        out[cstr(k)] = round(val, 2) if isinstance(val, float) else val
    return {"results": out, "note": "Exact results. Nothing in the ERP was changed."}


# ---------------- overview: many things in ONE call (fast, few tokens) ----------------

OVERVIEW_PARTS = ["work_orders", "employees", "salary_slips", "attendance", "missing_punch", "pending_approvals"]


def overview(date=None, include=None):
    """Counts (+ a few names) of many topics at once; every complete list goes to View all / Excel."""
    day = getdate(date) if date else getdate(nowdate())
    want = [p for p in (include or OVERVIEW_PARTS) if p in OVERVIEW_PARTS] or OVERVIEW_PARTS
    out = {"date": str(day)}

    def safe(key, fn):
        try:
            out[key] = fn()
        except ToolError as e:
            out[key] = {"not_available": str(e)}
        except frappe.PermissionError:
            out[key] = {"not_available": "no permission"}
        except Exception as e:
            out[key] = {"not_available": cstr(e)[:120]}

    if "work_orders" in want and frappe.db.exists("DocType", "Work Order Slip"):
        def wo():
            if not _readable("Work Order Slip"):
                raise ToolError("no permission")
            meta = frappe.get_meta("Work Order Slip")
            fields = ["name"] + _existing_fields(meta, ["machine_name", "priority", "date", "requesting_department",
                                                        "assigned_department", "work_status"])
            rows = frappe.get_list("Work Order Slip", filters={"docstatus": ["!=", 2]}, fields=fields,
                                   order_by="creation desc", limit_page_length=MAX_SCAN)
            by = {}
            for r in rows:
                k = cstr(r.get("work_status")) or "(not set)"
                by[k] = by.get(k, 0) + 1
            offer("All work orders", rows, fields, doctype="Work Order Slip")
            open_rows = [r for r in rows if r.get("work_status") != "Completed"]
            return {"total": len(rows), "open": len(open_rows), "by_status": by}
        safe("work_orders", wo)

    if "employees" in want:
        def emp():
            r = employee_stats(group_by="department")
            return {"active": r.get("total"), "by_department": dict(list((r.get("by_department") or {}).items())[:8])}
        safe("employees", emp)

    if "salary_slips" in want:
        def slips():
            if not (_allow_salary() or _allow_sensitive()) or not _readable("Salary Slip"):
                raise ToolError("salary data is closed for the assistant")
            last = frappe.get_list("Salary Slip", filters={"docstatus": ["!=", 2]}, pluck="start_date",
                                   order_by="start_date desc", limit_page_length=1)
            if not last:
                return {"total": 0}
            m = getdate(last[0]).replace(day=1)
            fields = ["name", "employee", "employee_name", "start_date", "end_date", "docstatus"] + \
                _existing_fields(frappe.get_meta("Salary Slip"), ["department", "gross_pay", "net_pay"])
            rows = frappe.get_list("Salary Slip", filters={"docstatus": ["!=", 2], "start_date": [">=", m]},
                                   fields=fields, order_by="employee_name asc", limit_page_length=MAX_SCAN)
            offer(f"Salary slips {m.strftime('%b %Y')}", rows, fields, doctype="Salary Slip")
            return {"month": m.strftime("%B %Y"), "total": len(rows),
                    "submitted": len([r for r in rows if r.docstatus == 1]),
                    "draft": len([r for r in rows if r.docstatus == 0]),
                    "net_pay_submitted": round(sum(flt(r.get("net_pay")) for r in rows if r.docstatus == 1), 2)}
        safe("salary_slips", slips)

    if "attendance" in want:
        def att():
            r = attendance_summary(date=str(day), show="late")
            late = r.get("late_list") or []
            return {"present": r.get("present"), "absent": r.get("absent"), "on_leave": r.get("on_leave"),
                    "late": r.get("late"), "late_first": [x.get("name") for x in late[:5]],
                    "holiday": r.get("holiday", "")}
        safe("attendance", att)

    if "missing_punch" in want:
        def miss():
            # today is not over yet: yesterday gives the real missing check-outs
            check_day = add_days(day, -1) if day == getdate(nowdate()) else day
            r = missing_checkout(date=str(check_day))
            return {"date": str(check_day), "missing_checkout": r.get("missing_checkout"),
                    "first": [x.get("Name") for x in (r.get("list") or [])[:5]]}
        safe("missing_punch", miss)

    if "pending_approvals" in want:
        def pending():
            res, rows = {}, []
            if frappe.db.exists("DocType", "Work Order Completion") and _readable("Work Order Completion"):
                meta = frappe.get_meta("Work Order Completion")
                if meta.has_field("workflow_state"):
                    wc = frappe.get_list("Work Order Completion", filters={"workflow_state": "Pending Approval",
                                         "docstatus": ["!=", 2]}, fields=["name", "workflow_state", "modified"],
                                         limit_page_length=MAX_SCAN)
                    res["work_order_completion"] = len(wc)
                    rows += [{"Type": "Work Order Completion", "Document": r.name, "State": r.workflow_state,
                              "Since": cstr(r.modified)[:10]} for r in wc]
            if frappe.db.exists("DocType", "Work Order Slip") and _readable("Work Order Slip"):
                ws = frappe.get_list("Work Order Slip", filters={"work_status": "Pending Approval",
                                     "docstatus": ["!=", 2]}, fields=["name", "work_status", "modified"],
                                     limit_page_length=MAX_SCAN)
                res["work_order_slip"] = len(ws)
                rows += [{"Type": "Work Order Slip", "Document": r.name, "State": r.work_status,
                          "Since": cstr(r.modified)[:10]} for r in ws]
            if _readable("Leave Application"):
                la = frappe.get_list("Leave Application", filters={"status": "Open", "docstatus": 0},
                                     fields=["name", "employee_name", "from_date", "to_date", "modified"],
                                     limit_page_length=MAX_SCAN)
                res["leave_applications"] = len(la)
                rows += [{"Type": "Leave Application", "Document": r.name, "State": f"{r.employee_name} "
                          f"{r.from_date} to {r.to_date}", "Since": cstr(r.modified)[:10]} for r in la]
            if rows:
                offer("Pending approvals", rows)
            res["total"] = len(rows)
            return res
        safe("pending_approvals", pending)

    out["note"] = ("Complete lists of every part are attached under the answer (View all / Excel). "
                   "Show one short line per part (count + up to 5 names), no long tables.")
    return _jsonable(out)


def remember_term(term, meaning):
    from ats_assistant.assistant import understand

    return understand.remember_term(term, meaning)


def manage_automation(**kwargs):
    """Scheduled questions / reminders of the current user (see automation.py)."""
    from ats_assistant.assistant import automation

    return automation.manage_automation(**kwargs)


def _act(name):
    def run(**kwargs):
        from ats_assistant.assistant import actions
        return getattr(actions, name)(**kwargs)
    return run


ACTION_TOOLS = ["plan_remove_duplicate_attendance", "plan_mark_attendance", "plan_cancel_records", "plan_update_field"]


# ---------------- registry ----------------

FUNCTIONS = {
    "list_doctypes": list_doctypes,
    "describe_doctype": describe_doctype,
    "query_records": query_records,
    "aggregate": aggregate,
    "get_document": get_document,
    "list_reports": list_reports,
    "describe_report": describe_report,
    "run_report": run_report,
    "system_info": system_info,
    "list_tools": list_tools,
    "search_records": search_records,
    "run_sql": run_sql,
    "employee_stats": employee_stats,
    "web_lookup": web_lookup,
    "attendance_summary": attendance_summary,
    "leave_balance": leave_balance,
    "missing_checkout": missing_checkout,
    "manage_automation": manage_automation,
    "payroll_baseline": payroll_baseline,
    "calculate": calculate,
    "remember_term": remember_term,
    "overview": overview,
    "sales_baseline": sales_baseline,
    "stock_balance": stock_balance,
    **{n: _act(n) for n in ACTION_TOOLS},
}

_FILTERS_SCHEMA = {
    "description": "Frappe filters. Object like {\"status\": \"Active\", \"posting_date\": [\">=\", \"2026-10-01\"]} "
                   "or list like [[\"department\", \"like\", \"%HR%\"]]. Operators: =, !=, >, <, >=, <=, like, "
                   "not like, in, not in, between, is (\"set\"/\"not set\").",
}

SCHEMAS = [
    {"name": "list_doctypes",
     "description": "Find DocTypes (tables) by part of their name or module, e.g. 'leave', 'salary', 'stock', 'work order'.",
     "parameters": {"type": "object", "properties": {"search": {"type": "string"}}, "required": ["search"]}},
    {"name": "describe_doctype",
     "description": "Get the fields of a DocType (fieldname, label, type, options). Call before filtering on fields you are not sure about.",
     "parameters": {"type": "object", "properties": {"doctype": {"type": "string"}}, "required": ["doctype"]}},
    {"name": "query_records",
     "description": "List records of a DocType with chosen fields, filters and order. Returns total_matching (exact count) and up to 50 rows.",
     "parameters": {"type": "object", "properties": {
         "doctype": {"type": "string"},
         "filters": _FILTERS_SCHEMA,
         "fields": {"type": "array", "items": {"type": "string"}, "description": "fieldnames to return"},
         "order_by": {"type": "string", "description": "e.g. 'posting_date desc'"},
         "limit": {"type": "integer", "description": "max rows (1-100)"},
         "parent_doctype": {"type": "string", "description": "only for child tables"}},
         "required": ["doctype"]}},
    {"name": "aggregate",
     "description": "Exact count / sum / avg / min / max over a DocType, optionally grouped by a field. Use this for every 'how many' / 'total' question.",
     "parameters": {"type": "object", "properties": {
         "doctype": {"type": "string"},
         "function": {"type": "string", "enum": ["count", "sum", "avg", "min", "max"]},
         "field": {"type": "string", "description": "numeric field (not needed for count)"},
         "filters": _FILTERS_SCHEMA,
         "group_by": {"type": "string", "description": "field to group by, e.g. department"},
         "parent_doctype": {"type": "string"},
         "top": {"type": "integer"}},
         "required": ["doctype", "function"]}},
    {"name": "get_document",
     "description": "Open one record by its name/ID with all fields and child tables.",
     "parameters": {"type": "object", "properties": {"doctype": {"type": "string"}, "name": {"type": "string"}},
                    "required": ["doctype", "name"]}},
    {"name": "list_reports",
     "description": "Find reports the user can run (Script / Query reports), optionally by part of the name.",
     "parameters": {"type": "object", "properties": {"search": {"type": "string"}}}},
    {"name": "describe_report",
     "description": "Get the filters a report needs (fieldname, label, type, options, default, reqd).",
     "parameters": {"type": "object", "properties": {"report_name": {"type": "string"}}, "required": ["report_name"]}},
    {"name": "run_report",
     "description": "Run a report with filters. Returns columns, total_rows, column totals over all rows and up to 50 rows.",
     "parameters": {"type": "object", "properties": {
         "report_name": {"type": "string"},
         "filters": {"type": "object", "description": "report filters by fieldname, dates as YYYY-MM-DD"},
         "limit": {"type": "integer"}},
         "required": ["report_name"]}},
    {"name": "list_tools",
     "description": "The tools / screens in this ERP: 'Tool' DocTypes (Rename Tool, Shift Assignment Tool ...) and "
                    "the pages made in the company's own apps (Attendance Checking Tool, Leave Marking Tool, "
                    "Attendance Correction ...). Use it for 'kitne / konse tools hain', 'which tools', 'tool kahan hai'.",
     "parameters": {"type": "object", "properties": {
         "search": {"type": "string", "description": "optional word, e.g. 'attendance', 'leave'"}}}},
    {"name": "system_info",
     "description": "Installed apps (with versions), companies and number of active employees on this ERP site.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "search_records",
     "description": "Find records by a word or name the user mentioned (a person, card/attendance ID, item, "
                    "customer, machine, document number...). Searches employees first, then all searchable "
                    "DocTypes. Use it before other tools whenever the user names something.",
     "parameters": {"type": "object", "properties": {
         "text": {"type": "string", "description": "name / word / number to look for"},
         "doctype": {"type": "string", "description": "optional: only search this DocType"},
         "limit": {"type": "integer"}},
         "required": ["text"]}},
    {"name": "employee_stats",
     "description": "EXACT number of employees (Active by default) by department / branch / designation, "
                    "optionally grouped and with the list of names. Understands short names like 'IT', 'HR', "
                    "'CEO'. ALWAYS use this for 'kitne employees / kon kon hain' questions.",
     "parameters": {"type": "object", "properties": {
         "department": {"type": "string", "description": "e.g. IT, HR, Production"},
         "branch": {"type": "string"},
         "designation": {"type": "string", "description": "e.g. CEO, Manager, Helper"},
         "status": {"type": "string", "description": "Active (default), Left, Inactive or All"},
         "group_by": {"type": "string", "description": "e.g. department, designation, branch, gender"},
         "list_employees": {"type": "boolean", "description": "true to also return the names"}}}},
    {"name": "attendance_summary",
     "description": "ONE day's attendance: how many / who are present, absent, late or on leave, with department-wise "
                    "counts (good for charts). Use it for every 'aaj kitne present / kaun late aya / kaun absent hai / "
                    "department-wise attendance' question, today or any date, and for 'punch kiya phir bhi absent "
                    "lagi' (show = absent_with_punch).",
     "parameters": {"type": "object", "properties": {
         "date": {"type": "string", "description": "YYYY-MM-DD, default today"},
         "department": {"type": "string"},
         "branch": {"type": "string"},
         "min_hours": {"type": "number", "description": "only for absent_with_punch: at least this many hours "
                                                         "between check-in and check-out (e.g. 4)"},
         "show": {"type": "string", "enum": ["present", "absent", "late", "on_leave", "absent_with_punch"],
                  "description": "also return the list of these employees; absent_with_punch = attendance marked "
                                 "Absent although they punched (check-in / check-out) for that day's shift"}}}},
    {"name": "leave_balance",
     "description": "Remaining leave balance of one employee (by ID or name), for all leave types or one.",
     "parameters": {"type": "object", "properties": {
         "employee": {"type": "string", "description": "employee ID or name"},
         "leave_type": {"type": "string"},
         "date": {"type": "string", "description": "YYYY-MM-DD, default today"}},
         "required": ["employee"]}},
    {"name": "missing_checkout",
     "description": "Employees who checked IN but did NOT check out (missing OUT punch / sirf in punch / checkout "
                    "nahi kiya) for one day or a date range (max 31 days), with department-wise counts and, for "
                    "a range, who misses most often. Use it for every missing checkout / missing punch question.",
     "parameters": {"type": "object", "properties": {
         "date": {"type": "string", "description": "YYYY-MM-DD, one day (default today)"},
         "from_date": {"type": "string", "description": "YYYY-MM-DD, start of a range"},
         "to_date": {"type": "string", "description": "YYYY-MM-DD, end of a range"},
         "department": {"type": "string"},
         "branch": {"type": "string"},
         "employee": {"type": "string", "description": "employee ID or name"}}}},
    {"name": "payroll_baseline",
     "description": "CURRENT salary totals of one month from submitted salary slips (employees, gross, net, "
                    "overtime hours and amount, allowance, tax, average rates, average per employee), optionally "
                    "for a department / branch / designation / employment type and grouped. Use it as the "
                    "starting point of every WHAT-IF salary / overtime / headcount question.",
     "parameters": {"type": "object", "properties": {
         "month": {"type": "string", "description": "YYYY-MM, default the latest month with salary slips"},
         "department": {"type": "string"}, "branch": {"type": "string"}, "designation": {"type": "string"},
         "employment_type": {"type": "string", "description": "e.g. Daily Wages, Permanent"},
         "group_by": {"type": "string", "enum": ["department", "designation", "branch"]}}}},
    {"name": "stock_balance",
     "description": "Stock in hand of an item (by name or code, e.g. cement) or all items, warehouse-wise.",
     "parameters": {"type": "object", "properties": {
         "item": {"type": "string", "description": "item name or code, e.g. cement"},
         "warehouse": {"type": "string", "description": "part of a warehouse name"}}}},
    {"name": "sales_baseline",
     "description": "SALES (bikri) of the last N days from submitted Sales Invoices.",
     "parameters": {"type": "object", "properties": {
         "days": {"type": "integer", "description": "look-back days, default 90"},
         "group_by": {"type": "string", "enum": list(SALES_GROUPS)},
         "place": {"type": "string", "description": "a city / area / customer to single out, e.g. Lahore"}}}},
    {"name": "calculate",
     "description": "Exact calculator for WHAT-IF scenarios. Put the current numbers (from tools) in variables, "
                    "then steps worked out in order, each can use earlier step names. Example: variables "
                    "{\"ot\": 165676}, steps {\"new_ot\": \"ot * 1.10\", \"extra\": \"new_ot - ot\", "
                    "\"pct\": \"extra / ot * 100\"}. ALWAYS use it for what-if math, never calculate yourself.",
     "parameters": {"type": "object", "properties": {
         "variables": {"type": "object", "description": "name -> number (current values)"},
         "steps": {"type": "object", "description": "name -> expression using + - * / ( ) round min max abs sum"}},
         "required": ["steps"]}},
    {"name": "overview",
     "description": "MANY topics in ONE call: work orders (total/open), active employees, salary slips of the latest "
                    "month, today's attendance and late, missing punch, pending approvals. Use it whenever the user "
                    "asks for several of these together / summary / khulasa / sab ki list.",
     "parameters": {"type": "object", "properties": {
         "date": {"type": "string", "description": "YYYY-MM-DD, default today"},
         "include": {"type": "array", "items": {"type": "string", "enum": OVERVIEW_PARTS},
                     "description": "only these parts (default all)"}}}},
    {"name": "remember_term",
     "description": "Save a company word so the assistant always understands it (System Manager only).",
     "parameters": {"type": "object", "properties": {
         "term": {"type": "string", "description": "the word, e.g. CP"},
         "meaning": {"type": "string", "description": "what it means, e.g. Department CONCRETE PLANT - NSA"}},
         "required": ["term", "meaning"]}},
    {"name": "manage_automation",
     "description": "Create, list, pause, resume, delete or run-now the user's AUTOMATIONS: a question the assistant "
                    "answers by itself on a schedule (\"roz 10 baje absent list bhejo\", \"har somwar overtime\", "
                    "\"mahine ki 1 tareekh ko...\") or a reminder (\"kal 3 baje yaad dilana ke meeting hai\"). "
                    "Results arrive in this chat with a popup and in the ERP bell (and email if asked).",
     "parameters": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["create", "list", "pause", "resume", "delete", "run_now"]},
         "title": {"type": "string", "description": "short name, e.g. 'Daily absent list'"},
         "question": {"type": "string", "description": "the user's own words of what to send each time (keep "
                      "total / all / open / list), or the reminder text"},
         "kind": {"type": "string", "enum": ["Question", "Reminder"],
                  "description": "Question = fetch live ERP data each time (default). Reminder = only send a "
                                 "fixed message, used just for 'yaad dilana / remind me'"},
         "frequency": {"type": "string", "enum": ["Once", "Daily", "Working Days (Mon-Sat)", "Weekly", "Monthly"]},
         "time": {"type": "string", "description": "HH:MM 24-hour, e.g. 10:00 or 15:30"},
         "in_minutes": {"type": "integer", "description": "for 'N minute baad / in N minutes': N (no time needed)"},
         "weekday": {"type": "string", "description": "for Weekly, e.g. Monday"},
         "day_of_month": {"type": "integer", "description": "for Monthly, 1-31"},
         "date": {"type": "string", "description": "YYYY-MM-DD for Once"},
         "send_email": {"type": "boolean", "description": "true only if the user asks for email"},
         "email_to": {"type": "string", "description": "email address(es) the user gave, comma separated "
                      "(empty = the user's own ERP email)"},
         "automation": {"type": "string", "description": "id or title of an existing automation "
                        "(for pause / resume / delete / run_now)"}},
         "required": ["action"]}},
    {"name": "web_lookup",
     "description": "Look up GENERAL knowledge on Wikipedia: current presidents / prime ministers / office "
                    "holders, countries, cities, famous people, definitions, history. Use it for every "
                    "general question about the world, especially anything 'current' or recent. "
                    "Never put company / employee data in the query.",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string", "description": "short English search, e.g. 'President of Pakistan'"},
         "lang": {"type": "string", "enum": ["en", "ur"]}},
         "required": ["query"]}},
    {"name": "run_sql",
     "description": "Run ONE read-only MariaDB SELECT for questions that need joins, date grouping or "
                    "calculations across tables. Tables are named `tabDocType Name` (with backticks), child "
                    "tables join on parent = main.name. Use describe_doctype first for exact column names. "
                    "Select only the columns you need.",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string", "description": "a single SELECT ... statement, no semicolon"},
         "limit": {"type": "integer", "description": "max rows (1-100)"}},
         "required": ["query"]}},
    {"name": "plan_remove_duplicate_attendance",
     "description": "PREVIEW of removing duplicate attendance (same employee, same day, 2+ records). Nothing changes; "
                    "the user confirms with a button.",
     "parameters": {"type": "object", "properties": {
         "date": {"type": "string", "description": "one day YYYY-MM-DD"},
         "from_date": {"type": "string"}, "to_date": {"type": "string"},
         "department": {"type": "string"}, "employee": {"type": "string"}}}},
    {"name": "plan_mark_attendance",
     "description": "PREVIEW of marking attendance (Present / Absent / Half Day / Work From Home) for employees who have "
                    "NO attendance that day. Nothing changes; the user confirms with a button.",
     "parameters": {"type": "object", "properties": {
         "date": {"type": "string"}, "status": {"type": "string"},
         "department": {"type": "string"},
         "employees": {"type": "array", "items": {"type": "string"}, "description": "IDs or names (optional)"}},
         "required": ["date", "status"]}},
    {"name": "plan_cancel_records",
     "description": "PREVIEW of removing records: submitted -> Cancel, draft -> Delete. Give IDs (names) or a filter. "
                    "Nothing changes; the user confirms with a button.",
     "parameters": {"type": "object", "properties": {
         "doctype": {"type": "string"},
         "names": {"type": "array", "items": {"type": "string"}},
         "filters": _FILTERS_SCHEMA}, "required": ["doctype"]}},
    {"name": "plan_update_field",
     "description": "PREVIEW of setting ONE field to a value on some records (IDs or filter). Nothing changes; the user "
                    "confirms with a button.",
     "parameters": {"type": "object", "properties": {
         "doctype": {"type": "string"}, "field": {"type": "string", "description": "fieldname"},
         "value": {"type": "string"},
         "names": {"type": "array", "items": {"type": "string"}},
         "filters": _FILTERS_SCHEMA}, "required": ["doctype", "field", "value"]}},
]


# Short descriptions sent to the AI (fewer tokens = faster answers and the free AI limit lasts longer)
_SHORT = {
    "list_doctypes": "Find DocTypes (tables) by part of the name, e.g. 'leave', 'stock'.",
    "describe_doctype": "Fields of a DocType (fieldname, label, type, options).",
    "query_records": "List records with fields, filters, order. Returns total_matching and some rows.",
    "aggregate": "Exact count / sum / avg / min / max, optionally grouped. Use for every how-many / total question.",
    "get_document": "One record by name with all fields and child tables.",
    "list_reports": "Find reports by part of the name.",
    "describe_report": "Filters a report needs.",
    "run_report": "Run a report with filters (dates YYYY-MM-DD). Returns totals and rows.",
    "system_info": "Installed apps, companies, number of active employees.",
    "list_tools": "Tools / screens of this ERP (Tool DocTypes and the company's own pages).",
    "search_records": "Find a record by a name / word / ID the user said (employees first, then everything).",
    "employee_stats": "Exact employee count (Active by default) by department / branch / designation, grouped, "
                      "with names if asked. Understands short names like IT, HR, CEO.",
    "attendance_summary": "One day's attendance: present / absent / late / on leave, department-wise; "
                          "show = list those employees.",
    "leave_balance": "Remaining leaves of one employee.",
    "missing_checkout": "Employees who checked in but did not check out, one day or a range (max 31 days).",
    "web_lookup": "Wikipedia lookup for general world facts (never company data).",
    "run_sql": "One read-only SELECT (tables `tabDocType`) for joins / grouping.",
    "payroll_baseline": "CURRENT salary totals of a month from salary slips (gross, net, overtime, averages), by "
                        "department / branch / designation / employment type. Start of every what-if.",
    "sales_baseline": "SALES (bikri, not salary) of the last N days: total, average per day / weekday, share by "
                      "territory / customer group / customer, one place. Start of every sales question / what-if.",
    "calculate": "Exact calculator: variables {name: number}, steps {name: expression} in order "
                 "(+ - * / ( ) round min max abs sum). Use for all what-if math.",
    "manage_automation": "Create / list / pause / resume / delete / run_now the user's scheduled questions and "
                         "reminders (results come in the chat, bell and email if asked).",
}
_FILTERS_SCHEMA["description"] = ("A real JSON list (not text) of [field, operator, value] rows, e.g. "
                                  "[[\"docstatus\",\"!=\",2],[\"date\",\"between\",[\"2026-12-01\",\"2026-12-31\"]]]. "
                                  "Operators = != > < >= <= like in between is")
for _s in SCHEMAS:
    if _s["name"] in _SHORT:
        _s["description"] = _SHORT[_s["name"]]
    for _p in (_s.get("parameters") or {}).get("properties", {}).values():
        if isinstance(_p, dict) and len(_p.get("description", "")) > 90:
            _p["description"] = _p["description"][:90].rsplit(" ", 1)[0]

def get_schemas(names=None):
    """Tools this user may use (run_sql only for allowed roles); names = only these tools."""
    out = [s for s in SCHEMAS if s["name"] != "run_sql" or _sql_allowed()]
    if any(s["name"] in ACTION_TOOLS for s in out):
        from ats_assistant.assistant import actions
        if not actions.allowed():
            out = [s for s in out if s["name"] not in ACTION_TOOLS]
    if names is not None:
        out = [s for s in out if s["name"] in set(names)]
    if frappe.conf.get("ats_ai_disable_web"):
        out = [s for s in out if s["name"] != "web_lookup"]
    return out


def _company_doctype(args):
    """The company keeps its work orders in "Work Order Slip". If the AI asks for the (empty) manufacturing
    "Work Order", use Work Order Slip instead. Returns a note or ""."""
    if not isinstance(args, dict) or cstr(args.get("doctype")).strip() != "Work Order":
        return ""
    try:
        if frappe.db.exists("DocType", "Work Order Slip") and (
                not frappe.db.exists("DocType", "Work Order") or not frappe.db.count("Work Order")):
            args["doctype"] = "Work Order Slip"
            return "Note: this company keeps work orders in 'Work Order Slip' (manufacturing Work Order is empty)."
    except Exception:
        pass
    return ""


def run_tool(name, args):
    name = cstr(name).strip()
    fn = FUNCTIONS.get(name)
    if not fn:
        return json.dumps({"error": f"Unknown tool {name}"})
    note = _company_doctype(args)
    try:
        result = fn(**(args or {}))
    except ToolError as e:
        return json.dumps({"error": str(e)})
    except TypeError as e:
        frappe.db.rollback()
        frappe.log_error(title=f"ATS Assistant tool {name}", message=frappe.get_traceback())
        return json.dumps({"error": f"Wrong arguments for {name}: {e}. Check the shape of every argument "
                                    "(filters = [[field, operator, value]]) and try once more."})
    except frappe.PermissionError as e:
        msg = cstr(e).strip() or "Permission denied for this data."
        return json.dumps({"error": f"{msg[:200]} (if a field name may be wrong, call describe_doctype first)"})
    except Exception as e:
        frappe.db.rollback()
        return json.dumps({"error": f"{type(e).__name__}: {cstr(e)[:300]}"})
    if note and isinstance(result, dict):
        result["note_doctype"] = note
    text = json.dumps(result, default=str, ensure_ascii=False)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + ' ... [truncated: ask for fewer rows/fields or use aggregate]'
    return text
