# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe.model.rename_doc import rename_doc
from frappe.test_runner import make_test_records
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import cint

import erpnext
from erpnext import set_perpetual_inventory
from erpnext.accounts.doctype.account.test_account import create_account, get_inventory_account
from erpnext.stock import get_company_default_inventory_account
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.doctype.warehouse.warehouse import get_children
from erpnext.tests.utils import get_user_with_roles

test_records = frappe.get_test_records("Warehouse")

BRANCH = "_Test Warehouse Branch"
OTHER_BRANCH = "_Test Warehouse Branch 2"


class TestWarehouse(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		# committed, so the class's rollback doesn't remove them for later tests
		make_test_records("BOM", commit=True)
		super().setUpClass()

	def setUp(self):
		if not frappe.get_value("Item", "_Test Item"):
			make_test_records("Item")

	def test_parent_warehouse(self):
		parent_warehouse = frappe.get_doc("Warehouse", "_Test Warehouse Group - _TC")
		self.assertEqual(parent_warehouse.is_group, 1)

	def test_warehouse_hierarchy(self):
		p_warehouse = frappe.get_doc("Warehouse", "_Test Warehouse Group - _TC")

		child_warehouses = frappe.db.sql("""select name, is_group, parent_warehouse from `tabWarehouse` wh
			where wh.lft > %s and wh.rgt < %s""", (p_warehouse.lft, p_warehouse.rgt), as_dict=1)

		# other tests add warehouses and groups under it, so check the tree is consistent, not its contents
		self.assertTrue(child_warehouses)
		groups = [p_warehouse.name] + [d.name for d in child_warehouses if d.is_group]
		for child_warehouse in child_warehouses:
			self.assertIn(child_warehouse.parent_warehouse, groups)

	def test_tree_hides_stock_value_without_valuation_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		parent = frappe.db.get_value("Warehouse", "_Test Warehouse - _TC", "parent_warehouse")

		def get_nodes():
			return get_children("Warehouse", parent=parent, company="_Test Company")

		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=5, basic_rate=100)
		balances = {d.value: d.balance for d in get_nodes()}
		stock_value = frappe.db.get_value("Bin", {"warehouse": "_Test Warehouse - _TC"}, "sum(stock_value)")
		self.assertEqual(balances["_Test Warehouse - _TC"], stock_value)

		stock_user = get_user_with_roles("test_wh_stock_user@example.com", "Stock User")
		with change_settings("Stock Settings", {"restrict_stock_valuation_to_role": "Stock Manager"}):
			frappe.set_user(stock_user)
			nodes = get_nodes()
			self.assertTrue(nodes)
			self.assertFalse(any("balance" in d for d in nodes))
			frappe.set_user("Administrator")

	def test_warehouse_renaming(self):
		set_perpetual_inventory(1)
		create_warehouse("Test Warehouse for Renaming 1")
		account = get_inventory_account("_Test Company", "Test Warehouse for Renaming 1 - _TC")
		self.assertTrue(frappe.db.get_value("Warehouse", filters={"account": account}))

		# Rename with abbr
		if frappe.db.exists("Warehouse", "Test Warehouse for Renaming 2 - _TC"):
			frappe.delete_doc("Warehouse", "Test Warehouse for Renaming 2 - _TC")
		rename_doc("Warehouse", "Test Warehouse for Renaming 1 - _TC", "Test Warehouse for Renaming 2 - _TC")

		self.assertTrue(frappe.db.get_value("Warehouse",
			filters={"account": "Test Warehouse for Renaming 1 - _TC"}))

		# Rename without abbr
		if frappe.db.exists("Warehouse", "Test Warehouse for Renaming 3 - _TC"):
			frappe.delete_doc("Warehouse", "Test Warehouse for Renaming 3 - _TC")

		rename_doc("Warehouse", "Test Warehouse for Renaming 2 - _TC", "Test Warehouse for Renaming 3")

		self.assertTrue(frappe.db.get_value("Warehouse",
			filters={"account": "Test Warehouse for Renaming 1 - _TC"}))

		# Another rename with multiple dashes
		if frappe.db.exists("Warehouse", "Test - Warehouse - Company - _TC"):
			frappe.delete_doc("Warehouse", "Test - Warehouse - Company - _TC")
		rename_doc("Warehouse", "Test Warehouse for Renaming 3 - _TC", "Test - Warehouse - Company")

	def test_warehouse_merging(self):
		set_perpetual_inventory(1)

		create_warehouse("Test Warehouse for Merging 2")
		create_warehouse("Test Warehouse for Merging 1", {
			"account": get_warehouse_account("Test Warehouse for Merging 2", "_Test Company"),
		})

		make_stock_entry(item_code="_Test Item", target="Test Warehouse for Merging 1 - _TC",
			qty=1, rate=100)
		make_stock_entry(item_code="_Test Item", target="Test Warehouse for Merging 2 - _TC",
			qty=1, rate=100)

		existing_bin_qty = (
			cint(frappe.db.get_value("Bin",
				{"item_code": "_Test Item", "warehouse": "Test Warehouse for Merging 1 - _TC"}, "actual_qty"))
			+ cint(frappe.db.get_value("Bin",
				{"item_code": "_Test Item", "warehouse": "Test Warehouse for Merging 2 - _TC"}, "actual_qty"))
		)

		rename_doc("Warehouse", "Test Warehouse for Merging 1 - _TC",
			"Test Warehouse for Merging 2 - _TC", merge=True)

		self.assertFalse(frappe.db.exists("Warehouse", "Test Warehouse for Merging 1 - _TC"))

		bin_qty = frappe.db.get_value("Bin",
			{"item_code": "_Test Item", "warehouse": "Test Warehouse for Merging 2 - _TC"}, "actual_qty")

		self.assertEqual(bin_qty, existing_bin_qty)

		self.assertTrue(frappe.db.get_value("Warehouse",
			filters={"account": "Test Warehouse for Merging 2 - _TC"}))

	def test_warehouse_merging_keeps_reservations(self):
		from erpnext.manufacturing.doctype.work_order.test_work_order import make_wo_order_test_record

		create_warehouse("Test Warehouse for Merging 3")
		create_warehouse("Test Warehouse for Merging 4")

		wo = make_wo_order_test_record(qty=2, source_warehouse="Test Warehouse for Merging 3 - _TC")
		rename_doc("Warehouse", "Test Warehouse for Merging 3 - _TC", "Test Warehouse for Merging 4 - _TC", merge=True)

		for d in wo.required_items:
			self.assertEqual(frappe.db.get_value("Bin", {
				"item_code": d.item_code, "warehouse": "Test Warehouse for Merging 4 - _TC",
			}, "reserved_qty_for_production"), d.required_qty)

	def test_branch_comes_from_the_parent(self):
		make_branches()
		group = make_branch_warehouse("_Test Branch Group", is_group=1, branch=BRANCH)
		sub_group = make_branch_warehouse("_Test Branch Sub Group", parent=group, is_group=1)
		leaf = make_branch_warehouse("_Test Branch Leaf", parent=sub_group, branch=OTHER_BRANCH)
		own = make_branch_warehouse("_Test Branch Own Leaf", branch=OTHER_BRANCH)

		def get_branches():
			return [frappe.db.get_value("Warehouse", w, "branch") for w in (sub_group, leaf, own)]

		self.assertEqual(get_branches(), [BRANCH, BRANCH, OTHER_BRANCH])

		group_doc = frappe.get_doc("Warehouse", group)
		group_doc.branch = OTHER_BRANCH
		group_doc.save()
		self.assertEqual(get_branches(), [OTHER_BRANCH, OTHER_BRANCH, OTHER_BRANCH])

		group_doc.branch = None
		group_doc.save()
		self.assertEqual(get_branches(), [None, None, OTHER_BRANCH])

	def test_moved_group_takes_the_new_parent_branch(self):
		make_branches()
		group = make_branch_warehouse("_Test Branch Target Group", is_group=1, branch=BRANCH)
		moved = make_branch_warehouse("_Test Branch Moved Group", is_group=1)
		leaf = make_branch_warehouse("_Test Branch Moved Leaf", parent=moved, branch=OTHER_BRANCH)

		moved_doc = frappe.get_doc("Warehouse", moved)
		moved_doc.parent_warehouse = group
		moved_doc.save()

		self.assertEqual(frappe.db.get_value("Warehouse", moved, "branch"), BRANCH)
		self.assertEqual(frappe.db.get_value("Warehouse", leaf, "branch"), BRANCH)

	def test_parent_from_another_company_is_refused(self):
		other_company_root = get_root_warehouse_group("_Test Company 1")
		warehouse = frappe.get_doc({
			"doctype": "Warehouse",
			"warehouse_name": "_Test Other Company Child",
			"company": "_Test Company 1",
			"parent_warehouse": "_Test Warehouse Group - _TC",
		})
		self.assertRaisesRegex(frappe.ValidationError, "belongs to another company", warehouse.insert)

		warehouse.parent_warehouse = other_company_root
		warehouse.insert()
		self.assertEqual(warehouse.parent_warehouse, other_company_root)

		moved = frappe.get_doc("Warehouse", create_warehouse("_Test Moved To Other Company Warehouse"))
		moved.parent_warehouse = other_company_root
		self.assertRaisesRegex(frappe.ValidationError, "belongs to another company", moved.save)

	def test_company_change(self):
		other_company_root = get_root_warehouse_group("_Test Company 1")

		def move_to_other_company(warehouse):
			doc = frappe.get_doc("Warehouse", warehouse)
			doc.company = "_Test Company 1"
			doc.parent_warehouse = other_company_root
			doc.save()

		with_stock = create_warehouse("_Test Company Change With Stock")
		make_stock_entry(item_code="_Test Item", target=with_stock, qty=1, basic_rate=100)
		self.assertRaisesRegex(frappe.ValidationError, "stock ledger entries exist", move_to_other_company, with_stock)

		group = make_branch_warehouse("_Test Company Change Group", is_group=1)
		make_branch_warehouse("_Test Company Change Child", parent=group)
		self.assertRaisesRegex(frappe.ValidationError, "child warehouses of another company", move_to_other_company, group)

		empty_group = make_branch_warehouse("_Test Company Change Empty Group", is_group=1)
		move_to_other_company(empty_group)
		self.assertEqual(frappe.db.get_value("Warehouse", empty_group, "company"), "_Test Company 1")

	def test_account_change(self):
		new_account = get_warehouse_account("_Test Account Change Stock", "_Test Company")

		def change_account(warehouse):
			doc = frappe.get_doc("Warehouse", warehouse)
			doc.account = new_account
			doc.save()

		with_stock = create_warehouse("_Test Account Change With Stock")
		make_stock_entry(item_code="_Test Item", target=with_stock, qty=1, basic_rate=100)
		self.assertRaisesRegex(frappe.ValidationError, "stock ledger entries exist", change_account, with_stock)

		group = make_branch_warehouse("_Test Account Change Group", is_group=1)
		child = make_branch_warehouse("_Test Account Change Child", parent=group)
		make_stock_entry(item_code="_Test Item", target=child, qty=1, basic_rate=100)
		self.assertRaisesRegex(frappe.ValidationError, "stock ledger entries exist", change_account, group)

		without_stock = create_warehouse("_Test Account Change Without Stock")
		change_account(without_stock)
		self.assertEqual(frappe.db.get_value("Warehouse", without_stock, "account"), new_account)

		# setting the account it already posts to changes nothing
		inheriting = make_branch_warehouse("_Test Account Change Inheriting")
		make_stock_entry(item_code="_Test Item", target=inheriting, qty=1, basic_rate=100)
		doc = frappe.get_doc("Warehouse", inheriting)
		doc.account = doc.get_stock_account()
		doc.save()

	def test_account_validation(self):
		warehouse = frappe.get_doc({
			"doctype": "Warehouse",
			"warehouse_name": "_Test Account Validation",
			"company": "_Test Company",
			"parent_warehouse": "_Test Warehouse Group - _TC",
			"account": get_warehouse_account("_Test Other Company Stock", "_Test Company 1"),
		})
		self.assertRaisesRegex(frappe.ValidationError, "^Account .* belongs to another company", warehouse.insert)

		warehouse.account = "_Test Account Cost for Goods Sold - _TC"
		self.assertRaisesRegex(frappe.ValidationError, "must be of type Stock", warehouse.insert)

		warehouse.account = get_group_stock_account("_Test Company")
		self.assertRaisesRegex(frappe.ValidationError, "is a group account", warehouse.insert)

		warehouse.account = get_warehouse_account("_Test Own Company Stock", "_Test Company")
		warehouse.insert()
		self.assertEqual(frappe.db.get_value("Account", warehouse.account, "company"), "_Test Company")

	def test_merging_across_stock_accounts(self):
		with_stock = create_warehouse("_Test Merge Across Accounts With Stock")
		without_stock = create_warehouse("_Test Merge Across Accounts Without Stock")
		target = create_warehouse("_Test Merge Across Accounts Target")
		make_stock_entry(item_code="_Test Item", target=with_stock, qty=1, basic_rate=100)

		self.assertRaisesRegex(frappe.ValidationError, "post to different stock accounts",
			rename_doc, "Warehouse", with_stock, target, merge=True)

		rename_doc("Warehouse", without_stock, target, merge=True)
		self.assertFalse(frappe.db.exists("Warehouse", without_stock))

	def test_move_changing_the_account(self):
		account = get_warehouse_account("_Test Move Stock", "_Test Company")
		other_account = get_warehouse_account("_Test Move Other Stock", "_Test Company")

		def make_group(warehouse_name, account):
			group = make_branch_warehouse(warehouse_name, is_group=1)
			frappe.db.set_value("Warehouse", group, "account", account)
			return group

		group = make_group("_Test Move Group", account)
		same_account_group = make_group("_Test Move Same Account Group", account)
		other_account_group = make_group("_Test Move Other Account Group", other_account)

		def move(warehouse, parent):
			doc = frappe.get_doc("Warehouse", warehouse)
			doc.parent_warehouse = parent
			doc.save()

		with_stock = make_branch_warehouse("_Test Move With Stock", parent=group)
		make_stock_entry(item_code="_Test Item", target=with_stock, qty=1, basic_rate=100)
		self.assertRaisesRegex(frappe.ValidationError, "stock ledger entries exist", move, with_stock, other_account_group)

		move(with_stock, same_account_group)
		self.assertEqual(frappe.db.get_value("Warehouse", with_stock, "parent_warehouse"), same_account_group)

		without_stock = make_branch_warehouse("_Test Move Without Stock", parent=group)
		move(without_stock, other_account_group)
		self.assertEqual(frappe.db.get_value("Warehouse", without_stock, "parent_warehouse"), other_account_group)

		# a group set to the company default and a group without an account give the same account
		default_account_group = make_group("_Test Move Default Account Group", get_company_default_inventory_account("_Test Company"))
		no_account_group = make_branch_warehouse("_Test Move No Account Group", is_group=1)
		with_default_stock = make_branch_warehouse("_Test Move With Default Stock", parent=default_account_group)
		make_stock_entry(item_code="_Test Item", target=with_default_stock, qty=1, basic_rate=100)
		move(with_default_stock, no_account_group)
		self.assertEqual(frappe.db.get_value("Warehouse", with_default_stock, "parent_warehouse"), no_account_group)


