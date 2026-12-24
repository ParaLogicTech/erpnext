# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _, scrub
from frappe.utils import cstr, getdate, nowdate

from erpnext import get_default_currency
from erpnext.accounts.report.financial_statements import get_cost_centers_with_children
from erpnext.accounts.utils import get_account_currency
from erpnext.permissions import check_gl_report_permission, get_report_match_conditions


class PartyLedgerSummaryReport:
	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or {})
		self.filters.from_date = getdate(self.filters.from_date or nowdate())
		self.filters.to_date = getdate(self.filters.to_date or nowdate())
		self.adjustment_details = frappe._dict()

	def run(self, args):
		if self.filters.from_date > self.filters.to_date:
			frappe.throw(_("From Date must be before To Date"))

		self.filters.party_type = args.get("party_type")
		self.party_naming_by = frappe.db.get_single_value(args.get("naming_by")[0], args.get("naming_by")[1])

		self.set_account_currency()

		self.get_gl_entries()
		self.filter_gl_entries()
		self.get_return_invoices()
		self.get_party_adjustment_amounts()

		data = self.get_data()
		columns = self.get_columns()
		return columns, data

	def get_columns(self):
		columns = [{
			"label": _(self.filters.party_type),
			"fieldtype": "Link",
			"fieldname": "party",
			"options": self.filters.party_type,
			"width": 80 if self.party_naming_by == "Naming Series" else 200,
		}]

		if self.party_naming_by == "Naming Series":
			columns.append({
				"label": _(self.filters.party_type + " Name"),
				"fieldtype": "Data",
				"fieldname": "party_name",
				"width": 200,
			})

		if self.filters.party_type == "Customer" and self.filters.has_account_manager:
			columns.append({
				"label": _("Account Manager"),
				"fieldtype": "Link",
				"options": "Sales Person",
				"fieldname": "account_manager",
				"width": 150,
			})

		invoiced_label = "Paid Amount" if self.filters.party_type == "Employee" else "Invoiced Amount"
		paid_label = "Returned Amount" if self.filters.party_type == "Employee" else "Paid Amount"
		if self.filters.party_type in ["Customer", "Supplier"]:
			return_label = "Credit Note" if self.filters.party_type == "Customer" else "Debit Note"
		else:
			return_label = None

		columns += [
			{
				"label": _("Opening Balance"),
				"fieldname": "opening_balance",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			},
			{
				"label": _(invoiced_label),
				"fieldname": "invoiced_amount",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			},
			{
				"label": _(paid_label),
				"fieldname": "paid_amount",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			},
		]

		if return_label:
			columns.append({
				"label": _(return_label),
				"fieldname": "return_amount",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			})

		columns += [
			{
				"label": _("Total Deductions"),
				"fieldname": "total_deductions",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			},
			{
				"label": _("Closing Balance"),
				"fieldname": "closing_balance",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			},
		]

		if self.adjustment_details and self.filters.show_deduction_details:
			for account in self.adjustment_details.accounts:
				columns.append({
					"label": account,
					"fieldname": "adj_" + scrub(account),
					"fieldtype": "Currency",
					"options": "currency",
					"width": 120,
					"is_adjustment": 1,
				})

		columns.append({
			"label": _("Currency"),
			"fieldname": "currency",
			"fieldtype": "Link",
			"options": "Currency",
			"width": 70,
		})

		return columns

	def set_account_currency(self):
		self.filters["company_currency"] = frappe.get_cached_value("Company", self.filters.company, "default_currency")\
			if self.filters.company else get_default_currency()
		self.filters["account_currency"] = self.filters["company_currency"]

		if self.filters.get("account") or self.filters.get("party"):
			account_currency = None

			if self.filters.get("account"):
				account_currency = get_account_currency(self.filters.account)
			elif self.filters.get("party"):
				gle_currency = frappe.db.get_value("GL Entry", {
					"party_type": self.filters.party_type, "party": self.filters.party, "company": self.filters.company,
				}, "account_currency", order_by=None)

				if gle_currency:
					account_currency = gle_currency
				elif frappe.get_meta(self.filters.party_type).has_field("default_currency"):
					account_currency = frappe.db.get_value(self.filters.party_type, self.filters.party, "default_currency")

			self.filters["account_currency"] = account_currency or self.filters.company_currency

		self.base_invoice_dr_or_cr = "debit" if self.filters.party_type in ["Customer", "Employee"] else "credit"
		self.base_payment_dr_or_cr = "credit" if self.filters.party_type in ["Customer", "Employee"] else "debit"

		if self.filters["account_currency"] == self.filters["company_currency"]:
			self.invoice_dr_or_cr = "debit" if self.filters.party_type in ["Customer", "Employee"] else "credit"
			self.payment_dr_or_cr = "credit" if self.filters.party_type in ["Customer", "Employee"] else "debit"
		else:
			self.invoice_dr_or_cr = "debit_in_account_currency" if self.filters.party_type in ["Customer", "Employee"] else "credit_in_account_currency"
			self.payment_dr_or_cr = "credit_in_account_currency" if self.filters.party_type in ["Customer", "Employee"] else "debit_in_account_currency"

	def get_data(self):
		self.party_data = frappe._dict({})
		for gle in self.gl_entries:
			self.party_data.setdefault(gle.party, frappe._dict({
				"party": gle.party,
				"party_name": gle.party_name,
				"opening_balance": 0,
				"invoiced_amount": 0,
				"paid_amount": 0,
				"return_amount": 0,
				"closing_balance": 0,
				"currency": self.filters.account_currency,
				"account_manager": gle.account_manager,
			}))

			amount = gle.get(self.invoice_dr_or_cr) - gle.get(self.payment_dr_or_cr)
			self.party_data[gle.party].closing_balance += amount

			if gle.posting_date < self.filters.from_date or gle.is_opening == "Yes":
				self.party_data[gle.party].opening_balance += amount
			else:
				if amount > 0:
					self.party_data[gle.party].invoiced_amount += amount
				elif gle.voucher_no in self.return_invoices:
					self.party_data[gle.party].return_amount -= amount
				else:
					self.party_data[gle.party].paid_amount -= amount

			if gle.account_manager:
				self.filters.has_account_manager = True

		out = []
		for party, row in self.party_data.items():
			if row.opening_balance or row.invoiced_amount or row.paid_amount or row.return_amount or row.closing_amount:
				if self.adjustment_details:
					total_party_adjustment = sum([amount for amount in self.adjustment_details.parties.get(party, {}).values()])
					row.paid_amount -= total_party_adjustment
					row.total_deductions = total_party_adjustment

					adjustments = self.adjustment_details.parties.get(party, {})
					for account in self.adjustment_details.accounts:
						row["adj_" + scrub(account)] = adjustments.get(account, 0)

				out.append(row)

		return out

	def get_gl_entries(self):
		conditions = self.prepare_conditions()
		join_table = ""
		join_fields = ""
		if self.filters.party_type == "Customer":
			join_fields = ", p.customer_name as party_name, p.account_manager"
			join_table = "left join `tabCustomer` p on gle.party = p.name"
		elif self.filters.party_type == "Supplier":
			join_fields = ", p.supplier_name as party_name"
			join_table = "left join `tabSupplier` p on gle.party = p.name"
		elif self.filters.party_type == "Employee":
			join_fields = ", p.employee_name as party_name"
			join_table = "left join `tabEmployee` p on gle.party = p.name"

		# Branch is on GL Entry when it's an accounting dimension
		if frappe.get_meta("GL Entry").has_field("branch"):
			join_fields += ", gle.branch"

		# Filtered in filter_gl_entries, so that payments against a permitted invoice still count
		self.match_conditions = get_report_match_conditions("GL Entry", alias="gle")
		if self.match_conditions:
			join_fields += f", ({self.match_conditions}) as is_permitted"

		self.gl_entries = frappe.db.sql(f"""
			select
				gle.posting_date, gle.account, gle.party_type, gle.party, gle.cost_center,
				gle.voucher_type, gle.voucher_no, gle.against_voucher_type, gle.against_voucher,
				gle.debit, gle.credit, gle.debit_in_account_currency, gle.credit_in_account_currency,
				gle.is_opening {join_fields}
			from `tabGL Entry` gle
			{join_table}
			where gle.docstatus < 2
				and gle.party_type = %(party_type)s
				and (gle.party != '' and gle.party is not null)
				and gle.posting_date <= %(to_date)s {conditions}
			order by gle.posting_date
		""", self.filters, as_dict=True)

	def filter_gl_entries(self):
		# The Cost Center and Branch filters and User Permissions follow the invoice, as in Accounts Receivable: an
		# entry against another voucher (e.g. a payment against an invoice) counts where that voucher counts, whatever
		# its own cost center or branch. Other entries, and entries against vouchers without entries of their own
		# (e.g. orders), go by their own.
		# Employees are filtered by the Employee's branch instead, in prepare_conditions
		filter_by_branch = self.filters.branch and self.filters.party_type != "Employee"
		if not self.filters.cost_center and not filter_by_branch and not self.match_conditions:
			return

		if self.filters.cost_center and not self.filters.cost_centers:
			self.filters.cost_centers = get_cost_centers_with_children(self.filters.get("cost_center"))

		def get_voucher_key(d):
			return (d.voucher_type, d.voucher_no, d.account, d.party_type, d.party)

		def get_against_voucher_key(d):
			if d.against_voucher and d.against_voucher_type:
				return (d.against_voucher_type, d.against_voucher, d.account, d.party_type, d.party)

		def is_against_other_voucher(d):
			against_voucher_key = get_against_voucher_key(d)
			return against_voucher_key and against_voucher_key != get_voucher_key(d)

		def is_in_scope(gle):
			if self.filters.cost_center and not (gle.cost_center and gle.cost_center in self.filters.cost_centers):
				return False
			if filter_by_branch and gle.get("branch") != self.filters.branch:
				return False
			return gle.get("is_permitted", 1)

		own_entries = [gle for gle in self.gl_entries if not is_against_other_voucher(gle)]
		vouchers_with_entries = {get_voucher_key(gle) for gle in own_entries}
		vouchers_in_scope = {get_voucher_key(gle) for gle in own_entries if is_in_scope(gle)}

		def is_included(gle):
			against_voucher_key = get_against_voucher_key(gle)
			if is_against_other_voucher(gle) and against_voucher_key in vouchers_with_entries:
				return against_voucher_key in vouchers_in_scope
			return is_in_scope(gle)

		self.gl_entries = [gle for gle in self.gl_entries if is_included(gle)]

	def prepare_conditions(self):
		conditions = [""]

		if self.filters.company:
			conditions.append("gle.company=%(company)s")

		if self.filters.finance_book:
			conditions.append("ifnull(gle.finance_book,'') in (%(finance_book)s, '')")

		if self.filters.get("party"):
			conditions.append("gle.party=%(party)s")

		if self.filters.get("account"):
			conditions.append("gle.account=%(account)s")
		else:
			account_filters = {
				"account_type": ("in", ["Receivable", "Payable"]),
			}
			if self.filters.get("company"):
				account_filters["company"] = self.filters.company

			accounts = [d.name for d in frappe.get_all("Account", filters=account_filters)]
			conditions.append("gle.account in ({0})".format(", ".join([frappe.db.escape(d) for d in accounts])))

		if self.filters.party_type == "Customer":
			if self.filters.get("customer_group"):
				lft, rgt = frappe.db.get_value("Customer Group",
					self.filters.get("customer_group"), ["lft", "rgt"])

				conditions.append("""gle.party in (select name from tabCustomer
					where exists(select name from `tabCustomer Group` where lft >= {0} and rgt <= {1}
						and name=tabCustomer.customer_group))""".format(lft, rgt))

			if self.filters.get("territory"):
				lft, rgt = frappe.db.get_value("Territory",
					self.filters.get("territory"), ["lft", "rgt"])

				conditions.append("""gle.party in (select name from tabCustomer
					where exists(select name from `tabTerritory` where lft >= {0} and rgt <= {1}
						and name=tabCustomer.territory))""".format(lft, rgt))

			if self.filters.get("payment_terms_template"):
				conditions.append("gle.party in (select name from tabCustomer where payment_terms=%(payment_terms_template)s)")

			if self.filters.get("sales_partner"):
				conditions.append("gle.party in (select name from tabCustomer where default_sales_partner=%(sales_partner)s)")

			if self.filters.get("account_manager"):
				lft, rgt = frappe.db.get_value("Sales Person", self.filters.get("account_manager"), ["lft", "rgt"])
				conditions.append("""p.account_manager in (
					select name from `tabSales Person` where lft >= {0} and rgt <= {1})
				""".format(lft, rgt))

		if self.filters.party_type == "Supplier":
			if self.filters.get("supplier_group"):
				conditions.append("""gle.party in (select name from tabSupplier
					where supplier_group=%(supplier_group)s)""")

		if self.filters.party_type == "Employee":
			if self.filters.get("department"):
				lft, rgt = frappe.db.get_value("Department",
					self.filters.get("department"), ["lft", "rgt"])

				conditions.append("""gle.party in (select name from tabEmployee
					where exists(select name from `tabDepartment` where lft >= {0} and rgt <= {1}
						and name=tabEmployee.department))""".format(lft, rgt))

			if self.filters.get("designation"):
				conditions.append("gle.party in (select name from tabEmployee where designation=%(designation)s)")

			if self.filters.get("branch"):
				conditions.append("gle.party in (select name from tabEmployee where branch=%(branch)s)")

		hooks = frappe.get_hooks("set_gl_conditions")
		for method in hooks:
			frappe.get_attr(method)(self.filters, conditions, alias="gle")

		return " and ".join(conditions)

	def get_return_invoices(self):
		if self.filters.party_type in ["Customer", "Supplier"]:
			doctype = "Sales Invoice" if self.filters.party_type == "Customer" else "Purchase Invoice"
			self.return_invoices = [d.name for d in frappe.get_all(doctype, filters={"is_return": 1, "docstatus": 1,
				"posting_date": ["between", [self.filters.from_date, self.filters.to_date]]})]
		else:
			self.return_invoices = []

	def get_party_adjustment_amounts(self):
		# The vouchers of the party GL Entries in the period, after the cost center filter
		vouchers = {(gle.voucher_type, gle.voucher_no) for gle in self.gl_entries if gle.posting_date >= self.filters.from_date}

		self.adjustment_details = get_adjustment_details(
			get_adjustment_voucher_entries(vouchers, with_against_voucher=False),
			self.base_payment_dr_or_cr,
			self.filters.party_type,
			in_account_currency=self.filters.account_currency != self.filters.company_currency,
		)


