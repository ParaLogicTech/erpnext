# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.utils import add_days, flt, formatdate, getdate

from erpnext.permissions import check_gl_report_permission, get_report_match_conditions


def execute(filters=None):
	check_gl_report_permission()

	ReportClass = AssetDepreciationsAndBalances

	hooks = frappe.get_hooks("override_asset_depreciations_and_balances")
	if hooks:
		ReportClass = frappe.get_attr(hooks[-1])

	return ReportClass(filters).run()


class AssetDepreciationsAndBalances:
	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or {})

	def run(self):
		self.validate_filters()

		self.get_data()
		self.prepare_data()
		columns = self.get_columns()

		return columns, self.data

	def validate_filters(self):
		self.filters.from_date = getdate(self.filters.from_date)
		self.filters.to_date = getdate(self.filters.to_date)

		if self.filters.from_date > self.filters.to_date:
			frappe.throw(_("From Date must be before To Date"))

		self.filters.day_before_from_date = add_days(self.filters.from_date, -1)

		group_by_fields = {
			"Asset Category Group": "asset_category_group",
			"Asset Category": "asset_category",
			"Asset": "name",
		}

		self.filters.group_by = self.filters.group_by or "Asset Category Group"
		if self.filters.group_by not in group_by_fields:
			frappe.throw(_("Invalid Group By {0}").format(self.filters.group_by))

		self.group_by_field = group_by_fields[self.filters.group_by]

		for fieldname in ("asset_category_group", "asset_category"):
			if self.filters.get(fieldname):
				self.filters[fieldname] = tuple(self.filters[fieldname])

		if self.filters.document_status:
			self.filters.docstatus = {"Draft": 0, "Submit": 1, "Cancel": 2}.get(self.filters.document_status)

	def get_data(self):
		self.data = self.get_asset_values()
		self.depreciation_map = self.get_depreciation_map()
		self.value_adjustment_map = self.get_value_adjustment_map()

	def get_asset_values(self):
		select_fields_str = ", ".join(self.get_select_fields())
		conditions_str = self.get_conditions_str(self.get_conditions())

		return frappe.db.sql(f"""
			select {select_fields_str},
				a.{self.group_by_field} as group_value,
				ifnull(sum(case when a.purchase_date < %(from_date)s
					and (ifnull(a.disposal_date, 0) = 0 or a.disposal_date >= %(from_date)s)
					then a.gross_purchase_amount else 0 end), 0) as value_as_on_from_date,
				ifnull(sum(case when a.purchase_date >= %(from_date)s
					then a.gross_purchase_amount else 0 end), 0) as value_of_new_purchase,
				ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
					and a.disposal_date >= %(from_date)s and a.disposal_date <= %(to_date)s and a.status = 'Sold'
					then a.gross_purchase_amount else 0 end), 0) as value_of_sold_asset,
				ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
					and a.disposal_date >= %(from_date)s and a.disposal_date <= %(to_date)s and a.status = 'Scrapped'
					then a.gross_purchase_amount else 0 end), 0) as value_of_scrapped_asset,
				ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
					and a.disposal_date >= %(from_date)s and a.disposal_date <= %(to_date)s and a.status = 'Capitalized'
					then a.gross_purchase_amount else 0 end), 0) as value_of_capitalized_asset
			from `tabAsset` a
			where a.company = %(company)s and a.purchase_date <= %(to_date)s {conditions_str}
			group by a.{self.group_by_field}
		""", self.filters, as_dict=1)

	def get_select_fields(self):
		if self.filters.group_by == "Asset":
			return [
				"a.name as asset",
				"a.asset_name",
				"a.status",
				"a.asset_category",
				"a.asset_category_group",
				"a.cost_center",
				"a.total_number_of_depreciations",
				"a.useful_life",
			]
		elif self.filters.group_by == "Asset Category":
			return ["a.asset_category", "a.asset_category_group"]
		else:
			return ["a.asset_category_group"]

	def get_depreciation_map(self):
		conditions_str = self.get_conditions_str(self.get_conditions())
		gl_conditions_str = self.get_conditions_str(self.get_gl_conditions())

		# Depreciation booked in GL during and before the period, plus the opening accumulated depreciation of
		# existing assets. Credits to the depreciation expense account reverse depreciation: before the period
		# they reduce the opening balance, in the period they're shown as reversals.
		depreciation_data = frappe.db.sql(f"""
			select results.group_value,
				sum(results.accumulated_depreciation_as_on_from_date) as accumulated_depreciation_as_on_from_date,
				sum(results.depreciation_eliminated_via_reversal) as depreciation_eliminated_via_reversal,
				sum(results.depreciation_eliminated_during_the_period) as depreciation_eliminated_during_the_period,
				sum(results.depreciation_amount_during_the_period) as depreciation_amount_during_the_period
			from (
				select a.{self.group_by_field} as group_value,
					ifnull(sum(case when gle.posting_date < %(from_date)s
						and (ifnull(a.disposal_date, 0) = 0 or a.disposal_date >= %(from_date)s)
						then gle.debit - gle.credit else 0 end), 0) as accumulated_depreciation_as_on_from_date,
					ifnull(sum(case when gle.posting_date >= %(from_date)s and gle.posting_date <= %(to_date)s
						and (ifnull(a.disposal_date, 0) = 0 or gle.posting_date <= a.disposal_date)
						then gle.credit else 0 end), 0) as depreciation_eliminated_via_reversal,
					ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
						and a.disposal_date >= %(from_date)s and a.disposal_date <= %(to_date)s
						and gle.posting_date <= a.disposal_date
						then gle.debit - gle.credit else 0 end), 0) as depreciation_eliminated_during_the_period,
					ifnull(sum(case when gle.posting_date >= %(from_date)s and gle.posting_date <= %(to_date)s
						and (ifnull(a.disposal_date, 0) = 0 or gle.posting_date <= a.disposal_date)
						then gle.debit else 0 end), 0) as depreciation_amount_during_the_period
				from `tabGL Entry` gle
				join `tabAsset` a on gle.against_voucher = a.name
				join `tabAsset Category Account` aca on aca.parent = a.asset_category and aca.company_name = %(company)s
				join `tabCompany` company on company.name = %(company)s
				where a.docstatus = 1
					and a.company = %(company)s
					and a.purchase_date <= %(to_date)s
					and gle.account = ifnull(aca.depreciation_expense_account, company.depreciation_expense_account)
					{conditions_str} {gl_conditions_str}
				group by a.{self.group_by_field}

				union all

				select a.{self.group_by_field} as group_value,
					ifnull(sum(case when ifnull(a.disposal_date, 0) != 0 and a.disposal_date < %(from_date)s
						then 0 else a.opening_accumulated_depreciation end), 0) as accumulated_depreciation_as_on_from_date,
					0 as depreciation_eliminated_via_reversal,
					ifnull(sum(case when a.disposal_date >= %(from_date)s and a.disposal_date <= %(to_date)s
						then a.opening_accumulated_depreciation else 0 end), 0) as depreciation_eliminated_during_the_period,
					0 as depreciation_amount_during_the_period
				from `tabAsset` a
				where a.company = %(company)s and a.purchase_date <= %(to_date)s {conditions_str}
				group by a.{self.group_by_field}
			) as results
			group by results.group_value
		""", self.filters, as_dict=1)

		return {d.pop("group_value"): d for d in depreciation_data}

	def get_value_adjustment_map(self):
		conditions_str = self.get_conditions_str(self.get_conditions())

		value_adjustment_data = frappe.db.sql(f"""
			select a.{self.group_by_field} as group_value,
				ifnull(sum(case when gle.posting_date < %(from_date)s
					and (a.disposal_date is null or a.disposal_date >= %(from_date)s)
					then gle.debit - gle.credit else 0 end), 0) as adjustment_before_from_date,
				ifnull(sum(case when gle.posting_date <= %(to_date)s
					and (a.disposal_date is null or a.disposal_date > %(to_date)s)
					then gle.debit - gle.credit else 0 end), 0) as adjustment_till_to_date
			from `tabGL Entry` gle
			join `tabAsset` a on gle.against_voucher = a.name
			join `tabAsset Category Account` aca on aca.parent = a.asset_category and aca.company_name = %(company)s
			where a.company = %(company)s
				and a.purchase_date <= %(to_date)s
				and gle.account = aca.fixed_asset_account
				and gle.is_opening = 'No'
				{conditions_str}
			group by a.{self.group_by_field}
		""", self.filters, as_dict=1)

		return {d.pop("group_value"): d for d in value_adjustment_data}

	def get_conditions(self):
		conditions = []

		if self.filters.asset_category_group:
			conditions.append("a.asset_category_group in %(asset_category_group)s")

		if self.filters.asset_category:
			conditions.append("a.asset_category in %(asset_category)s")

		if self.filters.asset:
			conditions.append("a.name = %(asset)s")

		if self.filters.finance_book:
			conditions.append("""exists(select 1 from `tabAsset Finance Book` afb
				where afb.parent = a.name and afb.parenttype = 'Asset' and afb.finance_book = %(finance_book)s)""")

		if self.filters.document_status:
			conditions.append("a.docstatus = %(docstatus)s")

		if self.filters.status:
			conditions.append("a.status = %(status)s")

		if self.filters.cost_center:
			conditions.append("a.cost_center = %(cost_center)s")

		if match_conditions := get_report_match_conditions("Asset", alias="a"):
			conditions.append(match_conditions)

		return conditions

	def get_gl_conditions(self):
		conditions = []

		if self.filters.finance_book:
			conditions.append("ifnull(gle.finance_book, '') = %(finance_book)s")

		return conditions

	def get_conditions_str(self, conditions):
		return "and {0}".format(" and ".join(conditions)) if conditions else ""

	def prepare_data(self):
		for row in self.data:
			group_value = row.pop("group_value")
			row.update(self.depreciation_map.get(group_value, {}))

			adjustments = self.value_adjustment_map.get(group_value, {})
			row.adjustment_before_from_date = flt(adjustments.get("adjustment_before_from_date"))
			row.adjustment_till_to_date = flt(adjustments.get("adjustment_till_to_date"))
			row.adjustment_during_period = row.adjustment_till_to_date - row.adjustment_before_from_date

			row.value_as_on_from_date = flt(row.value_as_on_from_date) + row.adjustment_before_from_date
			row.value_as_on_to_date = (
				row.value_as_on_from_date
				+ flt(row.value_of_new_purchase)
				- flt(row.value_of_sold_asset)
				- flt(row.value_of_scrapped_asset)
				- flt(row.value_of_capitalized_asset)
				+ row.adjustment_during_period
			)

			row.accumulated_depreciation_as_on_to_date = (
				flt(row.accumulated_depreciation_as_on_from_date)
				+ flt(row.depreciation_amount_during_the_period)
				- flt(row.depreciation_eliminated_during_the_period)
				- flt(row.depreciation_eliminated_via_reversal)
			)

			row.net_asset_value_as_on_from_date = row.value_as_on_from_date - flt(row.accumulated_depreciation_as_on_from_date)
			row.net_asset_value_as_on_to_date = row.value_as_on_to_date - row.accumulated_depreciation_as_on_to_date

	def get_columns(self):
		if self.filters.group_by == "Asset":
			columns = [
				{"label": _("Asset"), "fieldname": "asset", "fieldtype": "Link", "options": "Asset", "width": 120},
				{"label": _("Asset Name"), "fieldname": "asset_name", "fieldtype": "Data", "width": 140},
				{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 140},
				{"label": _("Asset Category"), "fieldname": "asset_category", "fieldtype": "Link", "options": "Asset Category",
					"width": 140},
				{"label": _("Asset Category Group"), "fieldname": "asset_category_group", "fieldtype": "Link",
					"options": "Account Group", "width": 140},
				{"label": _("Cost Center"), "fieldname": "cost_center", "fieldtype": "Link", "options": "Cost Center",
					"width": 140},
				{"label": _("Total Number Of Depreciations"), "fieldname": "total_number_of_depreciations",
					"fieldtype": "Int", "width": 140},
				{"label": _("Useful Life (Years)"), "fieldname": "useful_life", "fieldtype": "Float", "width": 140},
			]
		elif self.filters.group_by == "Asset Category":
			columns = [
				{"label": _("Asset Category"), "fieldname": "asset_category", "fieldtype": "Link", "options": "Asset Category",
					"width": 120},
				{"label": _("Asset Category Group"), "fieldname": "asset_category_group", "fieldtype": "Link",
					"options": "Account Group", "width": 140},
			]
		else:
			columns = [
				{"label": _("Asset Category Group"), "fieldname": "asset_category_group", "fieldtype": "Link",
					"options": "Account Group", "width": 140},
			]

		from_date_str = formatdate(self.filters.day_before_from_date)
		to_date_str = formatdate(self.filters.to_date)

		columns += [
			{"label": _("Value as on") + " " + from_date_str, "fieldname": "value_as_on_from_date",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 140},
			{"label": _("Value of New Purchase"), "fieldname": "value_of_new_purchase",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 140},
			{"label": _("Value of Sold Asset"), "fieldname": "value_of_sold_asset",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 140},
			{"label": _("Value of Scrapped Asset"), "fieldname": "value_of_scrapped_asset",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 140},
			{"label": _("Value of New Capitalized Asset"), "fieldname": "value_of_capitalized_asset",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "hidden": 1, "width": 140},
			{"label": _("Value as on") + " " + to_date_str, "fieldname": "value_as_on_to_date",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 140},
			{"label": _("Accumulated Depreciation as on") + " " + from_date_str, "fieldname": "accumulated_depreciation_as_on_from_date",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 270},
			{"label": _("Depreciation Amount during the period"), "fieldname": "depreciation_amount_during_the_period",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 240},
			{"label": _("Depreciation Eliminated due to disposal of assets"), "fieldname": "depreciation_eliminated_during_the_period",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 300},
			{"label": _("Accumulated Depreciation as on") + " " + to_date_str, "fieldname": "accumulated_depreciation_as_on_to_date",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 270},
			{"label": _("Depreciation eliminated via reversal"), "fieldname": "depreciation_eliminated_via_reversal",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 270},
			{"label": _("Net Asset value as on") + " " + from_date_str, "fieldname": "net_asset_value_as_on_from_date",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 200},
			{"label": _("Net Asset value as on") + " " + to_date_str, "fieldname": "net_asset_value_as_on_to_date",
				"fieldtype": "Currency", "options": "Company:company:default_currency", "width": 200},
		]

		return columns