def make_branches():
	for branch in (BRANCH, OTHER_BRANCH):
		if not frappe.db.exists("Branch", branch):
			frappe.get_doc({"doctype": "Branch", "branch": branch}).insert()


def make_branch_warehouse(warehouse_name, parent="_Test Warehouse Group - _TC", is_group=0, branch=None):
	return frappe.get_doc({
		"doctype": "Warehouse",
		"warehouse_name": warehouse_name,
		"company": "_Test Company",
		"parent_warehouse": parent,
		"is_group": is_group,
		"branch": branch,
	}).insert().name


def create_warehouse(warehouse_name, properties=None, company=None):
	if not company:
		company = "_Test Company"

	warehouse_id = erpnext.encode_company_abbr(warehouse_name, company)
	if not frappe.db.exists("Warehouse", warehouse_id):
		w = frappe.new_doc("Warehouse")
		w.warehouse_name = warehouse_name
		w.parent_warehouse = "_Test Warehouse Group - _TC" if company == "_Test Company" else get_root_warehouse_group(company)
		w.company = company
		w.account = get_warehouse_account(warehouse_name, company)
		if properties:
			w.update(properties)
		w.save()
		return w.name
	else:
		return warehouse_id


def get_root_warehouse_group(company):
	return frappe.db.get_value("Warehouse", {"company": company, "is_group": 1, "parent_warehouse": ("is", "not set")})