def get_adjustment_voucher_entries(vouchers, with_against_voucher=True):
	"""All GL Entries of the vouchers with an income, expense or tax entry, invoices excepted, by voucher.
	Without the against voucher, a voucher's adjustments are split by party only."""
	voucher_nos_by_type = {}
	for voucher_type, voucher_no in vouchers:
		if voucher_type not in ("Sales Invoice", "Purchase Invoice"):
			voucher_nos_by_type.setdefault(voucher_type, set()).add(voucher_no)

	against_voucher_fields = "against_voucher_type, against_voucher," if with_against_voucher else ""

	# Two queries by voucher type and number, which use the voucher index. Filtering by a subquery over all GL Entries
	# instead (with `in` or `exists`) takes minutes on large sites.
	gl_entries = []
	for voucher_type, voucher_nos in voucher_nos_by_type.items():
		adjustment_voucher_nos = frappe.db.sql_list("""
			select distinct gle.voucher_no
			from `tabGL Entry` gle
			inner join `tabAccount` acc on acc.name = gle.account
			where gle.voucher_type = %(voucher_type)s and gle.voucher_no in %(voucher_nos)s
				and (acc.root_type in ('Income', 'Expense') or acc.account_type = 'Tax')
		""", {"voucher_type": voucher_type, "voucher_nos": list(voucher_nos)})

		if adjustment_voucher_nos:
			gl_entries += frappe.db.sql(f"""
				select
					posting_date, account, party_type, party, voucher_type, voucher_no, {against_voucher_fields}
					debit, credit, debit_in_account_currency, credit_in_account_currency,
					company, account_currency
				from `tabGL Entry`
				where voucher_type = %(voucher_type)s and voucher_no in %(voucher_nos)s
			""", {"voucher_type": voucher_type, "voucher_nos": adjustment_voucher_nos}, as_dict=True)

	adjustment_voucher_entries = {}
	for gle in gl_entries:
		adjustment_voucher_entries.setdefault((gle.voucher_type, gle.voucher_no), []).append(gle)

	return adjustment_voucher_entries


