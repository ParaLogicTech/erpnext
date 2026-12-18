# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.contacts.address_and_contact import load_address_and_contact
from frappe.utils import cint, cstr, flt
from frappe.utils.nestedset import NestedSet

import erpnext
from erpnext.permissions import has_valuation_read_permission
from erpnext.stock import get_company_default_inventory_account, get_warehouse_account


class Warehouse(NestedSet):
	nsm_parent_field = "parent_warehouse"

	def autoname(self):
		if self.company:
			suffix = " - " + frappe.get_cached_value("Company", self.company, "abbr")
			if not self.warehouse_name.endswith(suffix):
				self.name = self.warehouse_name + suffix
		else:
			self.name = self.warehouse_name

	def onload(self):
		"""load account name for General Ledger Report"""
		if self.company and cint(frappe.db.get_value("Company", self.company, "enable_perpetual_inventory")):
			account = self.account or get_warehouse_account(self)

			if account:
				self.set_onload("account", account)
		load_address_and_contact(self)
		self.set_onload("parent_branch", self.get_parent_branch())

	def validate(self):
		self.flags.previous_branch = self.db_get("branch")
		self.validate_company_change()
		self.validate_account_change()
		self.validate_parent_change()
		self.validate_parent_company()
		self.validate_account()
		self.set_branch_from_parent()

	def on_update(self):
		self.update_nsm_model()
		self.update_child_branches()

	def validate_company_change(self):
		if self.is_new() or not self.has_value_changed("company"):
			return

		if self.check_if_sle_exists():
			frappe.throw(_("Company of Warehouse {0} cannot be changed as stock ledger entries exist for it").format(
				frappe.bold(self.name),
			))

		if frappe.db.exists("Warehouse", {"parent_warehouse": self.name, "company": ["!=", self.company]}):
			frappe.throw(_("Company of Warehouse {0} cannot be changed as it has child warehouses of another company").format(
				frappe.bold(self.name),
			))

	def validate_account_change(self):
		if self.is_new() or not self.has_value_changed("account"):
			return

		# child warehouses without an account of their own post to this one
		if self.check_if_sle_exists(include_child_warehouses=True):
			frappe.throw(_("Account of Warehouse {0} cannot be changed as stock ledger entries exist for it or its child warehouses").format(
				frappe.bold(self.name),
			))

	def validate_parent_change(self):
		if self.is_new() or self.account or not self.has_value_changed("parent_warehouse"):
			return

		old_parent = self.get_doc_before_save().parent_warehouse
		if self.get_account_from_parent(old_parent) == self.get_account_from_parent(self.parent_warehouse):
			return

		if self.check_if_sle_exists(include_child_warehouses=True):
			frappe.throw(_("Warehouse {0} cannot be moved under {1} as its stock account would change and stock ledger entries exist for it or its child warehouses").format(
				frappe.bold(self.name), frappe.bold(self.parent_warehouse),
			))

	def get_stock_account(self):
		return (
			self.account
			or self.get_account_from_parent(self.parent_warehouse)
			or get_company_default_inventory_account(self.company)
		)

	def get_account_from_parent(self, parent_warehouse):
		if not parent_warehouse:
			return None

		lft, rgt = frappe.db.get_value("Warehouse", parent_warehouse, ["lft", "rgt"])
		return frappe.db.get_value("Warehouse", {
			"lft": ["<=", lft], "rgt": [">=", rgt], "company": self.company, "account": ["is", "set"],
		}, "account", order_by="lft desc")

	def validate_parent_company(self):
		if not self.parent_warehouse:
			return

		parent_company = frappe.db.get_value("Warehouse", self.parent_warehouse, "company")
		if parent_company and parent_company != self.company:
			frappe.throw(_("Parent Warehouse {0} belongs to another company, {1}").format(
				frappe.bold(self.parent_warehouse), frappe.bold(parent_company),
			))

	def validate_account(self):
		if not self.account:
			return

		account = frappe.db.get_value("Account", self.account, ["company", "account_type", "is_group"], as_dict=1)
		if account.company != self.company:
			frappe.throw(_("Account {0} belongs to another company, {1}").format(
				frappe.bold(self.account), frappe.bold(account.company),
			))
		if account.account_type != "Stock":
			frappe.throw(_("Account {0} must be of type Stock").format(frappe.bold(self.account)))
		if account.is_group:
			frappe.throw(_("Account {0} is a group account").format(frappe.bold(self.account)))

	def set_branch_from_parent(self):
		parent_branch = self.get_parent_branch()
		if parent_branch:
			self.branch = parent_branch

	def get_parent_branch(self):
		return self.parent_warehouse and frappe.db.get_value("Warehouse", self.parent_warehouse, "branch")

	def update_child_branches(self):
		if not self.is_group or cstr(self.branch) == cstr(self.flags.previous_branch):
			return

		lft, rgt = frappe.db.get_value("Warehouse", self.name, ["lft", "rgt"])
		filters = {"lft": [">", lft], "rgt": ["<", rgt]}
		if not self.branch:
			# a cleared branch is cleared only where it was inherited
			filters["branch"] = self.flags.previous_branch

		frappe.db.set_value("Warehouse", filters, "branch", self.branch)

	def update_nsm_model(self):
		frappe.utils.nestedset.update_nsm(self)

	def on_trash(self):
		# delete bin
		bins = frappe.db.sql("select * from `tabBin` where warehouse = %s",
			self.name, as_dict=1)
		for d in bins:
			if d["actual_qty"] or d["reserved_qty"] or d["ordered_qty"] or \
					d["indented_qty"] or d["projected_qty"] or d["planned_qty"] or d["in_transit_qty"]:
				frappe.throw(_("Warehouse {0} can not be deleted as quantity exists for Item {1}").format(self.name, d["item_code"]))
			else:
				frappe.db.sql("delete from `tabBin` where name = %s", d["name"])

		if self.check_if_sle_exists():
			frappe.throw(_("Warehouse can not be deleted as stock ledger entry exists for this warehouse."))

		if self.check_if_child_exists():
			frappe.throw(_("Child warehouse exists for this warehouse. You can not delete this warehouse."))

		self.update_nsm_model()

	def check_if_sle_exists(self, include_child_warehouses=False):
		warehouses = get_child_warehouses(self.name) if include_child_warehouses else [self.name]
		return frappe.db.exists("Stock Ledger Entry", {"warehouse": ["in", warehouses]})

	def check_if_child_exists(self):
		return frappe.db.sql("""select name from `tabWarehouse`
			where parent_warehouse = %s limit 1""", self.name)

	def before_rename(self, old_name, new_name, merge=False):
		super().before_rename(old_name, new_name, merge)

		# Add company abbr if not provided
		new_warehouse = erpnext.encode_company_abbr(new_name, self.company)

		if merge:
			if not frappe.db.exists("Warehouse", new_warehouse):
				frappe.throw(_("Warehouse {0} does not exist").format(new_warehouse))

			if self.company != frappe.db.get_value("Warehouse", new_warehouse, "company"):
				frappe.throw(_("Both Warehouse must belong to same Company"))

			self.validate_merge_stock_account(new_warehouse)
			self.delete_bins_merged_into(new_warehouse)

		return new_warehouse

	def after_rename(self, old_name, new_name, merge=False):
		super().after_rename(old_name, new_name, merge)

		new_warehouse_name = self.get_new_warehouse_name_without_abbr(new_name)
		self.db_set("warehouse_name", new_warehouse_name)

		if merge:
			self.recalculate_bin_qty(new_name)

	def get_new_warehouse_name_without_abbr(self, name):
		company_abbr = frappe.get_cached_value("Company", self.company, "abbr")
		parts = name.rsplit(" - ", 1)

		if parts[-1].lower() == company_abbr.lower():
			name = parts[0]

		return name

	def recalculate_bin_qty(self, new_name):
		from erpnext.stock.stock_balance import repost_stock
		# frappe.db.auto_commit_on_many_writes = 1
		# existing_allow_negative_stock = frappe.db.get_value("Stock Settings", None, "allow_negative_stock")
		# frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)

		repost_stock_for_items = frappe.db.sql_list("""
			select distinct item_code
			from tabBin
			where warehouse=%s
		""", new_name)

		# Delete all existing bins to avoid duplicate bins for the same item and warehouse
		frappe.db.sql("delete from `tabBin` where warehouse=%s", new_name)

		for item_code in repost_stock_for_items:
			repost_stock(item_code, new_name)

		# frappe.db.set_single_value("Stock Settings", "allow_negative_stock", existing_allow_negative_stock)
		# frappe.db.auto_commit_on_many_writes = 0

	def validate_merge_stock_account(self, new_warehouse):
		if self.get_stock_account() == frappe.get_doc("Warehouse", new_warehouse).get_stock_account():
			return

		if self.check_if_sle_exists(include_child_warehouses=True):
			frappe.throw(_("Warehouse {0} cannot be merged into {1} as they post to different stock accounts and stock ledger entries exist for it").format(
				frappe.bold(self.name), frappe.bold(new_warehouse),
			))

	def delete_bins_merged_into(self, new_name):
		# Bins are unique per item and warehouse: keep the new warehouse's, recalculated after the merge
		frappe.db.sql("""
			delete old_bin
			from `tabBin` old_bin
			inner join `tabBin` new_bin on new_bin.item_code = old_bin.item_code
			where old_bin.warehouse = %s and new_bin.warehouse = %s
		""", (self.name, new_name))

	def convert_to_group_or_ledger(self):
		if self.is_group:
			self.convert_to_ledger()
		else:
			self.convert_to_group()

	def convert_to_ledger(self):
		if self.check_if_child_exists():
			frappe.throw(_("Warehouses with child nodes cannot be converted to ledger"))
		elif self.check_if_sle_exists():
			frappe.throw(_("Warehouses with existing transaction can not be converted to ledger."))
		else:
			self.is_group = 0
			self.save()
			return 1

	def convert_to_group(self):
		if self.check_if_sle_exists():
			frappe.throw(_("Warehouses with existing transaction can not be converted to group."))
		else:
			self.is_group = 1
			self.save()
			return 1


