# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, getdate, nowdate

from erpnext.projects.doctype.project.project_mappers import create_service_warranties
from erpnext.projects.doctype.project.test_project import create_project
from erpnext.projects.doctype.service_warranty.service_warranty import set_warranty_service_expired
from erpnext.projects.doctype.task.test_task import make_service_template
from erpnext.tests.utils import assert_raises_and_rollback

PROVISION_ACCOUNT = "Unsecured Loans - _TC"
EXPENSE_ACCOUNT = "Sales Expenses - _TC"


class TestServiceWarranty(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_service_warranty")
		self.addCleanup(frappe.db.rollback, save_point="before_test_service_warranty")

	def test_create_from_project(self):
		warranty_template = make_service_template(includes_service_warranty=1, warranty_validity=12)
		other_template = make_service_template()
		project = create_project(expected_start_date=add_days(nowdate(), -10), service_templates=[
			{"service_template": warranty_template.name},
			{"service_template": other_template.name},
		])

		# Only Projects with a template that includes a warranty
		without_warranty = create_project(service_templates=[{"service_template": other_template.name}])
		self.assertRaises(frappe.ValidationError, create_service_warranties, without_warranty.name)

		names = create_service_warranties(project.name)
		self.assertEqual(len(names), 1)
		warranty = frappe.get_doc("Service Warranty", names[0])
		self.assertEqual((warranty.service_template, warranty.service_template_detail, warranty.status),
			(warranty_template.name, project.service_templates[0].name, "Active"))
		# Valid for the template's months from the day the Project is ready to close (today when not set)
		self.assertEqual(getdate(warranty.valid_from), getdate())
		self.assertEqual(getdate(warranty.valid_upto), add_days(add_months(getdate(), 12), -1))

		project.reload()
		self.assertEqual([d.has_service_warranty for d in project.service_templates], [1, 0])
		self.assertRaises(frappe.ValidationError, create_service_warranties, project.name)

		warranty.cancel()
		project.reload()
		self.assertEqual([d.has_service_warranty for d in project.service_templates], [0, 0])

	def test_provision_entries(self):
		template = make_service_template(includes_service_warranty=1, warranty_validity=6,
			warranty_provision_amount=1000)
		# The cost center comes from the Project
		project = create_project(cost_center="_Test Cost Center - _TC",
			service_templates=[{"service_template": template.name}])

		# The accounts come from the Company, where none are set
		warranty = make_warranty(project, template)
		warranty.insert()
		assert_raises_and_rollback(self, frappe.ValidationError, warranty.submit)

		warranty.reload()
		warranty.warranty_provision_account = PROVISION_ACCOUNT
		warranty.warranty_expense_account = EXPENSE_ACCOUNT
		warranty.save()
		warranty.submit()
		self.assertEqual(warranty.warranty_provision_amount, 1000)
		self.assertEqual(get_gl_entries(warranty), [(EXPENSE_ACCOUNT, 1000, 0), (PROVISION_ACCOUNT, 0, 1000)])

		warranty.cancel()
		self.assertEqual(get_gl_entries(warranty), [])

	def test_validations(self):
		template = make_service_template(includes_service_warranty=1, warranty_validity=12)
		project = create_project(expected_start_date=add_days(nowdate(), -10),
			service_templates=[{"service_template": template.name}])

		def assert_invalid(project, template, **args):
			self.assertRaises(frappe.ValidationError, make_warranty(project, template, **args).insert)

		# The template must include a warranty and be on the Project
		without_warranty = make_service_template(warranty_validity=12)
		assert_invalid(create_project(service_templates=[{"service_template": without_warranty.name}]), without_warranty)
		assert_invalid(create_project(), template)

		# Not before the Project's date, nor in the future
		assert_invalid(project, template, valid_from=add_days(nowdate(), -11))
		assert_invalid(project, template, valid_from=add_days(nowdate(), 1))

		# One warranty per template row
		make_warranty(project, template).submit()
		assert_invalid(project, template)

	def test_expiry(self):
		template = make_service_template(includes_service_warranty=1, warranty_validity=12)
		project = create_project(expected_start_date=add_months(nowdate(), -24),
			service_templates=[{"service_template": template.name}])

		warranty = make_warranty(project, template, valid_from=add_months(nowdate(), -18))
		warranty.submit()
		self.assertEqual(warranty.status, "Expired")
		warranty.cancel()

		warranty = make_warranty(project, template, valid_from=add_days(nowdate(), -5))
		warranty.submit()
		self.assertEqual(warranty.status, "Active")

		# The daily job expires warranties past their date
		warranty.db_set("valid_upto", add_days(nowdate(), -1))
		set_warranty_service_expired()
		self.assertEqual(frappe.db.get_value("Service Warranty", warranty.name, "status"), "Expired")


def make_warranty(project, template, **args):
	warranty = frappe.new_doc("Service Warranty")
	warranty.update({
		"project": project.name,
		"service_template": template.name,
		"posting_date": nowdate(),
		"valid_from": nowdate(),
		**args,
	})
	return warranty


def get_gl_entries(doc):
	return [tuple(d) for d in frappe.get_all("GL Entry",
		filters={"voucher_type": doc.doctype, "voucher_no": doc.name},
		fields=["account", "debit", "credit"],
		order_by="account",
		as_list=True,
	)]