def get_adjustment_details(adjustment_voucher_entries, base_payment_dr_or_cr, party_type, in_account_currency=False):
	"""Splits the income, expense and tax lines of payment vouchers as deductions of their party lines,
	by party and against voucher. `party_type` is the report's."""
	base_invoice_dr_or_cr = "debit" if base_payment_dr_or_cr == "credit" else "credit"
	payment_dr_or_cr = base_payment_dr_or_cr + "_in_account_currency"
	invoice_dr_or_cr = base_invoice_dr_or_cr + "_in_account_currency"

	adjustment_details = frappe._dict({
		"accounts": set(),
		"parties": {},
		"against_vouchers": {},
		"detailed": {},
	})

	for voucher_tuple, voucher_gl_entries in adjustment_voucher_entries.items():
		parties = set()
		party_against_vouchers = {}
		adj_accounts = {}
		deduction_accounts = {}

		total_base_party_amount = 0
		has_irrelevant_entry = False
		has_other_party_types = False

		# build voucher's party, against voucher and adjustment accounts map
		for gle in voucher_gl_entries:
			account_root_type, account_type = frappe.get_cached_value("Account", gle.account, ["root_type", "account_type"])
			if gle.party:
				parties.add(gle.party)
				if gle.party_type != party_type:
					has_other_party_types = True

				base_party_amount = gle.get(base_payment_dr_or_cr) - gle.get(base_invoice_dr_or_cr)
				party_amount = gle.get(payment_dr_or_cr) - gle.get(invoice_dr_or_cr)

				total_base_party_amount += base_party_amount

				# By party type too: a customer and a supplier can have the same name
				party_against_voucher_tuple = (gle.party_type, gle.party, cstr(gle.against_voucher_type), cstr(gle.against_voucher))
				obj = party_against_vouchers.setdefault(party_against_voucher_tuple, frappe._dict({
					"base_amount": 0, "amount": 0,
				}))
				obj.base_amount += base_party_amount
				obj.amount += party_amount

			elif account_root_type in ("Income", "Expense") or account_type == "Tax":
				adj_amount = gle.get(base_invoice_dr_or_cr) - gle.get(base_payment_dr_or_cr)

				adj_accounts.setdefault(gle.account, 0)
				adj_accounts[gle.account] += adj_amount

				# Lines on the deduction side, each on its own: an account can be on both sides in one voucher
				if adj_amount > 0:
					deduction_accounts.setdefault(gle.account, 0)
					deduction_accounts[gle.account] += adj_amount

			elif account_type not in ("Bank", "Cash", "Equity"):
				has_irrelevant_entry = True

		# skip if voucher has too many different variables for ex: payroll accrual entry
		if len(parties) > 1 and len(adj_accounts) > 1 and has_irrelevant_entry:
			continue

		if not party_against_vouchers or not adj_accounts or not total_base_party_amount:
			continue

		if deduction_accounts or has_other_party_types:
			# Deductions go to the amounts paid, in proportion. Party lines the other way (e.g. a sale or purchase, or a
			# balance moved onto the invoice paid) take none.
			share_by = {key: d for key, d in party_against_vouchers.items() if d.base_amount > 0}
			share_total = sum(d.base_amount for d in share_by.values())
			share_accounts = deduction_accounts
		else:
			# Only the report's parties and only lines the other way, e.g. balances of both signs written off in one net
			# line: split by the net amount
			share_by = party_against_vouchers
			share_total = total_base_party_amount
			share_accounts = adj_accounts

		if not share_total:
			continue

		voucher_adjustments = {}
		for party_against_voucher_tuple, party_amounts in share_by.items():
			for adj_account, adj_amount in share_accounts.items():
				adj_distributed_amount = adj_amount * party_amounts.base_amount / share_total
				if adj_distributed_amount > 0:
					voucher_adjustments.setdefault(party_against_voucher_tuple, {})[adj_account] = adj_distributed_amount

		for party_against_voucher_tuple, account_amounts in voucher_adjustments.items():
			voucher_party_type, party, against_voucher_type, against_voucher = party_against_voucher_tuple
			# Other parties take their share, but the report shows the deductions of its own party type only
			if voucher_party_type != party_type:
				continue

			party_amounts = party_against_vouchers[party_against_voucher_tuple]
			against_voucher_tuple = (against_voucher_type, against_voucher)

			# A party line's deductions are at most its own amount, e.g. for a payroll entry with one employee line
			total_distributed_amount = sum(account_amounts.values())
			max_amount = max(party_amounts.base_amount, 0)
			if total_distributed_amount > max_amount:
				account_amounts = {
					adj_account: amount * max_amount / total_distributed_amount
					for adj_account, amount in account_amounts.items()
				}

			for adj_account, adj_distributed_amount in account_amounts.items():
				if adj_distributed_amount <= 0:
					continue

				if in_account_currency:
					exchange_rate = party_amounts.base_amount / party_amounts.amount if party_amounts.amount else 1
					adj_distributed_amount /= exchange_rate

				adjustment_details.accounts.add(adj_account)

				detail_obj = adjustment_details.detailed.setdefault(voucher_tuple, {}).setdefault(party, {}).setdefault(against_voucher_tuple, {})
				party_obj = adjustment_details.parties.setdefault(party, {})
				against_voucher_obj = adjustment_details.against_vouchers.setdefault(against_voucher_tuple, {})

				detail_obj.setdefault(adj_account, 0)
				detail_obj[adj_account] += adj_distributed_amount

				party_obj.setdefault(adj_account, 0)
				party_obj[adj_account] += adj_distributed_amount

				against_voucher_obj.setdefault(adj_account, 0)
				against_voucher_obj[adj_account] += adj_distributed_amount

	adjustment_details.accounts = sorted(adjustment_details.accounts)

	return adjustment_details


def execute(filters=None):
	check_gl_report_permission()

	args = {
		"party_type": "Customer",
		"naming_by": ["Selling Settings", "cust_master_name"],
	}
	return PartyLedgerSummaryReport(filters).run(args)