@frappe.whitelist()
def get_children(doctype: str, parent: str | None = None, company: str | None = None, is_root: bool | None = False):
	if is_root:
		parent = ""

	fields = ["name as value", "is_group as expandable", "branch"]
	filters = [
		["docstatus", "<", "2"],
		['ifnull(`parent_warehouse`, "")', "=", parent],
		["company", "=", company],
	]

	warehouses = frappe.get_list(doctype, fields=fields, filters=filters, order_by="name")

	show_balance = has_valuation_read_permission()
	company_currency = erpnext.get_company_currency(company)
	for wh in warehouses:
		if show_balance:
			wh["balance"] = get_stock_value_from_bin(warehouse=wh.value)
		if company_currency:
			wh["company_currency"] = company_currency
	return warehouses


def get_stock_value_from_bin(warehouse):
	lft, rgt = frappe.db.get_value("Warehouse", warehouse, ["lft", "rgt"])

	stock_value = frappe.db.sql("""
		select sum(bin.stock_value)
		from `tabBin` bin
		inner join `tabWarehouse` wh on wh.name = bin.warehouse
		inner join `tabItem` item on item.name = bin.item_code
		where wh.lft >= %s and wh.rgt <= %s and item.disabled = 0
	""", (lft, rgt))

	return flt(stock_value[0][0])


