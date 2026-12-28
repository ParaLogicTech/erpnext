import frappe
from crm.crm.utils import get_shipping_address
from frappe.tests import IntegrationTestCase
from frappe.tests.utils import make_test_objects


class TestUtils(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_test_objects("Address", ADDRESS_RECORDS)

	def test_get_party_shipping_address(self):
		address = get_shipping_address("Customer", "_Test Customer 1")
		self.assertEqual(address, get_address_name("_Test Billing Address 2 Title"))

	def test_get_party_shipping_address2(self):
		address = get_shipping_address("Customer", "_Test Customer 2")
		self.assertEqual(address, get_address_name("_Test Shipping Address 2 Title"))

	def test_get_children_tree_args(self):
		from erpnext.accounts.utils import get_children

		# the tree view sends is_root as "true" for the root node and as "" for child nodes
		roots = [d.value for d in get_children("Account", "_Test Company", "_Test Company", is_root="true")]
		self.assertIn("Application of Funds (Assets) - _TC", roots)

		children = [d.value for d in get_children(
			"Account", "Application of Funds (Assets) - _TC", "_Test Company", is_root="",
		)]
		self.assertIn("Current Assets - _TC", children)
		self.assertNotIn("Application of Funds (Assets) - _TC", children)


def get_address_name(address_title):
	# Addresses are named by a naming series
	return frappe.db.get_value("Address", {"address_title": address_title})


ADDRESS_RECORDS = [
	{
		"doctype": "Address",
		"address_type": "Billing",
		"address_line1": "Address line 1",
		"address_title": "_Test Billing Address Title",
		"city": "Lagos",
		"country": "Nigeria",
		"links": [
			{
				"link_doctype": "Customer",
				"link_name": "_Test Customer 2",
				"doctype": "Dynamic Link",
			},
		],
	},
	{
		"doctype": "Address",
		"address_type": "Shipping",
		"address_line1": "Address line 2",
		"address_title": "_Test Shipping Address 1 Title",
		"city": "Lagos",
		"country": "Nigeria",
		"links": [
			{
				"link_doctype": "Customer",
				"link_name": "_Test Customer 2",
				"doctype": "Dynamic Link",
			},
		],
	},
	{
		"doctype": "Address",
		"address_type": "Shipping",
		"address_line1": "Address line 3",
		"address_title": "_Test Shipping Address 2 Title",
		"city": "Lagos",
		"country": "Nigeria",
		"is_shipping_address": "1",
		"links": [
			{
				"link_doctype": "Customer",
				"link_name": "_Test Customer 2",
				"doctype": "Dynamic Link",
			},
		],
	},
	{
		"doctype": "Address",
		"address_type": "Billing",
		"address_line1": "Address line 4",
		"address_title": "_Test Billing Address 2 Title",
		"city": "Lagos",
		"country": "Nigeria",
		"is_shipping_address": "1",
		"links": [
			{
				"link_doctype": "Customer",
				"link_name": "_Test Customer 1",
				"doctype": "Dynamic Link",
			},
		],
	},
]


class TestAccountTree(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_account_tree")
		self.addCleanup(frappe.db.rollback, save_point="before_test_account_tree")

	def test_add_account(self):
		from erpnext.accounts.utils import add_ac

		# the tree sends the parent node as "parent"
		name = add_ac(frappe._dict({
			"account_name": "_Test Tree Account", "parent": "Current Assets - _TC", "company": "_Test Company",
			"is_group": 0, "is_root": "false", "ignore_permissions": 1,
		}))
		self.assertEqual(name, "_Test Tree Account - _TC")
		self.assertEqual(frappe.db.get_value("Account", name, ["parent_account", "root_type", "freeze_account"]),
			("Current Assets - _TC", "Asset", "No"))

		root = add_ac(frappe._dict({
			"account_name": "_Test Tree Root", "parent": "_Test Company", "company": "_Test Company",
			"is_group": 1, "is_root": "true", "root_type": "Asset",
		}))
		self.assertEqual(frappe.db.get_value("Account", root, ["parent_account", "is_group"]), (None, 1))

	def test_add_cost_center(self):
		from erpnext.accounts.utils import add_cc

		# the root node of the cost center tree is the company
		name = add_cc(frappe._dict({
			"cost_center_name": "_Test Tree Cost Center", "parent": "_Test Company", "company": "_Test Company",
			"is_group": 0, "is_root": "false",
		}))
		self.assertEqual(frappe.db.get_value("Cost Center", name, "parent_cost_center"), "_Test Company - _TC")

		child = add_cc(frappe._dict({
			"cost_center_name": "_Test Tree Child Cost Center", "parent": "_Test Cost Center 2 - _TC",
			"company": "_Test Company", "is_group": 0, "is_root": "false",
		}))
		self.assertEqual(frappe.db.get_value("Cost Center", child, "parent_cost_center"), "_Test Cost Center 2 - _TC")

	def test_update_cost_center(self):
		from erpnext.accounts.doctype.cost_center.test_cost_center import create_cost_center
		from erpnext.accounts.utils import update_cost_center

		create_cost_center(cost_center_name="_Test Renumbered Cost Center")
		create_cost_center(cost_center_name="_Test Numbered Cost Center")
		update_cost_center("_Test Numbered Cost Center - _TC", "_Test Numbered Cost Center", "900", "_Test Company", False)

		name = update_cost_center("_Test Renumbered Cost Center - _TC", " _Test Renamed Cost Center ", " 100 ",
			"_Test Company", False)
		self.assertEqual(name, "100 - _Test Renamed Cost Center - _TC")
		self.assertEqual(frappe.db.get_value("Cost Center", name, ["cost_center_number", "cost_center_name"]),
			("100", "_Test Renamed Cost Center"))

		# a number used by another cost center
		self.assertRaisesRegex(frappe.ValidationError, "Number 900 is already used", update_cost_center,
			name, "_Test Renamed Cost Center", "900", "_Test Company", False)

		# removing the number
		name = update_cost_center(name, "_Test Renamed Cost Center", None, "_Test Company", False)
		self.assertEqual(name, "_Test Renamed Cost Center - _TC")
		self.assertEqual(frappe.db.get_value("Cost Center", name, "cost_center_number"), "")

		# nothing to rename
		self.assertIsNone(update_cost_center(name, "_Test Renamed Cost Center", "", "_Test Company", False))

	def test_get_coa(self):
		from erpnext.accounts.utils import get_coa

		roots = get_coa("Account", "All Accounts", True, chart="Standard")
		self.assertIn("Application of Funds (Assets)", [d["value"] for d in roots])
		self.assertEqual({d["parent_account"] for d in roots}, {None})

		# expanding a node uses the chart of the last call
		children = get_coa("Account", "Application of Funds (Assets)", False)
		self.assertIn("Current Assets", [d["value"] for d in children])


class TestFiscalYearLookup(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_fiscal_year_lookup")
		self.addCleanup(frappe.db.rollback, save_point="before_test_fiscal_year_lookup")
		frappe.cache.delete_value("fiscal_years")
		self.addCleanup(frappe.cache.delete_value, "fiscal_years")

	def test_lookup_by_name_then_date(self):
		from erpnext.accounts.utils import get_fiscal_year

		self.assertEqual(get_fiscal_year(fiscal_year="_Test Fiscal Year 2020", company="_Test Company")[0],
			"_Test Fiscal Year 2020")
		# finding a year by name doesn't hide the other years from later lookups
		self.assertEqual(get_fiscal_year("2021-06-01", company="_Test Company")[0], "_Test Fiscal Year 2021")

	def test_year_not_found(self):
		from erpnext.accounts.utils import FiscalYearError, get_fiscal_year

		self.assertRaisesRegex(FiscalYearError, "not in any active Fiscal Year", get_fiscal_year, "2001-06-01", verbose=0)

	def test_validate_fiscal_year(self):
		from erpnext.accounts.utils import validate_fiscal_year

		validate_fiscal_year("2021-06-01", "_Test Fiscal Year 2021", "_Test Company")
		self.assertRaisesRegex(frappe.ValidationError, "not in Fiscal Year _Test Fiscal Year 2020",
			validate_fiscal_year, "2021-06-01", "_Test Fiscal Year 2020", "_Test Company")

		# a document gets the right year instead
		doc = frappe._dict({"fiscal_year": "_Test Fiscal Year 2020"})
		validate_fiscal_year("2021-06-01", "_Test Fiscal Year 2020", "_Test Company", doc=doc)
		self.assertEqual(doc.fiscal_year, "_Test Fiscal Year 2021")


class TestCountOn(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.accounts.doctype.account.test_account import create_account
		from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		cls.account = create_account(account_name="_Test Count Receivable", account_type="Receivable",
			parent_account="Accounts Receivable - _TC", company="_Test Company")

		invoices = [create_sales_invoice(debit_to=cls.account, rate=100, posting_date="2026-03-10") for _i in range(3)]
		for invoice, amount in zip(invoices[:2], (100, 40), strict=True):
			payment = get_payment_entry("Sales Invoice", invoice.name)
			payment.posting_date = "2026-03-20"
			payment.reference_no = "1"
			payment.reference_date = "2026-03-20"
			payment.paid_amount = payment.received_amount = amount
			payment.references[0].allocated_amount = amount
			payment.insert()
			payment.submit()

	def setUp(self):
		frappe.db.savepoint("before_test_count_on")
		self.addCleanup(frappe.db.rollback, save_point="before_test_count_on")

	def test_invoices_outstanding(self):
		from erpnext.accounts.utils import get_count_on

		self.assertEqual(get_count_on(self.account, "invoiced_amount", "2026-03-15"), 3)
		# the paid invoice is left out, the partly paid one stays
		self.assertEqual(get_count_on(self.account, "invoiced_amount", "2026-03-20"), 2)
		# other fields count the entries
		self.assertEqual(get_count_on(self.account, "sales_invoice", "2026-03-20"), 5)

	def test_dates_outside_fiscal_years(self):
		from erpnext.accounts.utils import get_count_on

		# before any fiscal year
		self.assertEqual(get_count_on(self.account, "invoiced_amount", "2001-01-01"), 0)
		# after the last fiscal year, and without a date, every entry counts
		self.assertEqual(get_count_on(self.account, "invoiced_amount", "2099-01-01"), 2)
		self.assertEqual(get_count_on(self.account, "invoiced_amount", None), 2)


class TestFormatting(IntegrationTestCase):
	def test_format_account(self):
		from erpnext.accounts.utils import format_account

		frappe.db.set_value("Account", "_Test Bank - _TC", "account_number", "1101")
		self.addCleanup(frappe.db.set_value, "Account", "_Test Bank - _TC", "account_number", None)
		frappe.clear_document_cache("Account", "_Test Bank - _TC")

		self.assertEqual(format_account("_Test Bank - _TC"), "1101 - _Test Bank")
		self.assertEqual(format_account("_Test Bank - _TC", "account_number"), "1101")
		self.assertEqual(format_account("_Test Bank - _TC", "account_name"), "_Test Bank")
		self.assertEqual(format_account("_Test Cash - _TC"), "_Test Cash")
		self.assertEqual(format_account(None, default="-"), "-")

	def test_format_cost_center(self):
		from erpnext.accounts.utils import format_cost_center

		self.assertEqual(format_cost_center("_Test Cost Center - _TC"), "_Test Cost Center")
		self.assertEqual(format_cost_center(None), "")

	def test_naming_series_variables(self):
		from erpnext.accounts.utils import parse_naming_series_variable

		doc = frappe._dict({"posting_date": "2021-06-01", "company": "_Test Company"})
		self.assertEqual(parse_naming_series_variable(doc, "FY"), "_Test Fiscal Year 2021")
		self.assertEqual(parse_naming_series_variable(frappe._dict({"transaction_date": "2020-06-01"}), "FY"),
			"_Test Fiscal Year 2020")
		self.assertEqual(parse_naming_series_variable(doc, "CO"), "_TC")

		frappe.db.savepoint("before_test_branch")
		self.addCleanup(frappe.db.rollback, save_point="before_test_branch")
		frappe.get_doc({"doctype": "Branch", "branch": "_Test Naming Branch", "abbreviation": "TNB"}).insert()
		self.assertEqual(parse_naming_series_variable(frappe._dict({"branch": "_Test Naming Branch"}), "BR"), "TNB")
