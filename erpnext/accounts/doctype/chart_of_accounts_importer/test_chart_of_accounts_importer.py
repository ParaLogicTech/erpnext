# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import csv
import io
import os

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils.xlsxutils import make_xlsx

from erpnext.accounts.doctype.chart_of_accounts_importer.chart_of_accounts_importer import (
	download_template,
	get_coa,
	get_template,
	import_coa,
	validate_company,
)
from erpnext.tests.utils import get_user_without_roles

COMPANY = "_Test CoA Import Company"
ABBR = "_TCI"
HEADER = ["Account Name", "Parent Account", "Account Number", "Parent Account Number", "Is Group", "Account Type",
	"Root Type", "Account Currency"]
# numbered accounts under the sample template's accounts
EXTRA_ROWS = [
	["Current Assets", "Application Of Funds(Assets)", "1100", "", 1, "", "Asset", ""],
	["Petty Cash", "Current Assets", "1110", "1100", 0, "Cash", "Asset", ""],
	["Sales", "Income", "4100", "", 0, "", "Income", ""],
]


def get_sample_rows(company=COMPANY):
	return list(csv.reader(io.StringIO(get_template("Sample Template", company).getvalue())))[1:]


class TestChartofAccountsImporter(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_coa_importer")
		self.addCleanup(frappe.db.rollback, save_point="before_test_coa_importer")

		if not frappe.db.exists("Company", COMPANY):
			frappe.get_doc({
				"doctype": "Company",
				"company_name": COMPANY,
				"abbr": ABBR,
				"default_currency": "INR",
				# no regional setup, which would commit
				"country": "Canada",
			}).insert()

	def make_file(self, rows, extension="csv", header=HEADER):
		rows = [header, *rows] if header else rows
		if extension == "xlsx":
			content = make_xlsx(rows, "Chart of Accounts").getvalue()
		else:
			out = io.StringIO()
			csv.writer(out).writerows(rows)
			content = out.getvalue()

		file = frappe.get_doc({
			"doctype": "File",
			"file_name": f"_test_coa.{extension}",
			"content": content,
			"is_private": 1,
		}).insert()
		self.addCleanup(lambda: os.path.exists(file.get_full_path()) and os.remove(file.get_full_path()))
		return file.file_url

	def assertImportFails(self, rows, message, **kwargs):
		file_url = self.make_file(rows, **kwargs)
		with self.assertRaises(frappe.ValidationError) as error:
			import_coa(file_url, COMPANY)
		self.assertIn(message, str(error.exception))

	def test_import(self):
		old_account = f"Debtors - {ABBR}"
		self.assertTrue(frappe.db.exists("Account", old_account))

		import_coa(self.make_file(get_sample_rows() + EXTRA_ROWS), COMPANY)

		self.assertFalse(frappe.db.exists("Account", old_account))
		petty_cash = frappe.db.get_value("Account", {"company": COMPANY, "account_number": "1110"},
			["account_name", "parent_account", "account_type", "root_type", "is_group", "account_currency"], as_dict=1)
		self.assertEqual(petty_cash, {
			"account_name": "Petty Cash",
			"parent_account": f"1100 - Current Assets - {ABBR}",
			"account_type": "Cash",
			"root_type": "Asset",
			"is_group": 0,
			"account_currency": "INR",
		})
		self.assertEqual(frappe.db.get_value("Account", f"1100 - Current Assets - {ABBR}", "parent_account"),
			f"Application Of Funds(Assets) - {ABBR}")
		self.assertEqual(frappe.db.get_value("Account", f"Income - {ABBR}", ["is_group", "root_type"]), (1, "Income"))
		self.assertEqual(frappe.db.get_value("Company", COMPANY, "default_payable_account"), f"Accounts Payable - {ABBR}")

	def test_import_rows_without_currency(self):
		# as the Blank Template has them, and spreadsheets save rows with empty cells at the end; blank rows are skipped
		import_coa(self.make_file([*(row[:7] for row in get_sample_rows()), [], [""] * 8]), COMPANY)
		self.assertEqual(frappe.db.get_value("Account", f"Sample Bank - {ABBR}", "account_currency"), "INR")

	def test_import_from_excel(self):
		import_coa(self.make_file(get_sample_rows() + EXTRA_ROWS, "xlsx"), COMPANY)
		self.assertTrue(frappe.db.exists("Account", f"4100 - Sales - {ABBR}"))

	def test_preview(self):
		file_url = self.make_file(get_sample_rows() + EXTRA_ROWS)
		roots = get_coa("Chart of Accounts Importer", "All Accounts", file_name=file_url)
		self.assertCountEqual([d["value"] for d in roots], [
			"Application Of Funds(Assets)", "Sources Of Funds(Liabilities)", "Equity", "Expenses", "Income",
		])

		children = get_coa("Chart of Accounts Importer", "1100 - Current Assets", file_name=file_url)
		self.assertEqual([(d["value"], d["expandable"]) for d in children], [("1110 - Petty Cash", 0)])
		self.assertEqual(get_coa("Chart of Accounts Importer", "All Accounts", file_name=file_url, for_validate=1),
			{"show_import_button": 1})

	def test_invalid_files(self):
		rows = get_sample_rows()
		self.assertImportFails([row[:7] for row in rows], "Columns are not according to template", header=HEADER[:7])
		self.assertImportFails([], "No data found")
		self.assertImportFails([row for row in rows if row[6] != "Equity" or row[1]], "Please add Root Account for - Equity")
		self.assertImportFails(
			[*rows, ["Petty Cash", "Current Assets", "", "", 0, "Cash", "Asset", "INR"]],
			"The parent account <strong>Current Assets</strong> does not exists",
		)
		self.assertImportFails([*rows, ["", "Income", "", "", 0, "", "Income", "INR"]], "Please enter Account Name")
		self.assertImportFails(
			[*rows, ["Others", "", "", "", 1, "", "Other", "INR"]],
			"Root Type for Others must be one of",
		)
		self.assertImportFails(rows, "'Parent Account' column",
			header=["Account Name", "Parent", *HEADER[2:]])

		file = frappe.get_doc({"doctype": "File", "file_name": "_test_coa.txt", "content": "x", "is_private": 1}).insert()
		self.addCleanup(lambda: os.path.exists(file.get_full_path()) and os.remove(file.get_full_path()))
		self.assertRaises(frappe.ValidationError, import_coa, file.file_url, COMPANY)
		self.assertRaises(frappe.PermissionError, import_coa, "/private/files/_test_missing_coa.csv", COMPANY)

	def test_company_checks(self):
		frappe.db.set_value("Company", COMPANY, "parent_company", "_Test Company")
		self.assertRaisesRegex(frappe.ValidationError, "is a child company", validate_company, COMPANY)
		frappe.db.set_value("Company", COMPANY, "allow_account_creation_against_child_company", 1)
		validate_company(COMPANY)

		frappe.get_doc({"doctype": "GL Entry", "company": COMPANY, "account": f"Cash - {ABBR}"}).db_insert()
		self.assertRaisesRegex(frappe.ValidationError, "Transactions against the Company already exist",
			validate_company, COMPANY)

	def test_download_template(self):
		download_template("CSV", "Sample Template", COMPANY)
		rows = list(csv.reader(io.StringIO(frappe.response["result"])))
		self.assertEqual(rows[0], HEADER)
		self.assertIn(["Sample Bank", "Bank Accounts", "", "", "0", "Bank", "Asset", "INR"], rows)

		download_template("CSV", "Blank Template", COMPANY)
		rows = list(csv.reader(io.StringIO(frappe.response["result"])))
		self.assertIn(["", "", "", "", "1", "", "Equity", ""], rows)
		self.assertIn(["", "", "", "", "0", "Payable", "Liability", ""], rows)

		download_template("Excel", "Sample Template", COMPANY)
		self.assertEqual(frappe.response["type"], "binary")
		self.assertTrue(frappe.response["filecontent"].startswith(b"PK"))

	def test_permissions(self):
		file_url = self.make_file(get_sample_rows())
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())

		self.assertRaises(frappe.PermissionError, import_coa, file_url, COMPANY)
		self.assertRaises(frappe.PermissionError, get_coa, "Chart of Accounts Importer", "All Accounts", file_name=file_url)
		self.assertRaises(frappe.PermissionError, download_template, "CSV", "Sample Template", COMPANY)
