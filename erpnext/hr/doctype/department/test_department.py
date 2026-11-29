# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

test_ignore = ["Leave Block List"]


class TestDepartment(FrappeTestCase):
    def test_remove_department_data(self):
        doc = create_department("Test Department")
        frappe.delete_doc("Department", doc.name)

    def test_root_department_inserted_again(self):
        # Company fixtures insert the root again for every new company, ignoring the duplicate
        root = frappe.get_doc({
            "doctype": "Department", "department_name": "All Departments", "is_group": 1, "parent_department": "",
        })
        root.insert(ignore_if_duplicate=True)
        self.assertFalse(root.parent_department)


def create_department(department_name, parent_department=None):
    doc = frappe.get_doc({
        "doctype": "Department",
        "is_group": 0,
        "parent_department": parent_department,
        "department_name": department_name,
        "company": frappe.defaults.get_defaults().company,
    }).insert()

    return doc


test_records = frappe.get_test_records("Department")
