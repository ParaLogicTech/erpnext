import frappe
from crm.crm.utils import get_shipping_address
from frappe.test_runner import make_test_objects
from frappe.tests.utils import FrappeTestCase


class TestUtils(FrappeTestCase):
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
