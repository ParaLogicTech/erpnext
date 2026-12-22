# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe.tests import IntegrationTestCase

test_ignore = ["Leave Block List"]


class TestDepartment(IntegrationTestCase):
    def test_default_parent_and_delete(self):
        from frappe.utils.nestedset import get_root_of

        # A department without a parent goes under the root
        doc = create_department("Test Department")
        self.assertEqual(doc.parent_department, get_root_of("Department"))

        frappe.delete_doc("Department", doc.name)
        self.assertFalse(frappe.db.exists("Department", doc.name))

    def test_root_department_inserted_again(self):
        from frappe.utils.nestedset import get_root_of

        from erpnext.setup.setup_wizard.operations.install_fixtures import install_post_company_fixtures

        frappe.db.savepoint("before_test_root_department")
        self.addCleanup(frappe.db.rollback, save_point="before_test_root_department")
        root = get_root_of("Department")
        root_bounds = frappe.db.get_value("Department", root, ["lft", "rgt"])

        # A new company's fixtures insert the root again, ignoring the duplicate, and its departments under it
        company = frappe.get_doc({"doctype": "Company", "company_name": "_Test Department Company", "abbr": "_TDC", "default_currency": "INR"})
        company.db_insert()
        install_post_company_fixtures(frappe._dict({"company_name": company.name}))

        self.assertEqual(get_root_of("Department"), root)
        self.assertFalse(frappe.db.get_value("Department", root, "parent_department"))
        lft, rgt = frappe.db.get_value("Department", root, ["lft", "rgt"])
        self.assertEqual(lft, root_bounds[0])
        accounts = frappe.db.get_value("Department", "Accounts - _TDC", ["parent_department", "lft", "rgt"], as_dict=1)
        self.assertEqual(accounts.parent_department, root)
        self.assertTrue(lft < accounts.lft < accounts.rgt < rgt)

    def test_get_children(self):
        from frappe.utils.nestedset import get_root_of

        from erpnext.hr.doctype.department.department import get_children

        frappe.db.savepoint("before_test_department_children")
        self.addCleanup(frappe.db.rollback, save_point="before_test_department_children")
        root = get_root_of("Department")
        department = create_department("_Test Tree Department", parent_department=root)

        children = get_children("Department", root, department.company)
        self.assertIn(department.name, [d.value for d in children])

    def test_parent_from_another_company_is_refused(self):
        from frappe.utils.nestedset import get_root_of

        group = frappe.get_doc({
            "doctype": "Department",
            "department_name": "_Test Company Group Department",
            "company": "_Test Company",
            "is_group": 1,
        }).insert()
        department = frappe.get_doc({
            "doctype": "Department",
            "department_name": "_Test Other Company Department",
            "company": "_Test Company 1",
            "parent_department": group.name,
        })
        self.assertRaisesRegex(frappe.ValidationError, "belongs to another company", department.insert)

        # the root is shared by all companies
        department.parent_department = get_root_of("Department")
        department.insert()
        self.assertEqual(department.parent_department, get_root_of("Department"))

    def test_company_change(self):
        def make_department(department_name, parent_department=None, is_group=0):
            return frappe.get_doc({
                "doctype": "Department",
                "department_name": department_name,
                "company": "_Test Company",
                "parent_department": parent_department,
                "is_group": is_group,
            }).insert()

        def move_to_other_company(department):
            department.reload()
            department.company = "_Test Company 1"
            department.save()

        group = make_department("_Test Company Change Group", is_group=1)
        make_department("_Test Company Change Child", parent_department=group.name)
        self.assertRaisesRegex(frappe.ValidationError, "child departments of another company", move_to_other_company, group)

        empty_group = make_department("_Test Company Change Empty Group", is_group=1)
        move_to_other_company(empty_group)
        self.assertEqual(frappe.db.get_value("Department", empty_group.name, "company"), "_Test Company 1")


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
