import frappe
from frappe.model.document import Document


class ATSAIGlossary(Document):
    def validate(self):
        self.term = (self.term or "").strip()
        if frappe.db.exists("ATS AI Glossary", {"term": self.term, "name": ["!=", self.name]}):
            frappe.throw(f"The word {self.term} is already in the glossary.")

    def on_update(self):
        frappe.cache().delete_value("ats_ai_glossary")

    def on_trash(self):
        frappe.cache().delete_value("ats_ai_glossary")
