import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.doctype.bundled_item.bundled_item import get_items_from_product_bundle
from erpnext.tests.utils import get_user_without_roles


class TestBundledItem(FrappeTestCase):
	def test_product_bundle_items_are_for_desk_users(self):
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_items_from_product_bundle, {"item_code": "_Test Item", "quantity": 1})
