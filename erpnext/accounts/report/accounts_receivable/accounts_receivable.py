# Copyright (c) 2015, Frappe Technologies Pvt. Ltd.
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _, scrub
from frappe.desk.query_report import group_report_data
from frappe.utils import cint, cstr, flt, formatdate, getdate

import erpnext
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
from erpnext.accounts.report.financial_statements import get_cost_centers_with_children
from erpnext.accounts.utils import (
	get_additional_sales_invoice_no_fields,
	get_advance_against_voucher_types,
	get_currency_precision,
)
from erpnext.permissions import get_report_match_conditions


class ReceivablePayableReport:
	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or {})
		self.currency_precision = get_currency_precision() or 2
		self.has_cost_center = False
		self.has_branch = False
		self.has_project = False
		self.has_account_manager = False

		self.advance_against_voucher_types = get_advance_against_voucher_types()

		self.additional_sales_invoice_no_fields = []
		self.has_additional_sales_invoice_no = set()

	def run(self, args):
		self.validate_filters(args)

		data = self.get_data()
		columns = self.get_columns()

		grouped_data = self.get_grouped_data(columns, data)
		chart = self.get_chart_data(data)

		return columns, grouped_data, None, chart

	def validate_filters(self, args):
		self.filters.party_type = args.get("party_type")
		self.party_naming_by = frappe.db.get_single_value(args.get("naming_by")[0], args.get("naming_by")[1])
		self.show_party_name = self.party_naming_by in ("Naming Series", "Employee Number")

		self.filters.report_date = getdate(self.filters.report_date)
		self.age_as_on = getdate() if self.filters.report_date > getdate() else self.filters.report_date

		self.validate_ageing_filter()

		if not self.filters.get("company"):
			self.filters.company = erpnext.get_default_company()
		self.company_currency = frappe.get_cached_value("Company", self.filters.company, "default_currency")
		self.account_currency = self.company_currency

		if self.filters.get("cost_center"):
			self.filters.cost_center = get_cost_centers_with_children(self.filters.get("cost_center"))

		if self.filters.get("project"):
			if isinstance(self.filters.get("project"), str):
				self.filters.project = [self.filters.project]

		if self.filters.get("branch"):
			if isinstance(self.filters.get("branch"), str):
				self.filters.branch = [self.filters.branch]

		if self.filters.get("sales_person"):
			sales_person = self.filters.sales_person
			self.filters.sales_person = frappe.get_all("Sales Person", filters={
				"name": ["descendants of", self.filters.sales_person],
			})
			self.filters.sales_person = set([sales_person] + [d.name for d in self.filters.sales_person])

		self.dr_or_cr = "debit" if erpnext.get_party_account_type(self.filters.party_type) == "Receivable" else "credit"
		if self.filters.get("party_type") == "Employee":
			self.dr_or_cr = "debit"

		self.reverse_dr_or_cr = "credit" if self.dr_or_cr == "debit" else "debit"

		if self.get_invoice_doctype() == "Sales Invoice":
			self.additional_sales_invoice_no_fields = get_additional_sales_invoice_no_fields()

	def validate_ageing_filter(self):
		self.ageing_range = [cint(r.strip()) for r in self.filters.get("ageing_range", "").split(",") if r]
		self.ageing_range = sorted(list(set(self.ageing_range)))
		self.ageing_column_count = len(self.ageing_range) + 1

	def get_data(self):
		self.get_gl_entries()
		self.get_pdc_details()
		self.get_return_entries()
		self.get_sales_persons_map()
		self.get_projects_map()
		self.get_employee_advance_map()

		vouchers_visited = set()
		gles_to_add = []
		for gle in self.gl_entries_till_date:
			if not self.is_permitted(gle):
				continue

			# Checked first: the voucher check below is true for every entry
			if self.filters.party_type == "Employee" and gle.against_voucher_type == "Employee Advance":
				self.add_employee_advance_entry(gle, vouchers_visited, gles_to_add)
				continue

			if (
				self.get_gl_entries_for(gle.party, gle.voucher_type, gle.voucher_no)
				and self.is_in_cost_center(gle)
				and self.is_in_project(gle)
				and self.is_in_branch(gle)
				and self.is_in_sales_person(gle)
				and self.is_in_item_filtered_invoice(gle)
			):
				key = (gle.party, gle.voucher_type, gle.voucher_no)
				if key in vouchers_visited:
					continue

				self.calculate_gle_outstanding(gle)

				if abs(gle.outstanding_amount) >= 0.1 / 10 ** self.currency_precision:
					gles_to_add.append(gle)

				vouchers_visited.add(key)

		parties = {gle.party for gle in gles_to_add}
		self.get_party_map(parties)
		self.get_voucher_details_map(gles_to_add)
		self.get_delivery_notes_map(gles_to_add)

		data = []
		for gle in gles_to_add:
			row = self.prepare_row(gle)
			data.append(row)

		cumulative_outstanding = 0.0
		for row in data:
			cumulative_outstanding += flt(row.get("outstanding_amount"))
			row["cumulative_outstanding"] = cumulative_outstanding

		return data

	def get_gl_entries(self):
		conditions, values = self.prepare_conditions()

		if self.use_account_currency():
			select_fields = "gle.debit_in_account_currency as debit, gle.credit_in_account_currency as credit"
		else:
			select_fields = "gle.debit, gle.credit"

		if "branch" in get_accounting_dimensions():
			select_fields += ", gle.branch"

		# Like the Cost Center filter, User Permissions pick the rows, not the entries: a payment from another cost
		# center still counts against the invoice
		if match_conditions := get_report_match_conditions("GL Entry", alias="gle"):
			select_fields += f", ({match_conditions}) as is_permitted"

		self.gl_entries = frappe.db.sql(f"""
			select
				gle.name, gle.posting_date, gle.due_date,
				gle.account, gle.party_type, gle.party,
				gle.voucher_type, gle.voucher_no,
				gle.against_voucher_type, gle.against_voucher,
				gle.account_currency, gle.remarks,
				gle.cost_center, gle.project,
				{select_fields}
			from `tabGL Entry` gle
			where gle.party_type = %s
				and (gle.party is not null and gle.party != '')
				{conditions}
			order by gle.posting_date, gle.party
		""", values, as_dict=True)

		self.future_gl_entries = []
		self.gl_entries_till_date = []

		self.gl_entries_map = {}
		self.future_vouchers = set()
		self.vouchers_till_date = set()
		self.voucher_nos_till_date = set()

		for gle in self.gl_entries:
			if gle.posting_date > self.filters.report_date:
				self.future_gl_entries.append(gle)
				self.future_vouchers.add((gle.voucher_type, gle.voucher_no))
			else:
				self.gl_entries_till_date.append(gle)
				self.vouchers_till_date.add((gle.voucher_type, gle.voucher_no))
				self.voucher_nos_till_date.add(gle.voucher_no)

			key = (gle.party, gle.voucher_type, gle.voucher_no)
			self.gl_entries_map.setdefault(key, []).append(gle)

			if (
				gle.against_voucher_type and gle.against_voucher
				and (gle.voucher_type, gle.voucher_no) != (gle.against_voucher_type, gle.against_voucher)
			):
				key = (gle.party, gle.against_voucher_type, gle.against_voucher)
				self.gl_entries_map.setdefault(key, []).append(gle)

		return self.gl_entries

	def prepare_conditions(self):
		conditions = [""]
		values = [self.filters.party_type]

		if self.filters.company:
			conditions.append("gle.company = %s")
			values.append(self.filters.company)

		if self.filters.finance_book:
			conditions.append("ifnull(gle.finance_book,'') in (%s, '')")
			values.append(self.filters.finance_book)

		party = self.get_filter_party()
		if party:
			conditions.append("gle.party = %s")
			values.append(party)

		if self.filters.party_type == "Customer":
			account_type = "Receivable"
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
				conditions.append("gle.party in (select name from tabCustomer where payment_terms=%s)")
				values.append(self.filters.get("payment_terms_template"))

			if self.filters.get("account_manager"):
				lft, rgt = frappe.db.get_value("Sales Person",
					self.filters.get("account_manager"), ["lft", "rgt"])

				conditions.append("""gle.party in (select name from tabCustomer
					where exists(select name from `tabSales Person` where lft >= {0} and rgt <= {1}
						and name=tabCustomer.account_manager))""".format(lft, rgt))

		elif self.filters.party_type == "Supplier":
			account_type = "Payable"
			if self.filters.get("supplier_group"):
				lft, rgt = frappe.db.get_value("Supplier Group",
					self.filters.get("supplier_group"), ["lft", "rgt"])

				conditions.append("""gle.party in (select name from tabSupplier
					where exists(select name from `tabSupplier Group` where lft >= {0} and rgt <= {1}
						and name=tabSupplier.supplier_group))""".format(lft, rgt))

		elif self.filters.party_type == "Employee":
			account_type = ["in", ["Payable", "Receivable"]]
			if self.filters.get("department"):
				lft, rgt = frappe.db.get_value("Department",
					self.filters.get("department"), ["lft", "rgt"])

				conditions.append("""gle.party in (select name from tabEmployee
					where exists(select name from `tabDepartment` where lft >= {0} and rgt <= {1}
						and name=tabEmployee.department))""".format(lft, rgt))

			if self.filters.get("designation"):
				conditions.append("gle.party in (select name from tabEmployee where designation=%s)")
				values.append(self.filters.get("designation"))

			if self.filters.get("branch"):
				conditions.append("gle.party in (select name from tabEmployee where branch in %s)")
				values.append(self.filters.get("branch"))

		if self.filters.get("account"):
			accounts = [self.filters.get("account")]
		else:
			accounts = [d.name for d in frappe.get_all("Account",
			filters={"account_type": account_type, "company": self.filters.company})]
		conditions.append("gle.account in (%s)" % ",".join(["%s"] * len(accounts)))
		values += accounts

		if self.filters.get("project"):
			# Only the project's vouchers can be rows
			vouchers = self.get_project_vouchers(accounts) or [""]
			conditions.append("(gle.voucher_no in %s or gle.against_voucher in %s)")
			values += [vouchers, vouchers]

		return " and ".join(conditions), values

	def get_project_vouchers(self, accounts):
		"""The project's vouchers and the vouchers they're against"""
		values = {
			"party_type": self.filters.party_type,
			"company": self.filters.company,
			"accounts": accounts,
			"project": self.filters.project,
		}

		vouchers = set(frappe.db.sql_list("""
			select distinct voucher_no
			from `tabGL Entry`
			where party_type = %(party_type)s and company = %(company)s and account in %(accounts)s
				and project in %(project)s
		""", values))

		doctypes = [self.get_invoice_doctype(), "Payment Entry"]
		if self.filters.party_type == "Employee":
			doctypes.append("Employee Advance")

		for doctype in doctypes:
			if doctype:
				vouchers.update(frappe.get_all(doctype, filters={"project": ["in", self.filters.project], "docstatus": 1},
					pluck="name"))

		if vouchers:
			against_vouchers = frappe.db.sql_list("""
				select distinct against_voucher
				from `tabGL Entry`
				where voucher_no in %(vouchers)s and party_type = %(party_type)s and ifnull(against_voucher, '') != ''
			""", {**values, "vouchers": list(vouchers)})
			vouchers.update(against_vouchers)

		return list(vouchers)

	def get_gl_entries_for(self, party, against_voucher_type, against_voucher):
		key = (party, against_voucher_type, against_voucher)
		return self.gl_entries_map.get(key, [])

	def get_pdc_details(self):
		self.pdc_details = frappe._dict()

		pdc_via_pe = frappe.db.sql("""
			select
				pref.reference_name as invoice_no, pent.party, pent.party_type,
				pent.posting_date as pdc_date,
				ifnull(pref.allocated_amount, 0) as pdc_amount,
				pent.reference_no as pdc_ref
			from `tabPayment Entry` as pent
			inner join `tabPayment Entry Reference` as pref on pref.parent = pent.name
			where pent.docstatus < 2 and pent.posting_date > %s and pent.party_type = %s
		""", (self.filters.report_date, self.filters.party_type), as_dict=1)

		for pdc in pdc_via_pe:
			self.pdc_details.setdefault((pdc.invoice_no, pdc.party), []).append(pdc)

		if self.use_account_currency():
			amount_field = ("jea.debit_in_account_currency"
				if erpnext.get_party_account_type(self.filters.party_type) == "Payable" else "jea.credit_in_account_currency")
		else:
			amount_field = "jea.debit" if erpnext.get_party_account_type(self.filters.party_type) == "Payable" else "jea.credit"

		pdc_via_je = frappe.db.sql("""
			select
				jea.reference_name as invoice_no, jea.party, jea.party_type,
				je.posting_date as pdc_date, ifnull({0}, 0) as pdc_amount,
				jea.cheque_no as pdc_ref
			from `tabJournal Entry` as je
			inner join `tabJournal Entry Account` as jea on jea.parent = je.name
			where je.docstatus < 2 and je.posting_date > %s and jea.party_type = %s
		""".format(amount_field), (self.filters.report_date, self.filters.party_type), as_dict=1)

		for pdc in pdc_via_je:
			self.pdc_details.setdefault((pdc.invoice_no, pdc.party), []).append(pdc)

		return self.pdc_details

	def get_return_entries(self):
		self.return_entries = {}

		doctype = self.get_invoice_doctype()
		if not doctype:
			return self.return_entries

		self.return_entries = dict(frappe.get_all(
			doctype,
			filters={"is_return": 1, "docstatus": 1},
			fields=["name", "return_against"],
			order_by=None,
			as_list=1,
		))
		return self.return_entries

	def get_sales_persons_map(self):
		self.sales_persons_map = {}

		if self.filters.party_type == "Customer" and self.voucher_nos_till_date:
			data = frappe.db.sql("""
				select parenttype, parent, sales_person
				from `tabSales Team`
				where parent in %s and docstatus = 1
			""", [self.voucher_nos_till_date], as_dict=1)

			for d in data:
				self.sales_persons_map.setdefault((d.parenttype, d.parent), []).append(d.sales_person)

		return self.sales_persons_map

	def get_projects_map(self):
		self.projects_map = {}

		# A Payment Entry's receivable or payable entry has no project of its own
		for doctype in (self.get_invoice_doctype(), "Payment Entry"):
			if not doctype:
				continue

			vouchers = [voucher_no for voucher_type, voucher_no in self.vouchers_till_date if voucher_type == doctype]
			if vouchers:
				data = frappe.db.sql(f"""
					select name, project
					from `tab{doctype}`
					where docstatus = 1 and project is not null and project != '' and name in %s
				""", [vouchers], as_dict=1)

				for d in data:
					self.projects_map[doctype, d.name] = d.project

		return self.projects_map

	def get_employee_advance_map(self):
		self.employee_advance_map = {}
		if self.filters.party_type != "Employee":
			return self.employee_advance_map

		names = {d.against_voucher for d in self.gl_entries_till_date if d.against_voucher_type == "Employee Advance"}
		if not names:
			return self.employee_advance_map

		employee_advances = frappe.db.sql("""
			select ea.name, ea.cost_center, ea.project, ea.purpose
			from `tabEmployee Advance` ea
			where ea.docstatus = 1 and ea.name in %s
			""", [names], as_dict=1)

		for d in employee_advances:
			self.employee_advance_map[d.name] = d

		return self.employee_advance_map

	def get_voucher_details_map(self, gles_to_add):
		self.voucher_details = {}

		if self.filters.party_type == "Customer":
			invoices = {gle.voucher_no for gle in gles_to_add if gle.voucher_type == "Sales Invoice"}
			if invoices:
				additional_fields = ", ".join([f for f in self.additional_sales_invoice_no_fields])
				additional_fields = f", {additional_fields}" if additional_fields else ""

				data = frappe.db.sql(f"""
					select name, due_date, po_no, contact_person, territory {additional_fields}
					from `tabSales Invoice`
					where docstatus = 1 and name in %s
				""", [invoices], as_dict=1)
				for d in data:
					self.voucher_details["Sales Invoice", d.name] = d

		if self.filters.party_type == "Supplier":
			invoices = {gle.voucher_no for gle in gles_to_add if gle.voucher_type == "Purchase Invoice"}
			lcvs = {gle.voucher_no for gle in gles_to_add if gle.voucher_type == "Landed Cost Voucher"}

			if invoices:
				data = frappe.db.sql("""
					select name, due_date, bill_no, bill_date, contact_person
					from `tabPurchase Invoice`
					where docstatus = 1 and name in %s
				""", [invoices], as_dict=1)
				for d in data:
					self.voucher_details["Purchase Invoice", d.name] = d

			if lcvs:
				data = frappe.db.sql("""
					select name, due_date, bill_no, bill_date
					from `tabLanded Cost Voucher`
					where docstatus = 1 and name in %s
				""", [lcvs], as_dict=1)
				for d in data:
					self.voucher_details["Landed Cost Voucher", d.name] = d

		journal_entries = {gle.voucher_no for gle in gles_to_add if gle.voucher_type == "Journal Entry"}
		if journal_entries:
			data = frappe.db.sql("""
				select name, due_date, bill_no, bill_date
				from `tabJournal Entry`
				where docstatus = 1 and name in %s
				""", [journal_entries], as_dict=1)

			for d in data:
				self.voucher_details["Journal Entry", d.name] = d

		return self.voucher_details

	def get_delivery_notes_map(self, gles_to_add):
		self.delivery_notes_map = {}
		if self.filters.party_type != "Customer":
			return self.delivery_notes_map

		invoices = {gle.voucher_no for gle in gles_to_add if gle.voucher_type == "Sales Invoice"}
		if not invoices:
			return self.delivery_notes_map

		invoice_data = frappe.db.sql("""
			select parent as sales_invoice, delivery_note
			from `tabSales Invoice Item`
			where docstatus = 1 and delivery_note is not null and delivery_note != '' and parent in %s
		""", [invoices], as_dict=1)

		for d in invoice_data:
			self.delivery_notes_map.setdefault(d.sales_invoice, set()).add(d.delivery_note)

		delivery_data = frappe.db.sql("""
			select sales_invoice, parent as delivery_note
			from `tabDelivery Note Item`
			where docstatus = 1 and sales_invoice in %s
		""", [invoices], as_dict=1)

		for d in delivery_data:
			self.delivery_notes_map.setdefault(d.sales_invoice, set()).add(d.delivery_note)

		return self.delivery_notes_map

	def get_party_map(self, parties):
		self.party_map = {}

		if parties:
			if self.filters.party_type == "Customer":
				party_data = frappe.db.sql("""
					select
						p.name,
						p.customer_name,
						p.customer_group,
						p.territory,
						p.customer_primary_contact as contact_person,
						p.payment_terms,
						p.tax_id,
						p.account_manager
					from `tabCustomer` p
					where p.name in %s
				""", [parties], as_dict=True)

			elif self.filters.party_type == "Supplier":
				party_data = frappe.db.sql("""
					select p.name, p.supplier_name, p.supplier_group, p.tax_id, p.payment_terms
					from `tabSupplier` p
					where p.name in %s
				""", [parties], as_dict=True)

			elif self.filters.party_type == "Employee":
				party_data = frappe.db.sql("""
					select p.name, p.employee_name, p.department, p.designation, p.employment_type
					from `tabEmployee` p
					where p.name in %s
				""", [parties], as_dict=True)
			else:
				party_data = []

			self.party_map = {d.name: d for d in party_data}

			if self.filters.party_type == "Customer":
				credit_limits = frappe.get_all("Customer Credit Limit", filters={
					"parenttype": "Customer", "parent": ["in", list(parties)], "company": self.filters.company,
				}, fields=["parent", "credit_limit"])
				for d in credit_limits:
					self.party_map[d.parent].credit_limit = d.credit_limit

		return self.party_map

	def is_receivable_or_payable(self, gle):
		return (
			# advance
			(not gle.against_voucher)

			# against sales order/purchase order
			or (gle.against_voucher_type in self.advance_against_voucher_types and gle.against_voucher_type != "Employee Advance")

			# entries adjusted with future vouchers
			or ((gle.against_voucher_type, gle.against_voucher) in self.future_vouchers)
		)

	def is_permitted(self, gle):
		return gle.get("is_permitted", 1)

	def is_in_scope(self, gle):
		return self.is_permitted(gle) and self.is_in_cost_center(gle) and self.is_in_branch(gle)

	def is_own_line(self, e, gle):
		if e.voucher_type != gle.voucher_type or e.voucher_no != gle.voucher_no:
			return False

		is_against_itself = e.against_voucher_type == gle.voucher_type and e.against_voucher == gle.voucher_no
		return is_against_itself or self.is_receivable_or_payable(e)

	def is_in_cost_center(self, gle):
		if self.filters.get("cost_center"):
			return gle.cost_center and gle.cost_center in self.filters.cost_center
		else:
			return True

	def is_in_branch(self, gle):
		if self.filters.get("branch"):
			return gle.branch and gle.branch in self.filters.branch
		else:
			return True

	def is_in_project(self, gle):
		project = gle.project
		if not project:
			project = self.projects_map.get((gle.voucher_type, gle.voucher_no))

		if self.filters.get("project"):
			return project and project in self.filters.project
		else:
			return True

	def is_in_sales_person(self, gle):
		if self.filters.get("sales_person"):
			sales_persons = self.get_row_sales_persons(gle)
			return bool([sp for sp in sales_persons if sp in self.filters.sales_person])
		else:
			return True

	def is_in_item_filtered_invoice(self, gle):
		if self.filters.get("has_item"):
			return gle.voucher_type == self.get_invoice_doctype() and gle.voucher_no in self.get_item_filtered_invoices()
		else:
			return True

	def get_item_filtered_invoices(self):
		if not self.filters.get("has_item") or self.filters.get("party_type") not in ["Customer", "Supplier"]:
			return []

		if not hasattr(self, "item_filtered_invoices"):
			item_doctype = self.get_invoice_doctype()
			self.item_filtered_invoices = set(frappe.db.sql_list("""
				select distinct parent from `tab{dt} Item` where item_code = %s
			""".format(dt=item_doctype), self.filters.get("has_item")))

		return self.item_filtered_invoices

	def calculate_gle_outstanding(self, gle):
		gle.invoiced_amount = 0
		gle.paid_amount = 0
		gle.return_amount = 0

		all_gles = [
			e for e in self.get_gl_entries_for(gle.party, gle.voucher_type, gle.voucher_no)
			if getdate(e.posting_date) <= self.filters.report_date
		]

		# As in Customer Ledger Summary, the voucher's own lines (not against another voucher) go by their own cost
		# center, branch and permission, e.g. an unallocated part of a payment without a cost center. Lines against
		# the voucher follow it: with none of its own lines in scope, nothing counts
		own_gles = [e for e in all_gles if self.is_own_line(e, gle)]
		own_gles_out_of_scope = [e for e in own_gles if not self.is_in_scope(e)]
		if own_gles and len(own_gles_out_of_scope) == len(own_gles):
			all_gles = []

		for e in all_gles:
			if e in own_gles_out_of_scope:
				continue

			same_as_posting_voucher = e.voucher_type == gle.voucher_type and e.voucher_no == gle.voucher_no
			same_as_against_voucher = e.against_voucher_type == gle.voucher_type and e.against_voucher == gle.voucher_no

			amount = flt(e.get(self.dr_or_cr)) - flt(e.get(self.reverse_dr_or_cr))

			if same_as_posting_voucher and self.is_receivable_or_payable(e):
				# invoicing line
				if amount >= 0:
					gle.invoiced_amount += amount

				# standalone return line
				elif e.voucher_no in self.return_entries:
					gle.return_amount -= amount

				# unallocated payment line
				else:
					gle.paid_amount -= amount

			elif same_as_against_voucher:
				# return against line
				if e.voucher_no in self.return_entries:
					gle.return_amount -= amount

				# payment against line
				else:
					gle.paid_amount -= amount

		gle.outstanding_amount = flt(
			gle.invoiced_amount - gle.paid_amount - gle.return_amount,
			self.currency_precision,
		)

		gle.invoiced_amount = flt(gle.invoiced_amount, self.currency_precision)
		gle.paid_amount = flt(gle.paid_amount, self.currency_precision)
		gle.return_amount = flt(gle.return_amount, self.currency_precision)

	def add_employee_advance_entry(self, gle, vouchers_visited, gles_to_add):
		# One row per Employee Advance, for all entries against it
		key = ("Employee Advance", gle.against_voucher)
		if key in vouchers_visited:
			return

		ea_details = self.employee_advance_map.get(gle.against_voucher, frappe._dict())
		if not self.is_in_cost_center(ea_details) or not self.is_in_project(ea_details):
			return

		vouchers_visited.add(key)
		gle.outstanding_amount, gle.return_amount, gle.payment_amount = self.get_employee_advance_outstanding(
			gle, self.filters.report_date,
		)

		if abs(gle.outstanding_amount) < 0.1 / 10 ** self.currency_precision:
			return

		ea = gle.copy()
		ea.credit = 0
		ea.debit = gle.payment_amount
		# Paid out to the employee, and claimed against it
		ea.invoiced_amount = flt(gle.payment_amount, self.currency_precision)
		ea.paid_amount = flt(ea.invoiced_amount - gle.outstanding_amount - gle.return_amount, self.currency_precision)
		ea.voucher_type = gle.against_voucher_type
		ea.voucher_no = gle.against_voucher
		ea.remarks = ea_details.purpose
		ea.cost_center = ea_details.cost_center
		ea.project = ea_details.project

		gles_to_add.append(ea)

	def get_employee_advance_outstanding(self, gle, report_date):
		claimed_amount, payment_amount, return_amount = 0.0, 0.0, 0.0

		for e in self.get_gl_entries_for(gle.party, gle.against_voucher_type, gle.against_voucher):
			if getdate(e.posting_date) <= report_date:
				payment_amount += flt(e.debit, self.currency_precision)

				if e.voucher_type == "Expense Claim":
					claimed_amount += flt(e.credit, self.currency_precision)
				else:
					return_amount += flt(e.credit, self.currency_precision)

		outstanding_amount = payment_amount - claimed_amount - return_amount
		return outstanding_amount, return_amount, payment_amount

	def prepare_row(self, gle):
		row = frappe._dict()

		voucher_details = self.voucher_details.get((gle.voucher_type, gle.voucher_no), frappe._dict())

		# Voucher and dates
		row["voucher_type"] = gle.voucher_type
		row["voucher_no"] = gle.voucher_no
		row["remarks"] = gle.remarks

		row["posting_date"] = gle.posting_date
		row["due_date"] = voucher_details.get("due_date") or gle.due_date

		row["bill_no"] = voucher_details.get("bill_no")
		row["bill_date"] = voucher_details.get("bill_date")

		# Party, accounts and dimensions
		row["party"] = gle.party
		row["party_name"] = self.get_party_name(gle.party)

		row["account"] = gle.account
		row["cost_center"] = gle.cost_center
		row["project"] = gle.project or self.projects_map.get((gle.voucher_type, gle.voucher_no))
		row["branch"] = gle.branch

		# Voucher Details
		row["po_no"] = voucher_details.get("po_no")
		if gle.voucher_type == "Sales Invoice":
			row["delivery_note"] = ", ".join(self.delivery_notes_map.get(gle.voucher_no, []))

		# Party Details
		if self.filters.get("party_type") == "Customer":
			row["account_manager"] = self.get_account_manager(gle.party)
			row["customer_group"] = self.get_customer_group(gle.party)
			row["territory"] = self.get_territory(gle.party, gle.voucher_type, gle.voucher_no)
			row["contact"] = self.get_contact_person(gle.party, gle.voucher_type, gle.voucher_no)

			row["sales_person"] = ", ".join(self.get_row_sales_persons(gle))

		if self.filters.get("party_type") == "Supplier":
			row["supplier_group"] = self.get_supplier_group(gle.party)

		# Amounts
		row["invoiced_amount"] = gle.invoiced_amount
		row["paid_amount"] = gle.paid_amount
		row["return_amount"] = gle.return_amount
		row["outstanding_amount"] = gle.outstanding_amount

		row["currency"] = gle.account_currency if self.use_account_currency() else self.company_currency
		self.account_currency = row["currency"]

		# ageing data
		if self.filters.ageing_based_on == "Due Date":
			entry_date = row.due_date or gle.posting_date
		elif self.filters.ageing_based_on == "Supplier Invoice Date":
			entry_date = row.bill_date or gle.posting_date
		else:
			entry_date = gle.posting_date

		row["age"], ageing_data = get_ageing_data(self.ageing_range, self.age_as_on, entry_date, gle.outstanding_amount)
		for i, age_range_value in enumerate(ageing_data):
			row["range{0}".format(i + 1)] = age_range_value

		# issue 6371-Ageing buckets should not have amounts if due date is not reached
		if (
			self.filters.ageing_based_on == "Due Date"
			and getdate(row.due_date or gle.posting_date) > getdate(self.filters.report_date)
		):
			for i in range(self.ageing_column_count):
				row["range{}".format(i + 1)] = 0

		if (
			self.filters.ageing_based_on == "Supplier Invoice Date"
			and getdate(row.bill_date or gle.posting_date) > getdate(self.filters.report_date)
		):
			for i in range(self.ageing_column_count):
				row["range{}".format(i + 1)] = 0

		# PDC
		pdc_list = self.pdc_details.get((gle.voucher_no, gle.party), [])
		pdc_amount = 0
		pdc_details = []
		for d in pdc_list:
			pdc_amount += flt(d.pdc_amount)
			if pdc_amount and d.pdc_ref and d.pdc_date:
				pdc_details.append(cstr(d.pdc_ref) + "/" + formatdate(d.pdc_date))

		remaining_balance = gle.outstanding_amount - flt(pdc_amount)
		pdc_details = ", ".join(pdc_details)

		row["pdc/lc_ref"] = pdc_details
		row["pdc/lc_amount"] = pdc_amount
		row["remaining_balance"] = remaining_balance

		# Additional Invoice # Fields
		for f in self.additional_sales_invoice_no_fields:
			row[f] = voucher_details.get(f)
			if row.get(f):
				self.has_additional_sales_invoice_no.add(f)

				if not row.get("reference_no"):
					row["reference_no"] = row.get(f)

		if row.cost_center:
			self.has_cost_center = True
		if row.branch:
			self.has_branch = True
		if row.project:
			self.has_project = True
		if row.account_manager:
			self.has_account_manager = True

		return row

	def get_grouped_data(self, columns, data):
		level1 = self.filters.get("group_by", "").replace("Group by ", "")
		level2 = self.filters.get("group_by_2", "").replace("Group by ", "")
		level1_fieldname = "party" if level1 in ["Customer", "Supplier", "Employee"] else scrub(level1)
		level2_fieldname = "party" if level2 in ["Customer", "Supplier", "Employee"] else scrub(level2)

		group_by = [None]
		group_by_labels = {}
		if level1:
			group_by.append(level1_fieldname)
			group_by_labels[level1_fieldname] = level1
		if level2:
			group_by.append(level2_fieldname)
			group_by_labels[level2_fieldname] = level2

		if len(group_by) <= 1:
			return self.group_aggregate_age(data, columns)

		total_fields = [c["fieldname"] for c in columns
			if c["fieldtype"] in ["Float", "Currency", "Int"] and c["fieldname"] not in ("age", "cumulative_outstanding")]

		# A party's details for its total row. With a second grouping level, the party group's rows are groups.
		party_rows = {}
		for d in data:
			party_rows.setdefault(d.get("party"), d)

		def postprocess_group(group_object, grouped_by):
			# Copy grouped by into total row
			for f, g in grouped_by.items():
				group_object.totals[f] = g

			if not group_object.group_field:
				group_object.totals["party"] = "'Total'"
			elif group_object.group_field == "party":
				group_object.totals["party"] = group_object.group_value
				group_object.totals["party_name"] = party_rows[group_object.group_value].get("party_name")
			else:
				group_object.totals["party"] = "'{0}: {1}'".format(_(group_object.group_label), group_object.group_value or "None")

			if group_object.group_field == "party":
				group_object.totals["currency"] = party_rows[group_object.group_value].get("currency")
				group_object.totals["account_manager"] = self.get_account_manager(group_object.group_value)
				group_object.totals["customer_group"] = self.get_customer_group(group_object.group_value)
				group_object.totals["territory"] = self.get_territory(group_object.group_value)
				group_object.totals["contact"] = self.get_contact_person(group_object.group_value)

				group_object.tax_id = self.party_map.get(group_object.group_value, {}).get("tax_id")
				group_object.payment_terms = self.party_map.get(group_object.group_value, {}).get("payment_terms")
				group_object.credit_limit = self.party_map.get(group_object.group_value, {}).get("credit_limit")

			group_object.rows = self.group_aggregate_age(group_object.rows, columns, grouped_by)
			if group_object.rows is None:
				group_object.totals = None
			else:
				cumulative_outstanding = 0.0
				for row in group_object.rows:
					cumulative_outstanding += flt(row.get("outstanding_amount"))
					row["cumulative_outstanding"] = cumulative_outstanding

		return group_report_data(data, group_by, total_fields=total_fields, postprocess_group=postprocess_group,
			group_by_labels=group_by_labels)

	def group_aggregate_age(self, data, columns, grouped_by=None):
		if not self.filters.from_date and not self.filters.to_date:
			return data

		within_limit = []
		below_limit = []
		above_limit = []

		if self.filters.ageing_based_on == "Due Date":
			date_field = "due_date"
		elif self.filters.ageing_based_on == "Supplier Invoice Date":
			date_field = "bill_date"
		else:
			date_field = "posting_date"

		for d in data:
			entry_date = d.get(date_field) or d.posting_date
			if d._isGroupTotal or d._isGroup:
				within_limit.append(d)
			elif self.filters.from_date and entry_date < getdate(self.filters.from_date):
				below_limit.append(d)
			elif self.filters.to_date and entry_date > getdate(self.filters.to_date):
				above_limit.append(d)
			else:
				within_limit.append(d)

		if not within_limit:
			return None

		if not below_limit and not above_limit:
			return data

		total_fields = [c["fieldname"] for c in columns
			if c["fieldtype"] in ["Float", "Currency", "Int"] and c["fieldname"] != "age"]

		below_limit_total = group_report_data(below_limit, None, total_fields=total_fields, totals_only=True)
		below_limit_total = below_limit_total[0] if below_limit_total else {}
		above_limit_total = group_report_data(above_limit, None, total_fields=total_fields, totals_only=True)
		above_limit_total = above_limit_total[0] if above_limit_total else {}
		within_limit_total = group_report_data(within_limit, None, total_fields=total_fields, totals_only=True)
		within_limit_total = within_limit_total[0] if within_limit_total else {}

		if grouped_by:
			below_limit_total.update(grouped_by)
			within_limit_total.update(grouped_by)
			above_limit_total.update(grouped_by)

		below_limit_total["party"] = _("'Before {0} Total'").format(formatdate(self.filters.from_date))
		above_limit_total["party"] = _("'After {0} Total'").format(formatdate(self.filters.to_date))

		within_limit_total["_excludeFromTotal"] = True
		within_limit_total["_bold"] = True
		if self.filters.from_date and self.filters.to_date:
			within_limit_total["party"] = _("'Total Between {0} and {1}'").format(formatdate(self.filters.from_date), formatdate(self.filters.to_date))
		elif self.filters.from_date:
			within_limit_total["party"] = _("'Total of {0} and Above'").format(formatdate(self.filters.from_date))
		elif self.filters.to_date:
			within_limit_total["party"] = _("'Total of {0} and Below'").format(formatdate(self.filters.to_date))

		out = []
		if self.filters.to_date:
			out.append(above_limit_total)

		if within_limit:
			if self.filters.to_date:
				out.append({})

			out += within_limit
			out.append(within_limit_total)

			if self.filters.from_date:
				out.append({})

		if self.filters.from_date:
			out.append(below_limit_total)

		return out

	def get_chart_data(self, data):
		rows = []
		for d in data:
			rows.append({"values": [d["range{}".format(i + 1)] for i in range(self.ageing_column_count)]})

		return {
			"data": {
				"labels": [col.get("label") for col in self.ageing_columns],
				"datasets": rows,
			},
			"colors": ["light-blue", "blue", "purple", "orange", "red"],
			"type": "percentage",
			"fieldtype": "Currency",
			"options": getattr(self, "account_currency", None),
		}

	def get_invoice_doctype(self):
		if self.filters.get("party_type") in ["Customer", "Supplier"]:
			return "Sales Invoice" if self.filters.get("party_type") == "Customer" else "Purchase Invoice"

	def get_party_name(self, party):
		return self.party_map.get(party, {}).get(frappe.scrub(self.filters.party_type) + "_name", "")

	def get_contact_person(self, party, voucher_type=None, voucher_no=None):
		contact_person = None

		if voucher_type and voucher_no:
			contact_person = self.voucher_details.get((voucher_type, voucher_no), {}).get("contact_person")
		if not contact_person:
			contact_person = self.party_map.get(party, {}).get("contact_person")

		return contact_person

	def get_territory(self, party, voucher_type=None, voucher_no=None):
		territory = None

		if voucher_type and voucher_no:
			territory = self.voucher_details.get((voucher_type, voucher_no), {}).get("territory")
		if not territory:
			territory = self.party_map.get(party, {}).get("territory")

		return territory

	def get_customer_group(self, party):
		return self.party_map.get(party, {}).get("customer_group")

	def get_account_manager(self, party):
		return self.party_map.get(party, {}).get("account_manager")

	def get_supplier_group(self, party):
		return self.party_map.get(party, {}).get("supplier_group")

	def get_row_sales_persons(self, gle):
		sales_persons = self.get_sales_persons(gle.voucher_type, gle.voucher_no)
		# Not a payment's line against an invoice: the row is its unallocated amount
		if not sales_persons and self.is_receivable_or_payable(gle):
			sales_persons = self.get_sales_persons(gle.against_voucher_type, gle.against_voucher)

		return sales_persons

	def get_sales_persons(self, voucher_type, voucher_no):
		if not voucher_type or not voucher_no:
			return []
		return self.sales_persons_map.get((voucher_type, voucher_no)) or []

	def use_account_currency(self):
		return self.get_filter_party() or self.filters.get("account")

	def get_filter_party(self):
		return self.filters.get(scrub(self.filters.get("party_type")))

	def get_columns(self):
		has_grouping = self.filters.get("group_by") or self.filters.get("group_by_2")
		party_column_width = 80 if self.show_party_name else 200

		columns = [
			{
				"label": _("Date"),
				"fieldtype": "Date",
				"fieldname": "posting_date",
				"width": 80,
			},
			{
				"label": _(self.filters.get("party_type")),
				"fieldtype": "Link",
				"fieldname": "party",
				"filter_fieldname": scrub(self.filters.get("party_type")),
				"options": self.filters.get("party_type"),
				"width": party_column_width if not has_grouping else 300,
			},
		]

		if has_grouping:
			columns = list(reversed(columns))

		if self.show_party_name:
			columns.append({
				"label": _(self.filters.get("party_type") + " Name"),
				"fieldtype": "Data",
				"fieldname": "party_name",
				"width": 180,
			})

		columns += [
			{
				"label": _("Voucher Type"),
				"fieldtype": "Data",
				"fieldname": "voucher_type",
				"width": 100,
			},
			{
				"label": _("Voucher No"),
				"fieldtype": "Dynamic Link",
				"fieldname": "voucher_no",
				"width": 140,
				"options": "voucher_type",
			},
		]

		for field in self.additional_sales_invoice_no_fields:
			if field in self.has_additional_sales_invoice_no:
				label = frappe.get_meta("Sales Invoice").get_label(field)
				columns.append({
					"label": _(label),
					"fieldname": field,
					"fieldtype": "Data",
					"width": 100,
				})

		if self.filters.get("party_type") != "Employee":
			columns.append({
				"label": _("Due Date"),
				"fieldtype": "Date",
				"fieldname": "due_date",
				"width": 80,
			})

		if self.filters.get("party_type") == "Supplier":
			columns += [
				{
					"label": _("Bill No"),
					"fieldtype": "Data",
					"fieldname": "bill_no",
					"width": 80,
				},
				{
					"label": _("Bill Date"),
					"fieldtype": "Date",
					"fieldname": "bill_date",
					"width": 80,
				},
			]

		invoiced_label = "Invoiced Amount"
		paid_label = "Paid Amount"
		return_label = "Returned Amount"
		if self.filters.get("party_type") == "Customer":
			return_label = "Credit Note"
		elif self.filters.get("party_type") == "Supplier":
			return_label = "Debit Note"
		elif self.filters.get("party_type") == "Employee":
			invoiced_label = "Paid Amount"
			paid_label = "Claimed Amount"

		columns += [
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
				"width": 110,
			},
			{
				"label": _(return_label),
				"fieldname": "return_amount",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 110,
			},
			{
				"label": _("Outstanding Amount"),
				"fieldname": "outstanding_amount",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			},
			{
				"label": _("Cumulative Outstanding"),
				"fieldname": "cumulative_outstanding",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			},
		]

		columns.append({
			"label": _("Age"),
			"fieldtype": "Int",
			"fieldname": "age",
			"width": 45,
		})

		if self.filters.get("party_type") == "Employee":
			columns.append({
				"label": _("Account"),
				"fieldtype": "Link",
				"fieldname": "account",
				"options": "Account",
				"width": 150,
			})

		if self.has_cost_center:
			columns.append({
				"label": _("Cost Center"),
				"fieldtype": "Link",
				"fieldname": "cost_center",
				"options": "Cost Center",
				"width": 80,
				"hide_if_filtered": 1,
			})

		if self.has_branch:
			columns.append({
				"label": _("Branch"),
				"fieldtype": "Link",
				"options": "Branch",
				"fieldname": "branch",
				"width": 80,
			})

		if self.has_project:
			columns.append({
				"label": _("Project"),
				"fieldtype": "Link",
				"fieldname": "project",
				"options": "Project",
				"width": 85,
				"hide_if_filtered": 1,
			})

		columns.append({
			"fieldname": "remarks",
			"label": _("Remarks"),
			"fieldtype": "Data",
			"width": 200,
		})

		self.ageing_columns = self.get_ageing_columns()
		columns += self.ageing_columns

		columns += [
			{
				"fieldname": "currency",
				"label": _("Currency"),
				"fieldtype": "Link",
				"options": "Currency",
				"width": 50,
				"currency": self.account_currency,
			},
			{
				"fieldname": "pdc/lc_ref",
				"label": _("PDC/LC Ref"),
				"fieldtype": "Data",
				"width": 110,
			},
			{
				"fieldname": "pdc/lc_amount",
				"label": _("PDC/LC Amount"),
				"fieldtype": "Currency",
				"options": "currency",
				"width": 130,
			},
			{
				"fieldname": "remaining_balance",
				"label": _("Remaining Balance"),
				"fieldtype": "Currency",
				"options": "currency",
				"width": 130,
			},
		]

		if self.filters.get("party_type") == "Customer":
			columns += [
				{
					"label": _("PO #"),
					"fieldtype": "Data",
					"fieldname": "po_no",
					"width": 80,
				},
				{
					"fieldname": "delivery_note",
					"label": _("Delivery Note"),
					"fieldtype": "Link",
					"options": "Delivery Note",
					"width": 100,
				},
				{
					"label": _("Sales Person"),
					"fieldtype": "Data",
					"fieldname": "sales_person",
					"width": 150,
				},
			]

			if self.has_account_manager:
				columns += [
					{
						"label": _("Account Manager"),
						"fieldtype": "Link",
						"fieldname": "account_manager",
						"options": "Sales Person",
						"width": 120,
					},
				]

			columns += [
				{
					"fieldname": "territory",
					"label": _("Territory"),
					"fieldtype": "Link",
					"options": "Territory",
					"width": 100,
				},
				{
					"fieldname": "customer_group",
					"label": _("Customer Group"),
					"fieldtype": "Link",
					"options": "Customer Group",
					"width": 100,
				},
				{
					"label": _("Contact Person"),
					"fieldtype": "Link",
					"fieldname": "contact",
					"options": "Contact",
					"width": 100,
				},
			]
		if self.filters.get("party_type") == "Supplier":
			columns += [
				{
					"fieldname": "supplier_group",
					"label": _("Supplier Group"),
					"fieldtype": "Link",
					"options": "Supplier Group",
					"width": 120,
				},
			]

		return columns

	def get_ageing_columns(self):
		ageing_columns = []
		lower_limit = 0
		for i, upper_limit in enumerate(self.ageing_range):
			ageing_columns.append({
				"label": "{0}-{1}".format(lower_limit, upper_limit),
				"fieldname": "range{}".format(i + 1),
				"fieldtype": "Currency",
				"options": "currency",
				"ageing_column": 1,
				"width": 110,
			})
			lower_limit = upper_limit + 1

		ageing_columns.append({
			"label": "{0}-Above".format(lower_limit),
			"fieldname": "range{}".format(self.ageing_column_count),
			"fieldtype": "Currency",
			"options": "currency",
			"ageing_column": 1,
			"width": 100,
		})
		return ageing_columns


def execute(filters=None):
	args = {
		"party_type": "Customer",
		"naming_by": ["Selling Settings", "cust_master_name"],
	}
	return ReceivablePayableReport(filters).run(args)


def get_ageing_data(ageing_range, age_as_on, entry_date, outstanding_amount):
	outstanding_range = [0.0] * (len(ageing_range) + 1)

	if not (age_as_on and entry_date):
		return 0, outstanding_range

	age = (getdate(age_as_on) - getdate(entry_date)).days or 0
	index = None
	for i, days in enumerate(ageing_range):
		if age <= days:
			index = i
			break

	if index is None:
		index = len(ageing_range)

	outstanding_range[index] = outstanding_amount

	return age, outstanding_range
