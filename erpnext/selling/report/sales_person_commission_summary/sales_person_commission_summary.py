# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _, scrub, unscrub
from frappe.desk.query_report import group_report_data
from frappe.utils import cint, cstr, date_diff, flt, getdate, nowdate

from erpnext.accounts.report.customer_ledger_summary.customer_ledger_summary import get_adjustment_details
from erpnext.accounts.report.financial_statements import get_cost_centers_with_children


class SalesPersonCommissionSummary:
	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or {})
		self.filters.from_date = getdate(self.filters.from_date or nowdate())
		self.filters.to_date = getdate(self.filters.to_date or nowdate())

	def run(self):
		self.get_invoice_data()
		self.preprocess_invoice_data()
		self.get_payment_data()
		self.get_adjustment_data()
		self.process_data()

		data = self.get_grouped_data()
		columns = self.get_columns()

		return columns, data

	def get_invoice_data(self):
		conditions, having = self.get_conditions()

		sales_team_joins = ["sp.parent = inv.name"]
		if self.filters.date_type != "Clearing Date":
			# A credit note also lowers the commission of the invoice's sales persons it doesn't have, in its own range
			sales_team_joins.append("""sp.parent = inv.return_against and inv.is_return = 1
				and not exists(select cn_sp.name from `tabSales Team` cn_sp
					where cn_sp.parenttype = 'Sales Invoice' and cn_sp.parent = inv.name and cn_sp.sales_person = sp.sales_person)""")

		self.invoice_data = []
		for sales_team_join in sales_team_joins:
			self.invoice_data += frappe.db.sql("""
				select inv.name, inv.posting_date,
					inv.bill_to as customer, inv.bill_to_name as customer_name, inv.territory, sp.sales_person,
					inv.is_return, inv.return_against,
					i.sales_commission_category as item_commission_category,
					sp.sales_commission_category as sales_person_commission_category,
					i.commission_rate as item_commission_rate, sp.commission_rate as sales_person_commission_rate,
					inv.base_grand_total, inv.base_net_total,
					({outstanding}) as outstanding_amount, ({payment_amount}) as payment_amount,
					i.base_net_amount as base_net_amount,
					sp.allocated_percentage
				from `tabSales Invoice` inv
				inner join `tabSales Invoice Item` i on i.parent = inv.name
				inner join `tabSales Team` sp on sp.parenttype = 'Sales Invoice' and {sales_team_join}
				where inv.docstatus = 1 {conditions}
				{having}
			""".format(
				outstanding=self.get_outstanding_amount_query(), payment_amount=self.get_payment_amount_query(),
				sales_team_join=sales_team_join,
				conditions=conditions, having=having,
			), self.filters, as_dict=1)

		self.set_clearing_dates(self.invoice_data)
		if self.filters.date_type == "Clearing Date":
			self.invoice_data = [d for d in self.invoice_data
				if d.clearing_date and self.filters.from_date <= d.clearing_date <= self.filters.to_date]

		return self.invoice_data

	def set_clearing_dates(self, invoices):
		# The date an invoice's balance last came down to 0, if it's still 0 on the range's end
		invoice_names = list({d.name for d in invoices})
		if not invoice_names:
			return

		gl_entries = " union all ".join("""
			select inv.name, gl.posting_date, gl.debit_in_account_currency - gl.credit_in_account_currency as amount
			from `tabSales Invoice` inv
			inner join `tabGL Entry` gl on {0}
			where inv.name in %(invoice_names)s and gl.posting_date <= %(to_date)s
		""".format(condition) for condition in self.get_invoice_gl_entry_conditions())

		balance_by_date = frappe.db.sql("""
			select name, posting_date, sum(amount) as amount
			from ({0}) gl
			group by name, posting_date
			order by name, posting_date
		""".format(gl_entries), {"invoice_names": invoice_names, "to_date": self.filters.to_date}, as_dict=1)

		balances = {}
		clearing_dates = {}
		for d in balance_by_date:
			balances[d.name] = balances.get(d.name, 0) + d.amount
			if balances[d.name] > 0:
				clearing_dates[d.name] = None
			elif not clearing_dates.get(d.name):
				clearing_dates[d.name] = d.posting_date

		# An advance allocated to the invoice can clear it before its date: it's cleared once it's made
		for d in invoices:
			d.clearing_date = clearing_dates.get(d.name)
			if d.clearing_date:
				d.clearing_date = max(d.clearing_date, d.posting_date)

	def get_outstanding_amount_query(self):
		# Outstanding on the range's end, so a past range always gives the same result
		return " + ".join("""(
			select ifnull(sum(gl.debit_in_account_currency - gl.credit_in_account_currency), 0)
			from `tabGL Entry` gl
			where {0} and gl.posting_date <= %(to_date)s
		)""".format(condition) for condition in self.get_invoice_gl_entry_conditions())

	def get_payment_amount_query(self):
		# Paid by payments on the range's end, without the credit notes against the invoice
		# (a POS invoice's payments and write off are the invoice's own entries)
		_own_entries, entries_against_invoice = self.get_invoice_gl_entry_conditions()
		return """
			select ifnull(sum(gl.credit_in_account_currency - gl.debit_in_account_currency), 0)
			from `tabGL Entry` gl
			where {0} and (gl.voucher_type != 'Sales Invoice' or gl.voucher_no = inv.name)
				and gl.posting_date <= %(to_date)s
		""".format(entries_against_invoice)

	def get_invoice_gl_entry_conditions(self):
		# GL Entries of the invoice's outstanding amount, as Sales Invoice set_outstanding_amount takes them:
		# its own and those against it, apart so that each uses its index
		party_condition = """gl.party_type = 'Customer' and gl.party = ifnull(nullif(inv.bill_to, ''), inv.customer)
			and gl.account = inv.debit_to"""

		return [
			"gl.voucher_type = 'Sales Invoice' and gl.voucher_no = inv.name and ifnull(gl.against_voucher, '') = '' and {0}"
				.format(party_condition),
			"gl.against_voucher_type = 'Sales Invoice' and gl.against_voucher = inv.name and {0}".format(party_condition),
		]

	def preprocess_invoice_data(self):
		# group invoice data
		self.data = {}
		self.invoice_names = []
		self.return_against_map = self.get_return_against_map()

		for d in self.invoice_data:
			# Determine commission category & rate
			if d.item_commission_category:
				d.sales_commission_category = cstr(d.item_commission_category)
				d.commission_rate = flt(d.item_commission_rate)
			else:
				d.sales_commission_category = cstr(d.sales_person_commission_category)
				d.commission_rate = flt(d.sales_person_commission_rate)

			# Set commission as 0 if outstanding
			commission_category_details = frappe.get_cached_doc("Sales Commission Category", d.sales_commission_category)\
				if d.sales_commission_category else frappe._dict()

			# A credit note follows its invoice: no commission to take back while the invoice is unpaid
			invoice = d
			if d.is_return and d.return_against in self.return_against_map:
				invoice = self.return_against_map[d.return_against]

			# An invoice is paid by payments: one cleared only by its credit notes was never paid
			is_unpaid = invoice.outstanding_amount > 0
			if not invoice.is_return and invoice.payment_amount <= 0:
				is_unpaid = True

			if commission_category_details.not_payable_if_outstanding and is_unpaid:
				d.commission_rate = 0

			# filter 0 commission
			if not self.filters.exclude_zero_commission or d.commission_rate:
				self.invoice_names.append(d.name)

				# Group Data
				key = (d.name, d.sales_person, d.sales_commission_category, d.commission_rate)
				if key not in self.data:
					new_row = d.copy()
					self.data[key] = new_row
				else:
					self.data[key].base_net_amount += d.base_net_amount

		# sort data
		self.data = list(self.data.values())
		self.data = sorted(self.data, key=lambda d: (d.posting_date, d.name, d.sales_commission_category))

	def get_return_against_map(self):
		invoices = list({d.return_against for d in self.invoice_data if d.is_return and d.return_against})
		if not invoices:
			return {}

		data = frappe.db.sql("""
			select inv.name, inv.posting_date, inv.is_return,
				({0}) as outstanding_amount, ({1}) as payment_amount
			from `tabSales Invoice` inv
			where inv.name in %(invoices)s
		""".format(self.get_outstanding_amount_query(), self.get_payment_amount_query()),
			{"invoices": invoices, "to_date": self.filters.to_date}, as_dict=1)

		self.set_clearing_dates(data)
		return {d.name: d for d in data}

	def process_data(self):
		for d in self.data:
			d.group = "'{0} | {1}'".format(d.sales_person, d.sales_commission_category or "No Category")

			d.invoice_portion = flt(d.base_net_amount) / flt(d.base_net_total) * 100 if d.base_net_total else 100
			d.contribution_amount = flt(d.base_net_amount) * flt(d.allocated_percentage) / 100

			# Payments and Allocations
			d.paid_amount = 0
			d.return_amount = 0
			return_deduction = 0

			payments = self.invoice_payment_map.get(d.name, [])
			for p in payments:
				if p.is_return:
					d.return_amount += p.credit - p.debit
					# By posting date every credit note has rows of its own instead, in its own range
					if self.filters.date_type == "Clearing Date":
						return_deduction += p.credit - p.debit
				else:
					d.paid_amount += p.credit - p.debit

			if d.clearing_date:
				d.age = date_diff(d.clearing_date, d.posting_date)

			# A credit note takes back commission with its invoice's late payment deduction
			if d.is_return and d.return_against in self.return_against_map:
				invoice = self.return_against_map[d.return_against]
				if invoice.clearing_date:
					d.age = date_diff(invoice.clearing_date, invoice.posting_date)

			# Payment Deductions
			voucher_tuple = ("Sales Invoice", d.name)
			adjustments_obj = self.adjustment_details.against_vouchers.get(voucher_tuple, {})

			total_adjustment = sum([amount for amount in adjustments_obj.values()])
			d.paid_amount -= total_adjustment
			d.total_deductions = total_adjustment

			for account in self.adjustment_details.accounts:
				d["adj_" + scrub(account)] = adjustments_obj.get(account, 0)

			# Commission Category Details
			commission_category_details = frappe.get_cached_doc("Sales Commission Category", d.sales_commission_category)\
				if d.sales_commission_category else frappe._dict()

			# Deduct returns, and payment deductions for categories that consider them
			d.deduction_on_contribution_amount = return_deduction
			if commission_category_details.consider_deductions:
				d.deduction_on_contribution_amount += d.total_deductions
			d.deduction_on_contribution_amount *= (d.invoice_portion / 100) * (d.allocated_percentage / 100)

			# Commission Calculation
			d.net_contribution_amount = d.contribution_amount - d.deduction_on_contribution_amount
			d.commission_amount = d.net_contribution_amount * flt(d.commission_rate) / 100

			# Late Payment Deduction
			d.late_payment_deduction_percent = get_late_payment_deduction_percent(commission_category_details, d.age)
			d.commission_amount = d.commission_amount * (100 - d.late_payment_deduction_percent) / 100

	def get_payment_data(self):
		self.invoice_payment_map = {}
		self.payment_data = []

		if not self.data:
			return

		self.payment_data = frappe.db.sql("""
			select gl.posting_date, gl.voucher_type, gl.voucher_no, gl.party_type, gl.party, gl.debit, gl.credit,
				gl.against_voucher, ifnull(inv.is_return, 0) as is_return
			from `tabGL Entry` gl
			left join `tabSales Invoice` inv on gl.voucher_type = 'Sales Invoice' and gl.voucher_no = inv.name
			where gl.against_voucher_type = 'Sales Invoice' and gl.against_voucher in %(invoice_names)s
				and gl.posting_date <= %(to_date)s
			order by gl.posting_date
		""", {"invoice_names": self.invoice_names, "to_date": self.filters.to_date}, as_dict=1)

		for d in self.payment_data:
			self.invoice_payment_map.setdefault(d.against_voucher, []).append(d)

	def get_adjustment_data(self):
		gl_entries = []
		if self.invoice_names:
			gl_entries = frappe.db.sql("""
				select
					posting_date, account, party, voucher_type, voucher_no, against_voucher_type, against_voucher,
					debit, credit, debit_in_account_currency, credit_in_account_currency,
					company, account_currency
				from
					`tabGL Entry`
				where
					voucher_type not in ('Sales Invoice', 'Purchase Invoice')
					and posting_date <= %(to_date)s
					and (voucher_type, voucher_no) in (
						select voucher_type, voucher_no from `tabGL Entry` gle
						where gle.party_type = 'Customer' and ifnull(party, '') != ''
							and gle.against_voucher_type = 'Sales Invoice' and gle.against_voucher in %(invoice_names)s
					) and (voucher_type, voucher_no) in (
						select voucher_type, voucher_no from `tabGL Entry` gle, `tabAccount` acc
						where acc.name = gle.account and (acc.root_type in ('Income', 'Expense') or acc.account_type = 'Tax')
					)
			""", {"invoice_names": self.invoice_names, "to_date": self.filters.to_date}, as_dict=True)

		adjustment_voucher_entries = {}
		for gle in gl_entries:
			adjustment_voucher_entries.setdefault((gle.voucher_type, gle.voucher_no), [])
			adjustment_voucher_entries[gle.voucher_type, gle.voucher_no].append(gle)

		self.adjustment_details = get_adjustment_details(adjustment_voucher_entries, "credit")

	def get_conditions(self):
		conditions = []
		having_condition = []

		if self.filters.date_type == "Clearing Date":
			# Paid on the range's end by an entry in the range: get_invoice_data keeps those cleared in the range
			having_condition.append("outstanding_amount <= 0")
			conditions.append("inv.posting_date <= %(to_date)s")
			conditions.append("({0})".format(" or ".join("""exists(select gl.name from `tabGL Entry` gl
				where {0} and gl.posting_date between %(from_date)s and %(to_date)s)""".format(condition)
				for condition in self.get_invoice_gl_entry_conditions())))
		else:
			conditions.append("inv.posting_date between %(from_date)s and %(to_date)s")

		if self.filters.get("company"):
			conditions.append("inv.company = %(company)s")

		if self.filters.get("customer"):
			conditions.append("inv.bill_to = %(customer)s")

		if self.filters.get("territory"):
			conditions.append("inv.territory = %(territory)s")

		if self.filters.get("sales_person"):
			lft, rgt = frappe.db.get_value("Sales Person", self.filters.sales_person, ["lft", "rgt"])
			conditions.append("""sp.sales_person in (select name from `tabSales Person`
					where lft>=%s and rgt<=%s and docstatus<2)""" % (lft, rgt))

		if self.filters.get("exclude_unpaid_invoices"):
			having_condition.append("outstanding_amount <= 0")

		if self.filters.get("name"):
			conditions.append("inv.name = %(name)s")

		if self.filters.get("transaction_type"):
			conditions.append("inv.transaction_type = %(transaction_type)s")

		if self.filters.get("sales_commission_category"):
			conditions.append("IF(i.sales_commission_category IS NULL or i.sales_commission_category = '', sp.sales_commission_category, i.sales_commission_category) = %(sales_commission_category)s")

		if self.filters.get("cost_center"):
			self.filters.cost_center = get_cost_centers_with_children(self.filters.get("cost_center"))

			if frappe.get_meta("Sales Invoice Item").has_field("cost_center") and frappe.get_meta("Sales Invoice").has_field("cost_center"):
				conditions.append("(i.cost_center in %(cost_center)s or ((i.cost_center IS NULL or i.cost_center = '') and inv.cost_center in %(cost_center)s))")
			elif frappe.get_meta("Sales Invoice Item").has_field("cost_center"):
				conditions.append("i.cost_center in %(cost_center)s")
			elif frappe.get_meta("Sales Invoice").has_field("cost_center"):
				conditions.append("inv.cost_center in %(cost_center)s")

		return "and " + " and ".join(conditions) if conditions else "",\
			"having " + " and ".join(having_condition) if having_condition else ""

	def get_grouped_data(self):
		data = self.data

		self.group_by = [None]
		for i in range(2):
			group_label = self.filters.get("group_by_" + str(i + 1), "").replace("Group by ", "")

			if not group_label:
				continue

			if group_label == "Invoice":
				group_field = "name"
			else:
				group_field = scrub(group_label)

			self.group_by.append(group_field)

		if len(self.group_by) <= 1:
			return data

		return group_report_data(data, self.group_by, calculate_totals=self.calculate_group_totals,
			totals_only=self.filters.totals_only)

	def calculate_group_totals(self, data, group_field, group_value, grouped_by):
		total_fields = [
			"contribution_amount", "deduction_on_contribution_amount", "net_contribution_amount", "commission_amount",
		]

		totals = frappe._dict()

		# Copy grouped by into total row
		for f, g in grouped_by.items():
			totals[f] = g

		# Set zeros
		for f in total_fields:
			totals[f] = 0

		# Add totals
		for d in data:
			for f in total_fields:
				totals[f] += flt(d[f])

		# Set group values
		if data:
			if "name" in grouped_by:
				totals["posting_date"] = data[0].get("posting_date")
				totals["customer"] = data[0].get("customer")
				totals["sales_person"] = data[0].get("sales_person")

			if group_field in ("name", "customer"):
				totals["customer_name"] = data[0].get("customer_name")

		# Set reference field
		group_reference_doctypes = {
			"customer": "Customer",
			"name": "Sales Invoice",
			"item_code": "Item",
		}

		reference_field = group_field[0] if isinstance(group_field, (list, tuple)) else group_field
		reference_dt = group_reference_doctypes.get(reference_field, unscrub(cstr(reference_field)))
		totals["doc_type"] = reference_dt
		totals["group"] = grouped_by.get(reference_field) if group_field else "'Total'"

		return totals

	def get_columns(self):
		columns = []

		if len(self.group_by) > 1:
			columns.append({
				"label": _("Group"),
				"fieldtype": "Dynamic Link",
				"fieldname": "group",
				"options": "doc_type",
				"width": 180,
			})

		columns += [
			{
				"label": _("Sales Person"),
				"fieldname": "sales_person",
				"fieldtype": "Link",
				"options": "Sales Person",
				"width": 140,
			},
			{
				"label": _("Territory"),
				"options": "Territory",
				"fieldname": "territory",
				"fieldtype": "Link",
				"width": 100,
			},
			{
				"label": _("Category"),
				"fieldname": "sales_commission_category",
				"fieldtype": "Link",
				"options": "Sales Commission Category",
				"width": 100,
			},
			{
				"label": _("Net Amount"),
				"fieldname": "base_net_amount",
				"fieldtype": "Currency",
				"width": 110,
			},
			{
				"label": _("% Contribution"),
				"fieldname": "allocated_percentage",
				"fieldtype": "Percent",
				"width": 90,
			},
			{
				"label": _("Contribution"),
				"fieldname": "contribution_amount",
				"fieldtype": "Currency",
				"width": 110,
			},
			{
				"label": _("Penalty"),
				"fieldname": "deduction_on_contribution_amount",
				"fieldtype": "Currency",
				"width": 110,
			},
			{
				"label": _("Net Contribution"),
				"fieldname": "net_contribution_amount",
				"fieldtype": "Currency",
				"width": 110,
			},
			{
				"label": _("% Commission"),
				"fieldname": "commission_rate",
				"fieldtype": "Percent",
				"width": 90,
			},
			{
				"label": _("% Late Payment Deduction"),
				"fieldname": "late_payment_deduction_percent",
				"fieldtype": "Percent",
				"width": 90,
			},
			{
				"label": _("Commission Amount"),
				"fieldname": "commission_amount",
				"fieldtype": "Currency",
				"width": 110,
			},
			{
				"label": _("Sales Invoice"),
				"fieldname": "name",
				"fieldtype": "Link",
				"options": "Sales Invoice",
				"width": 140,
			},
			{
				"label": _("Customer"),
				"fieldname": "customer",
				"fieldtype": "Link",
				"options": "Customer",
				"width": 140,
			},
			{
				"label": _("Invoice Date"),
				"fieldname": "posting_date",
				"fieldtype": "Date",
				"width": 80,
			},
			{
				"label": _("Clearing Date"),
				"fieldname": "clearing_date",
				"fieldtype": "Date",
				"width": 80,
			},
			{
				"label": _("Age"),
				"fieldname": "age",
				"fieldtype": "Int",
				"width": 60,
			},
			{
				"label": _("Grand Total"),
				"fieldname": "base_grand_total",
				"fieldtype": "Currency",
				"width": 110,
			},
			{
				"label": _("Outstanding Amount"),
				"fieldname": "outstanding_amount",
				"fieldtype": "Currency",
				"width": 110,
				"hide_if_exclude_unpaid": 1,
			},
			{
				"label": _("Paid Amount"),
				"fieldname": "paid_amount",
				"fieldtype": "Currency",
				"width": 110,
			},
			{
				"label": _("Total Deductions"),
				"fieldname": "total_deductions",
				"fieldtype": "Currency",
				"width": 110,
			},
			{
				"label": _("Credit Note"),
				"fieldname": "return_amount",
				"fieldtype": "Currency",
				"width": 110,
			},
			{
				"label": _("Portion %"),
				"fieldname": "invoice_portion",
				"fieldtype": "Percent",
				"width": 80,
			},
		]

		if self.filters.show_deduction_details:
			for account in self.adjustment_details.accounts:
				columns.append({
					"label": account,
					"fieldname": "adj_" + scrub(account),
					"fieldtype": "Currency",
					"options": "currency",
					"width": 120,
					"is_adjustment": 1,
				})
		#
		# if self.filters.exclude_unpaid_invoices:
		# 	columns = [c for c in columns if not c.get('hide_if_exclude_unpaid')]

		return columns


def get_late_payment_deduction_percent(sales_commission_category, payment_days):
	deduction_percent = 0

	if sales_commission_category.late_payment_deduction and payment_days is not None:
		# The row with the most days that the payment is over
		for d in sorted(sales_commission_category.late_payment_deduction, key=lambda d: cint(d.days)):
			if cint(payment_days) > cint(d.days):
				deduction_percent = flt(d.deduction_percent)

	return deduction_percent


def execute(filters=None):
	return SalesPersonCommissionSummary(filters).run()


# TODO
# Credit Note Cases
# No negative commission on more deduction than net
# Write Off penalty
