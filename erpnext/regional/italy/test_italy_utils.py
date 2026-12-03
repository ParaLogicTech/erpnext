import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.regional.italy.utils import download_e_invoice_file
from erpnext.tests.utils import get_user_without_roles


class TestItalyUtils(FrappeTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")

	def test_download_e_invoice_file(self):
		self.assertRaises(frappe.DoesNotExistError, download_e_invoice_file, "../../site_config.json")

		si = create_sales_invoice()
		file = frappe.get_doc({
			"doctype": "File",
			"file_name": "_Test E-Invoice.xml",
			"attached_to_doctype": "Sales Invoice",
			"attached_to_name": si.name,
			"is_private": 1,
			"content": "<test/>",
		}).insert()

		download_e_invoice_file(file.file_name)
		self.assertEqual(frappe.local.response.filename, file.file_name)
		self.assertEqual(frappe.local.response.filecontent, "<test/>")

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, download_e_invoice_file, file.file_name)
