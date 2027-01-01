# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import getdate

from erpnext.buying.report.item_default_supplier.item_default_supplier import (
	ItemDefaultSupplier,
	set_default_suppliers,
)
from erpnext.setup.doctype.item_default_rule.test_item_default_rule import GLOBAL_DEFAULTS, set_global_defaults
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.tests.utils import get_user_without_roles

COMPANY = "_Test Company"
ITEM = "_Test Default Supplier Item"
BRAND = "_Test Supplier Rule Brand"
OTHER_BRAND = "_Test Supplier Rule Brand 2"
ITEM_GROUP = "_Test Supplier Rule Item Group"
SUPPLIER = "_Test Supplier 1"
OTHER_SUPPLIER = "_Test Supplier 2"


class TestItemDefaultSupplier(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(ITEM, {"is_stock_item": 1})
		for brand in (BRAND, OTHER_BRAND):
			if not frappe.db.exists("Brand", brand):
				frappe.get_doc({"doctype": "Brand", "brand": brand}).insert()
		if not frappe.db.exists("Item Group", ITEM_GROUP):
			frappe.get_doc({"doctype": "Item Group", "item_group_name": ITEM_GROUP,
				"parent_item_group": "_Test Item Group"}).insert()

	def setUp(self):
		frappe.db.savepoint("before_test_item_default_supplier")
		self.addCleanup(frappe.db.rollback, save_point="before_test_item_default_supplier")

	def test_suggestion(self):
		old = [receipt(SUPPLIER, 10, f"2025-{month:02}-10") for month in range(6, 12)]
		recent = [receipt(OTHER_SUPPLIER, 1, date) for date in ("2026-05-10", "2026-06-10", "2026-06-20")]

		# Recent receipts decide
		row = get_totals(old + recent)
		self.assertEqual((row.main_supplier, row.main_share, row.recent_supplier, row.recent_share), (SUPPLIER, 95.2, OTHER_SUPPLIER, 100))
		self.assertEqual((row.based_on_recent, row.suggested_supplier), (True, OTHER_SUPPLIER))
		row.current_supplier = SUPPLIER
		set_status([row])
		self.assertEqual(row.status, "Changed")

		# Too few recent ones: the whole period decides
		row = get_totals(old + recent[:2])
		self.assertEqual((row.based_on_recent, row.suggested_supplier), (False, SUPPLIER))
		set_status([row])
		self.assertEqual(row.status, "Suggest")

		row.current_supplier = SUPPLIER
		set_status([row])
		self.assertEqual(row.status, "Matches")

		# Below the share threshold: no suggestion
		row = get_totals(old[:3] + [receipt(OTHER_SUPPLIER, 10, f"2025-{month:02}-20") for month in range(6, 9)])
		self.assertEqual((row.main_share, row.suggested_supplier), (50, None))
		set_status([row])
		self.assertEqual(row.status, "Mixed")

	def test_actions(self):
		make_rule({"brand": BRAND}, OTHER_SUPPLIER)
		frappe.db.set_value("Item Default Rule", {"company": COMPANY, "item_group": "_Test Item Group", "brand": ["is", "not set"]},
			"default_supplier", SUPPLIER)

		def suggest(**row):
			return frappe._dict(row, status="Suggest", suggested_supplier=SUPPLIER)

		rows = [
			suggest(brand=BRAND, items=1),
			suggest(brand=OTHER_BRAND, items=5),
			suggest(brand=OTHER_BRAND, items=4),
		]
		set_actions(rows, ["brand"])
		self.assertEqual([(d.action, d.action_note) for d in rows], [
			("Update Rule", None), ("Create Rule", None), (None, "Too few items (4)"),
		])

		# The parent group's rule already sets it
		row = suggest(item_group=ITEM_GROUP, items=10)
		set_actions([row], ["item_group"])
		self.assertEqual((row.action, row.status, row.current_supplier), (None, "Matches", SUPPLIER))
		self.assertEqual(row.action_note, "Covered by _Test Item Group - _Test Company")

		row = suggest(item_code=ITEM)
		set_actions([row], ["item_code"])
		self.assertEqual(row.action, "Set on Item")

	def test_created_rule_sets_only_the_supplier(self):
		set_global_defaults(self, GLOBAL_DEFAULTS)
		set_default_suppliers(COMPANY, [{"brand": OTHER_BRAND, "supplier": SUPPLIER}])

		rule = frappe.get_doc("Item Default Rule", {"brand": OTHER_BRAND})
		self.assertEqual(rule.default_supplier, SUPPLIER)
		for fieldname in GLOBAL_DEFAULTS:
			self.assertFalse(rule.get(fieldname), fieldname)

	def test_set_default_suppliers(self):
		result = set_default_suppliers(COMPANY, [
			{"item_code": ITEM, "supplier": SUPPLIER},
			{"brand": OTHER_BRAND, "supplier": SUPPLIER},
		])
		self.assertEqual(result, {"items": 1, "rules_created": 1, "rules_updated": 0})
		self.assertEqual(frappe.db.get_value("Item", ITEM, "default_supplier"), SUPPLIER)

		rule_name = f"{OTHER_BRAND} - Default Supplier - _TC"
		self.assertEqual(frappe.db.get_value("Item Default Rule", rule_name, ["brand", "default_supplier"]), (OTHER_BRAND, SUPPLIER))

		result = set_default_suppliers(COMPANY, frappe.as_json([
			{"item_code": ITEM, "supplier": SUPPLIER},
			{"brand": OTHER_BRAND, "supplier": OTHER_SUPPLIER},
		]))
		self.assertEqual(result, {"items": 0, "rules_created": 0, "rules_updated": 1})
		self.assertEqual(frappe.db.get_value("Item Default Rule", rule_name, "default_supplier"), OTHER_SUPPLIER)

		self.assertRaises(frappe.ValidationError, set_default_suppliers, COMPANY, [{"supplier": SUPPLIER}])
		self.assertRaises(frappe.ValidationError, set_default_suppliers, COMPANY, [{"item_code": ITEM, "supplier": "_No Such Supplier"}])

		# No report permission
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, set_default_suppliers, COMPANY, [{"item_code": ITEM, "supplier": OTHER_SUPPLIER}])


def receipt(supplier, qty, posting_date):
	return frappe._dict(supplier=supplier, qty=qty, posting_date=getdate(posting_date), item_code=ITEM, item_name=ITEM)


def get_totals(lines):
	report = ItemDefaultSupplier({"company": COMPANY, "threshold": 70})
	report.recent_from = getdate("2026-03-31")
	return report.calculate_group_totals(lines, "item_code", ITEM, {"item_code": ITEM})


def set_status(rows):
	report = ItemDefaultSupplier({"company": COMPANY})
	report.data = rows
	report.set_status()


def set_actions(rows, group_by):
	report = ItemDefaultSupplier({"company": COMPANY})
	report.data, report.group_by = rows, group_by
	report.set_actions()


def make_rule(filters, supplier):
	return frappe.get_doc({
		"doctype": "Item Default Rule",
		"item_default_rule_name": "_Test Supplier Rule " + " ".join(filters.values()),
		"company": COMPANY,
		"default_supplier": supplier,
		**filters,
	}).insert()