def get_warehouse(**args):
	args = frappe._dict(args)
	if (frappe.db.exists("Warehouse", args.warehouse_name + " - " + args.abbr)):
		return frappe.get_doc("Warehouse", args.warehouse_name + " - " + args.abbr)
	else:
		w = frappe.get_doc({
		"company": args.company or "_Test Company",
		"doctype": "Warehouse",
		"warehouse_name": args.warehouse_name,
		"is_group": 0,
		"account": get_warehouse_account(args.warehouse_name, args.company, args.abbr),
		})
		w.insert()
		return w


def get_warehouse_account(warehouse_name, company, company_abbr=None):
	if not company_abbr:
		company_abbr = frappe.get_cached_value("Company", company, "abbr")

	if not frappe.db.exists("Account", warehouse_name + " - " + company_abbr):
		return create_account(
			account_name=warehouse_name,
			parent_account=get_group_stock_account(company, company_abbr),
			account_type="Stock",
			company=company)
	else:
		return warehouse_name + " - " + company_abbr


def get_group_stock_account(company, company_abbr=None):
	group_stock_account = frappe.db.get_value("Account",
		filters={"account_type": "Stock", "is_group": 1, "company": company}, fieldname="name")
	if not group_stock_account:
		if not company_abbr:
			company_abbr = frappe.get_cached_value("Company", company, "abbr")
		group_stock_account = "Current Assets - " + company_abbr
	return group_stock_account