@frappe.whitelist()
def add_node():
	from frappe.desk.treeview import make_tree_args
	args = make_tree_args(**frappe.form_dict)

	if cint(args.is_root):
		args.parent_warehouse = None

	frappe.get_doc(args).insert()


@frappe.whitelist()
def convert_to_group_or_ledger():
	args = frappe.form_dict
	return frappe.get_doc("Warehouse", args.docname).convert_to_group_or_ledger()


def get_child_warehouses(warehouse):
	lft, rgt = frappe.get_cached_value("Warehouse", warehouse, ["lft", "rgt"])

	return frappe.db.sql_list("""
		select name
		from `tabWarehouse`
		where lft >= %s and rgt <= %s
	""", (lft, rgt))


def get_warehouses_based_on_account(account, company=None):
	warehouses = []
	for d in frappe.get_all("Warehouse", fields=["name", "is_group"], filters={"account": account}):
		if d.is_group:
			warehouses.extend(get_child_warehouses(d.name))
		else:
			warehouses.append(d.name)

	if not company:
		company = frappe.db.get_value("Account", account, "company")

	if (
		not warehouses
		and company
		and frappe.get_cached_value("Company", company, "default_inventory_account") == account
	):
		warehouses = [d.name for d in frappe.get_all("Warehouse", filters={"is_group": 0})]

	if not warehouses:
		frappe.throw(_("Warehouse not found against the account {0}").format(account))

	return warehouses


def check_warehouse_transaction_permission(warehouse, user=None):
	if not user:
		user = frappe.session.user

	if user == "Administrator":
		return

	current_warehouse = warehouse
	restricted_to_users = None
	restricted_to_roles = None

	while current_warehouse and not restricted_to_users and not restricted_to_roles:
		doc = frappe.get_cached_doc("Warehouse", current_warehouse)
		restricted_to_users = doc.restrict_to_users
		restricted_to_roles = doc.restrict_to_roles
		current_warehouse = doc.parent_warehouse

	if not restricted_to_users and not restricted_to_roles:
		return

	allowed_users = [d.user for d in restricted_to_users]
	if user in allowed_users:
		return

	allowed_roles = {d.role for d in restricted_to_roles}
	user_roles = set(frappe.get_roles(user))

	if user_roles.intersection(allowed_roles):
		return

	frappe.throw(_("User {0} is not allowed to transact with Warehouse {1}").format(
		frappe.bold(user), frappe.bold(warehouse),
	))
