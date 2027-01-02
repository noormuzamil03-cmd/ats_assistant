"""Starter company words for ATS (teaches the assistant the words people really use).

Run once per site (safe to run again: existing words are never changed or removed):
    bench --site SITE execute ats_assistant.assistant.glossary_seed.run
Departments, branches and designations are matched automatically; only extra words are needed here.
Add or fix words any time in /app/ats-ai-glossary, or tell the chat "X matlab Y" (System Manager).
"""

import frappe

WORDS = [
    ("hazri", "attendance (Attendance / Employee Checkin)"),
    ("haazri", "attendance (Attendance / Employee Checkin)"),
    ("ghair hazir", "absent employees (attendance_summary, show = absent)"),
    ("chutti", "leave (Leave Application / leave balance)"),
    ("chhutti", "leave (Leave Application / leave balance)"),
    ("OT", "overtime"),
    ("card no", "the employee's attendance card number = Employee field attendance_device_id"),
    ("card number", "the employee's attendance card number = Employee field attendance_device_id"),
    ("WO", "Work Order Slip (maintenance work order), never manufacturing Work Order"),
    ("confirmation", "Work Order Slip with status = 'Pending Confirmation' (the dashboard calls it 'Awaiting "
                     "Confirmation' / 'Requester confirms': work done, waiting for the requesting department). "
                     "Work Order Slip status values: Not Started, In Progress, Pending Confirmation, Pending Approval, "
                     "Rework Required, Completed"),
    ("requester", "the requesting department of a Work Order Slip; 'requester confirmation' = Work Order Slip "
                  "status 'Pending Confirmation'"),
    ("vehicle repair", "DocType 'Vehicle Repair Request' (company / personal vehicles). Pending = not repaired yet: "
                       "Draft (docstatus 0, not submitted) + Awaiting repair (docstatus 1 and repair_date not set); "
                       "Repaired = docstatus 1 and repair_date set (workshop, total_cost). Give both numbers for "
                       "'pending'"),
    ("gaari", "vehicle: see 'vehicle repair' (DocType Vehicle Repair Request)"),
    ("ceo", "designation 'Chief Executive Officer' (Employee.designation). If no Active employee has it, say so "
            "and name the most senior Active employee instead (designation General Manager / Director), e.g. "
            "'ERP mein koi active CEO nahi; sab se senior: <name> (General Manager)'"),
    ("completion", "Work Order Completion (workflow_state: Pending Approval / Rework Required / Approved)"),
    ("VRR", "Vehicle Repair Request (DocType 'Vehicle Repair Request')"),
    ("gaari repair", "Vehicle Repair Request (DocType 'Vehicle Repair Request')"),
    ("vehicle repair", "Vehicle Repair Request (DocType 'Vehicle Repair Request'); awaiting repair = submitted "
                       "with no repair_date"),
    ("courier", "Courier Inward (received at the gate) / Courier Outward (sent out) DocTypes"),
    ("parcel", "Courier Inward (received at the gate) / Courier Outward (sent out) DocTypes"),
    ("HSE", "HSE Register (DocType 'HSE Register') and Work Permit"),
    ("permit", "Work Permit (DocType 'Work Permit', workflow_state shows the step)"),
    ("mechanical", "the Mechanical departments: Mechanical-1, Mechanical-2, Mechanical-3, Mechanical-4"),
    ("calender", "the Calender departments Calender-1 to Calender-9"),
    ("wet", "the WET departments: WET-1, WET-2, WET-3"),
    # Company Benefits tab of the Employee form (ATS keeps these on the Employee, not in Gratuity /
    # Leave Encashment documents): open the employee with get_document('Employee', id)
    ("gratuity", "Employee fields (Company Benefits tab): custom_gratuity_allow (eligible), custom_total_gratuity "
                 "(total; if empty use total_gratuity), custom_consumed_gratuity_amount (already paid); remaining "
                 "gratuity = total - consumed. Never say 'no gratuity record': read the Employee"),
    ("encashment", "Employee fields (Company Benefits tab): custom_encashment_amount (Leave Encashment Amount), "
                   "custom_remaining_amount (Encashment Remaining); days / date are in the Leave Encashment "
                   "documents (encashment_days, encashment_date). At ATS these documents are mostly DRAFT: use "
                   "docstatus != 2 (never docstatus = 1) and say Draft / Submitted in the answer"),
    ("leave encashment", "amount on the Employee (custom_encashment_amount, custom_remaining_amount); days in the "
                         "Leave Encashment documents (encashment_days), mostly DRAFT at ATS: filter docstatus != 2, "
                         "never docstatus = 1, and say Draft / Submitted"),
    ("bonus", "Employee fields custom_employee_bonus (bonus amount) and custom_bonus_months (completed months in the "
              "bonus year July - June)"),
    ("medical", "Employee fields custom_medical_allow (eligible), custom_medical_amount (total), "
                "custom_consumed_medical_amount (used), custom_remaining_medical_amount (remaining)"),
    ("salary", "an employee's CURRENT salary (highest / lowest / who earns what, no month given) = the newest "
               "submitted Salary Structure Assignment per employee (field base; filter department / employee, "
               "docstatus 1, order_by from_date desc, keep only the newest row of each employee). A month's PAID "
               "salary = Salary Slip gross_pay / net_pay filtered by start_date (never posting_date), docstatus != 2; "
               "say 'draft' when the slips are not submitted yet. Never say 'no salary record' without checking both"),
    ("tankhwah", "salary: see the word 'salary'"),
    ("tankhah", "salary: see the word 'salary'"),
    ("allocated", "leave allocation of an employee: call leave_balance(employee); it gives allocated, taken "
                  "(approved leave applications), encashed (Leave Encashment, Draft too) and "
                  "left_after_taken_and_encashed - use these for 'where did the leaves go'"),
    ("allocate", "leave allocation: call leave_balance(employee) (allocated, taken, encashed, left)"),
    ("policy", "HR policies of ATS are in THREE DocTypes: 'AI Attendance Policy' (attendance / late / shift rules), "
               "'AI Payroll Policy' (salary / overtime / deduction rules) and 'Leave Policy' (leave allocation); list "
               "all three (query_records, describe_doctype for the field names)"),
    ("policies", "HR policies: the DocTypes 'AI Attendance Policy', 'AI Payroll Policy' and 'Leave Policy' (list all "
                 "three)"),
    ("company benefits", "the Company Benefits tab of the Employee form: gratuity, leave encashment, bonus, medical"),
]


def run():
    if not frappe.db.exists("DocType", "ATS AI Glossary"):
        print("ATS AI Glossary is not installed yet: run bench migrate first.")
        return
    added = updated = 0
    for term, meaning in WORDS:
        row = frappe.db.get_value("ATS AI Glossary", {"term": term}, ["name", "meaning", "modified_by"], as_dict=True)
        if row:
            # refresh a word this seed wrote earlier; a word someone edited by hand is kept as it is
            if row.meaning != meaning and row.modified_by == "Administrator":
                frappe.db.set_value("ATS AI Glossary", row.name, "meaning", meaning)
                updated += 1
            continue
        frappe.get_doc({"doctype": "ATS AI Glossary", "term": term, "meaning": meaning, "enabled": 1}).insert(
            ignore_permissions=True)
        added += 1
    frappe.db.commit()
    frappe.cache().delete_value("ats_ai_glossary")
    print(f"Glossary: {added} new words added, {updated} updated ({len(WORDS) - added} were already there).")
