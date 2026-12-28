"""Regression tests for the filter reader (tools._filters): every shape an AI model has sent so far.
Nothing is read from or written to the ERP data.

    bench --site SITE execute ats_assistant.assistant.test_filters.run

When a model sends a new shape and a tool says "not understood", add it to CASES with the expected rows.
"""

D, WS = "2026-12-01", "Work Order Slip"
OPEN = ["work_status", "!=", "Completed"]
NOT_CANCELLED = ["docstatus", "!=", 2]

CASES = [
    # (what the AI sent, what Frappe must get)
    ({"status": "Active"}, {"status": "Active"}),
    ([NOT_CANCELLED], [NOT_CANCELLED]),
    (NOT_CANCELLED, [NOT_CANCELLED]),
    ('[["docstatus", "!=", 2]]', [NOT_CANCELLED]),
    ('["docstatus", "!=", 2]', [NOT_CANCELLED]),
    ('[\\"docstatus\\", \\"!=\\", 2]', [NOT_CANCELLED]),                       # escaped quotes (selftest c4)
    ('"[\\"docstatus\\", \\"!=\\", 2]"', [NOT_CANCELLED]),                     # JSON inside JSON
    (['[\\"docstatus\\", \\"!=\\", 2]'], [NOT_CANCELLED]),
    ("[['docstatus', '!=', 2]]", [NOT_CANCELLED]),                           # Python style
    (['["work_status", "!=", "Completed"]', '["docstatus","!=",2]'], [OPEN, NOT_CANCELLED]),   # selftest c5
    ('["work_status", "!=", "Completed"], ["docstatus", "!=", 2]', [OPEN, NOT_CANCELLED]),     # selftest l1b
    ([OPEN, "and", NOT_CANCELLED], [OPEN, NOT_CANCELLED]),
    (["work_status", "!=", "Completed", "and", "docstatus", "!=", 2], [OPEN, NOT_CANCELLED]),
    (["docstatus", "!=", 2, "start_date", ">=", D, "start_date", "<=", "2026-12-31"],          # selftest s1
     [NOT_CANCELLED, ["start_date", ">=", D], ["start_date", "<=", "2026-12-31"]]),
    ({"start_date": f">= '{D}' and start_date <= '2026-12-31'", "docstatus": 1},             # selftest s2
     [["start_date", ">=", D], ["start_date", "<=", "2026-12-31"], ["docstatus", "=", 1]]),
    (["employee", "=", "E1", "attendance_date", "between", [D, "2026-12-28"]],                # selftest p1
     [["employee", "=", "E1"], ["attendance_date", "between", [D, "2026-12-28"]]]),
    ("work_status != 'Completed' and docstatus != 2", [OPEN, ["docstatus", "!=", "2"]]),
    (f"date between '{D}' and '2026-12-28'", [["date", "between", [D, "2026-12-28"]]]),
    (f"work_status != 'Completed' and date between '{D}' and '2026-12-28'",
     [OPEN, ["date", "between", [D, "2026-12-28"]]]),
    (["work_status != 'Completed'", "priority = 'Emergency'"], [OPEN, ["priority", "=", "Emergency"]]),
    (["date", "between", D, "2026-12-28"], [["date", "between", [D, "2026-12-28"]]]),
    ([["date", "between", D, "2026-12-28"]], [["date", "between", [D, "2026-12-28"]]]),
    ({"date": ["between", [D, "2026-12-28"]]}, {"date": ["between", [D, "2026-12-28"]]}),
    ({"work_status": "!= Completed"}, {"work_status": ["!=", "Completed"]}),
    ({'["work_status","!=","Completed"]': ""}, [OPEN]),
    ([{"status": "Open"}], [["status", "=", "Open"]]),
    (["status", ["in", ["A", "B"]]], [["status", "in", ["A", "B"]]]),
    ([["status", ["in", ["A", "B"]]]], [["status", "in", ["A", "B"]]]),
    (["status", "Open"], [["status", "=", "Open"]]),
    ([["a", "=", 1, "and", "b", "=", 2]], [["a", "=", 1], ["b", "=", 2]]),
    ([WS, "docstatus", "!=", 2], [[WS, "docstatus", "!=", 2]]),
    ([[WS, "docstatus", "!=", 2]], [[WS, "docstatus", "!=", 2]]),
    ("priority in ('Urgent', 'Emergency')", [["priority", "in", ["Urgent", "Emergency"]]]),
    ("close_date is null", [["close_date", "is", "not set"]]),
]
MUST_FAIL = [5, ["x"], [["x"]]]


def run():
    from ats_assistant.assistant import tools

    ok = bad = 0
    for sent, want in CASES:
        try:
            got = tools._filters(sent)
        except Exception as e:
            got = f"ERROR: {e}"
        if got == want:
            ok += 1
        else:
            bad += 1
            print(f"FAIL  sent {sent!r}\n      want {want!r}\n      got  {got!r}")
    for sent in MUST_FAIL:
        try:
            tools._filters(sent)
            bad += 1
            print(f"FAIL  {sent!r} should give a clear error")
        except tools.ToolError:
            ok += 1
    print(f"Filter tests: {ok} passed, {bad} failed")
    return bad
