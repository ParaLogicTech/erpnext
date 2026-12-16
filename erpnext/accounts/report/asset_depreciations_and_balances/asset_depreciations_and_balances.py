# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.utils import add_days, flt, formatdate

from erpnext.permissions import check_gl_report_permission, get_report_match_conditions


def execute(filters=None):
	ReportClass = AssetDepreciationsAndBalances

	hooks = frappe.get_hooks("override_asset_depreciations_and_balances")
	if hooks:
		ReportClass = frappe.get_attr(hooks[-1])

	return ReportClass(filters).run()


class AssetDepreciationsAndBalances:
	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or {})

	def run(self):
		check_gl_report_permission()

		self.filters.day_before_from_date = add_days(self.filters.from_date, -1)
		columns, data = self.get_columns(), self.get_data()
		return columns, data

	def get_columns(self):
		return get_columns(self.filters)

	def get_data(self):
		return get_data(self.filters)


def get_data(filters):
	if filters.get("group_by") == "Asset Category Group":
		return get_group_by_asset_category_group_data(filters)
	elif filters.get("group_by") == "Asset Category":
		return get_group_by_asset_category_data(filters)
	elif filters.get("group_by") == "Asset":
		return get_group_by_asset_data(filters)


def get_group_by_asset_category_group_data(filters):
	data = []

	asset_category_groups = get_asset_category_groups_for_grouped_by_asset_category_group(filters)
	assets = get_assets_for_grouped_by_category_group(filters)
	asset_value_adjustment_map = get_asset_value_adjustment_map_by_category_group(filters)

	for asset_category_group in asset_category_groups:
		row = frappe._dict()
		row.update(asset_category_group)

		adjustments = asset_value_adjustment_map.get(asset_category_group.get("asset_category_group"), {})
		row.adjustment_before_from_date = flt(adjustments.get("adjustment_before_from_date", 0))
		row.adjustment_till_to_date = flt(adjustments.get("adjustment_till_to_date", 0))
		row.adjustment_during_period = row.adjustment_till_to_date - row.adjustment_before_from_date

		row.value_as_on_from_date += row.adjustment_before_from_date
		row.value_as_on_to_date = (
			flt(row.value_as_on_from_date)
			+ flt(row.value_of_new_purchase)
			- flt(row.value_of_sold_asset)
			- flt(row.value_of_scrapped_asset)
			- flt(row.value_of_capitalized_asset)
			+ flt(row.adjustment_during_period)
		)

		row.update(
			next(
				asset
				for asset in assets
				if asset["asset_category_group"] == asset_category_group.get("asset_category_group", "")
			),
		)

		row.accumulated_depreciation_as_on_to_date = (
			flt(row.accumulated_depreciation_as_on_from_date)
			+ flt(row.depreciation_amount_during_the_period)
			- flt(row.depreciation_eliminated_during_the_period)
			- flt(row.depreciation_eliminated_via_reversal)
		)

		row.net_asset_value_as_on_from_date = flt(row.value_as_on_from_date) - flt(
			row.accumulated_depreciation_as_on_from_date,
		)

		row.net_asset_value_as_on_to_date = flt(row.value_as_on_to_date) - flt(
			row.accumulated_depreciation_as_on_to_date,
		)

		data.append(row)

	return data


def get_group_by_asset_category_data(filters):
	data = []

	asset_categories = get_asset_categories_for_grouped_by_category(filters)
	assets = get_assets_for_grouped_by_category(filters)
	asset_value_adjustment_map = get_asset_value_adjustment_map_by_category(filters)

	for asset_category in asset_categories:
		row = frappe._dict()
		row.update(asset_category)

		adjustments = asset_value_adjustment_map.get(asset_category.get("asset_category"), {})
		row.adjustment_before_from_date = flt(adjustments.get("adjustment_before_from_date", 0))
		row.adjustment_till_to_date = flt(adjustments.get("adjustment_till_to_date", 0))
		row.adjustment_during_period = row.adjustment_till_to_date - row.adjustment_before_from_date

		row.value_as_on_from_date += row.adjustment_before_from_date
		row.value_as_on_to_date = (
			flt(row.value_as_on_from_date)
			+ flt(row.value_of_new_purchase)
			- flt(row.value_of_sold_asset)
			- flt(row.value_of_scrapped_asset)
			- flt(row.value_of_capitalized_asset)
			+ flt(row.adjustment_during_period)
		)

		row.update(
			next(
				asset
				for asset in assets
				if asset["asset_category"] == asset_category.get("asset_category", "")
			),
		)

		row.accumulated_depreciation_as_on_to_date = (
			flt(row.accumulated_depreciation_as_on_from_date)
			+ flt(row.depreciation_amount_during_the_period)
			- flt(row.depreciation_eliminated_during_the_period)
			- flt(row.depreciation_eliminated_via_reversal)
		)

		row.net_asset_value_as_on_from_date = flt(row.value_as_on_from_date) - flt(
			row.accumulated_depreciation_as_on_from_date,
		)

		row.net_asset_value_as_on_to_date = flt(row.value_as_on_to_date) - flt(
			row.accumulated_depreciation_as_on_to_date,
		)

		data.append(row)

	return data


def get_asset_category_groups_for_grouped_by_asset_category_group(filters):
	condition_values_dict, condition, _finance_book_filter = get_conditions(filters)
	# nosemgrep
	return frappe.db.sql(
		f"""
		SELECT a.asset_category_group,
			   ifnull(sum(case when a.purchase_date < %(from_date)s then
							   case when ifnull(a.disposal_date, 0) = 0 or a.disposal_date >= %(from_date)s then
									a.gross_purchase_amount
							   else
									0
							   end
						   else
								0
						   end), 0) as value_as_on_from_date,
			   ifnull(sum(case when a.purchase_date >= %(from_date)s then
			   						a.gross_purchase_amount
			   				   else
			   				   		0
			   				   end), 0) as value_of_new_purchase,
			   ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
			   						and a.disposal_date >= %(from_date)s
			   						and a.disposal_date <= %(to_date)s then
							   case when a.status = "Sold" then
							   		a.gross_purchase_amount
							   else
							   		0
							   end
						   else
								0
						   end), 0) as value_of_sold_asset,
			   ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
			   						and a.disposal_date >= %(from_date)s
			   						and a.disposal_date <= %(to_date)s then
							   case when a.status = "Scrapped" then
							   		a.gross_purchase_amount
							   else
							   		0
							   end
						   else
								0
						   end), 0) as value_of_scrapped_asset,
				ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
			   						and a.disposal_date >= %(from_date)s
			   						and a.disposal_date <= %(to_date)s then
							   case when a.status = "Capitalized" then
							   		a.gross_purchase_amount
							   else
							   		0
							   end
						   else
								0
						   end), 0) as value_of_capitalized_asset
		from `tabAsset` a
		where a.company=%(company)s and a.purchase_date <= %(to_date)s {condition}
		group by a.asset_category_group
	""",
		condition_values_dict,
		as_dict=1,
	)


def get_asset_categories_for_grouped_by_category(filters):

	condition_values_dict, condition, _finance_book_filter = get_conditions(filters)
	# nosemgrep
	return frappe.db.sql(
		f"""
		SELECT a.asset_category, a.asset_category_group,
			   ifnull(sum(case when a.purchase_date < %(from_date)s then
							   case when ifnull(a.disposal_date, 0) = 0 or a.disposal_date >= %(from_date)s then
									a.gross_purchase_amount
							   else
									0
							   end
						   else
								0
						   end), 0) as value_as_on_from_date,
			   ifnull(sum(case when a.purchase_date >= %(from_date)s then
			   						a.gross_purchase_amount
			   				   else
			   				   		0
			   				   end), 0) as value_of_new_purchase,
			   ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
			   						and a.disposal_date >= %(from_date)s
			   						and a.disposal_date <= %(to_date)s then
							   case when a.status = "Sold" then
							   		a.gross_purchase_amount
							   else
							   		0
							   end
						   else
								0
						   end), 0) as value_of_sold_asset,
			   ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
			   						and a.disposal_date >= %(from_date)s
			   						and a.disposal_date <= %(to_date)s then
							   case when a.status = "Scrapped" then
							   		a.gross_purchase_amount
							   else
							   		0
							   end
						   else
								0
						   end), 0) as value_of_scrapped_asset,
				ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
			   						and a.disposal_date >= %(from_date)s
			   						and a.disposal_date <= %(to_date)s then
							   case when a.status = "Capitalized" then
							   		a.gross_purchase_amount
							   else
							   		0
							   end
						   else
								0
						   end), 0) as value_of_capitalized_asset
		from `tabAsset` a
		where a.company=%(company)s and a.purchase_date <= %(to_date)s {condition}
		group by a.asset_category
	""",
		condition_values_dict,
		as_dict=1,
	)


def get_assets_for_grouped_by_category_group(filters):

	condition_values_dict, condition, finance_book_filter = get_conditions(filters)
	# nosemgrep
	return frappe.db.sql(
		f"""
		SELECT results.asset_category_group,
			   sum(results.accumulated_depreciation_as_on_from_date) as accumulated_depreciation_as_on_from_date,
			   sum(results.depreciation_eliminated_via_reversal) as depreciation_eliminated_via_reversal,
			   sum(results.depreciation_eliminated_during_the_period) as depreciation_eliminated_during_the_period,
			   sum(results.depreciation_amount_during_the_period) as depreciation_amount_during_the_period
		from (SELECT a.asset_category_group,
				   ifnull(sum(case when gle.posting_date < %(from_date)s and (ifnull(a.disposal_date, 0) = 0 or a.disposal_date >= %(from_date)s) then
								   gle.debit
							  else
								   0
							  end), 0) as accumulated_depreciation_as_on_from_date,
				   ifnull(sum(case when gle.posting_date <= %(to_date)s and ifnull(a.disposal_date, 0) = 0 then
								   gle.credit
							  else
								   0
							  end), 0) as depreciation_eliminated_via_reversal,
				   ifnull(sum(case when ifnull(a.disposal_date, 0) != 0 and a.disposal_date >= %(from_date)s
										and a.disposal_date <= %(to_date)s and gle.posting_date <= a.disposal_date then
								   gle.debit
							  else
								   0
							  end), 0) as depreciation_eliminated_during_the_period,
				   ifnull(sum(case when gle.posting_date >= %(from_date)s and gle.posting_date <= %(to_date)s
										and (ifnull(a.disposal_date, 0) = 0 or gle.posting_date <= a.disposal_date) then
								   gle.debit
							  else
								   0
							  end), 0) as depreciation_amount_during_the_period
			from `tabGL Entry` gle
			join `tabAsset` a on
				gle.against_voucher = a.name
			join `tabAsset Category Account` aca on
				aca.parent = a.asset_category_group and aca.company_name = %(company)s
			join `tabCompany` company on
				company.name = %(company)s
			where
				a.docstatus=1
				and a.company=%(company)s
				and a.purchase_date <= %(to_date)s
				and gle.account = ifnull(aca.depreciation_expense_account, company.depreciation_expense_account)
				{condition} {finance_book_filter}
			group by a.asset_category_group
			union
			SELECT a.asset_category_group,
				   ifnull(sum(case when ifnull(a.disposal_date, 0) != 0 and a.disposal_date < %(from_date)s then
									0
							   else
									a.opening_accumulated_depreciation
							   end), 0) as accumulated_depreciation_as_on_from_date,
				0 as depreciation_eliminated_via_reversal,
				   ifnull(sum(case when a.disposal_date >= %(from_date)s and a.disposal_date <= %(to_date)s then
								   a.opening_accumulated_depreciation
							  else
								   0
							  end), 0) as depreciation_eliminated_during_the_period,
				   0 as depreciation_amount_during_the_period
			from `tabAsset` a
			where a.company=%(company)s and a.purchase_date <= %(to_date)s {condition}
			group by a.asset_category_group) as results
		group by results.asset_category_group
		""",
		condition_values_dict,
		as_dict=1,
	)


def get_assets_for_grouped_by_category(filters):

	condition_values_dict, condition, finance_book_filter = get_conditions(filters)
	# nosemgrep
	return frappe.db.sql(
		f"""
		SELECT results.asset_category,
			   sum(results.accumulated_depreciation_as_on_from_date) as accumulated_depreciation_as_on_from_date,
			   sum(results.depreciation_eliminated_via_reversal) as depreciation_eliminated_via_reversal,
			   sum(results.depreciation_eliminated_during_the_period) as depreciation_eliminated_during_the_period,
			   sum(results.depreciation_amount_during_the_period) as depreciation_amount_during_the_period
		from (SELECT a.asset_category,
				   ifnull(sum(case when gle.posting_date < %(from_date)s and (ifnull(a.disposal_date, 0) = 0 or a.disposal_date >= %(from_date)s) then
								   gle.debit
							  else
								   0
							  end), 0) as accumulated_depreciation_as_on_from_date,
				   ifnull(sum(case when gle.posting_date <= %(to_date)s and ifnull(a.disposal_date, 0) = 0 then
								   gle.credit
							  else
								   0
							  end), 0) as depreciation_eliminated_via_reversal,
				   ifnull(sum(case when ifnull(a.disposal_date, 0) != 0 and a.disposal_date >= %(from_date)s
										and a.disposal_date <= %(to_date)s and gle.posting_date <= a.disposal_date then
								   gle.debit
							  else
								   0
							  end), 0) as depreciation_eliminated_during_the_period,
				   ifnull(sum(case when gle.posting_date >= %(from_date)s and gle.posting_date <= %(to_date)s
										and (ifnull(a.disposal_date, 0) = 0 or gle.posting_date <= a.disposal_date) then
								   gle.debit
							  else
								   0
							  end), 0) as depreciation_amount_during_the_period
			from `tabGL Entry` gle
			join `tabAsset` a on
				gle.against_voucher = a.name
			join `tabAsset Category Account` aca on
				aca.parent = a.asset_category and aca.company_name = %(company)s
			join `tabCompany` company on
				company.name = %(company)s
			where
				a.docstatus=1
				and a.company=%(company)s
				and a.purchase_date <= %(to_date)s
				and gle.account = ifnull(aca.depreciation_expense_account, company.depreciation_expense_account)
				{condition} {finance_book_filter}
			group by a.asset_category
			union
			SELECT a.asset_category,
				   ifnull(sum(case when ifnull(a.disposal_date, 0) != 0 and a.disposal_date < %(from_date)s then
									0
							   else
									a.opening_accumulated_depreciation
							   end), 0) as accumulated_depreciation_as_on_from_date,
				0 as depreciation_eliminated_via_reversal,
				   ifnull(sum(case when a.disposal_date >= %(from_date)s and a.disposal_date <= %(to_date)s then
								   a.opening_accumulated_depreciation
							  else
								   0
							  end), 0) as depreciation_eliminated_during_the_period,
				   0 as depreciation_amount_during_the_period
			from `tabAsset` a
			where a.company=%(company)s and a.purchase_date <= %(to_date)s {condition}
			group by a.asset_category) as results
		group by results.asset_category
		""",
		condition_values_dict,
		as_dict=1,
	)


def get_asset_value_adjustment_map_by_category_group(filters):

	condition_values_dict, condition, _finance_book_filter = get_conditions(filters)

	asset_value_adjustments = frappe.db.sql(
		"""
		SELECT
			a.asset_category_group AS asset_category_group,
			IFNULL(
				SUM(
					CASE
						WHEN gle.posting_date < %(from_date)s
								AND (a.disposal_date IS NULL OR a.disposal_date >= %(from_date)s)
						THEN gle.debit - gle.credit
						ELSE 0
					END
				),
			0) AS value_adjustment_before_from_date,
			IFNULL(
				SUM(
					CASE
						WHEN gle.posting_date <= %(to_date)s
								AND (a.disposal_date IS NULL OR a.disposal_date >= %(to_date)s)
						THEN gle.debit - gle.credit
						ELSE 0
					END
				),
			0) AS value_adjustment_till_to_date

		FROM `tabGL Entry` gle
		JOIN `tabAsset` a ON gle.against_voucher = a.name
		JOIN `tabAsset Category Account` aca
			ON aca.parent = a.asset_category
			AND aca.company_name = %(company)s
		WHERE a.company = %(company)s
			AND a.purchase_date <= %(to_date)s
			AND gle.account = aca.fixed_asset_account
			AND gle.is_opening = 'No' {condition}
		GROUP BY a.asset_category_group
	""".format(condition=condition),
		condition_values_dict,
		as_dict=1,
	)

	category_value_adjustment_map = {}

	for r in asset_value_adjustments:
		category_value_adjustment_map[r["asset_category_group"]] = {
			"adjustment_before_from_date": flt(r.get("value_adjustment_before_from_date", 0)),
			"adjustment_till_to_date": flt(r.get("value_adjustment_till_to_date", 0)),
		}

	return category_value_adjustment_map


def get_asset_value_adjustment_map_by_category(filters):

	condition_values_dict, condition, _finance_book_filter = get_conditions(filters)

	asset_value_adjustments = frappe.db.sql(
		"""
		SELECT
			a.asset_category AS asset_category,
			IFNULL(
				SUM(
					CASE
						WHEN gle.posting_date < %(from_date)s
								AND (a.disposal_date IS NULL OR a.disposal_date >= %(from_date)s)
						THEN gle.debit - gle.credit
						ELSE 0
					END
				),
			0) AS value_adjustment_before_from_date,
			IFNULL(
				SUM(
					CASE
						WHEN gle.posting_date <= %(to_date)s
								AND (a.disposal_date IS NULL OR a.disposal_date >= %(to_date)s)
						THEN gle.debit - gle.credit
						ELSE 0
					END
				),
			0) AS value_adjustment_till_to_date

		FROM `tabGL Entry` gle
		JOIN `tabAsset` a ON gle.against_voucher = a.name
		JOIN `tabAsset Category Account` aca
			ON aca.parent = a.asset_category
			AND aca.company_name = %(company)s
		WHERE a.company = %(company)s
			AND a.purchase_date <= %(to_date)s
			AND gle.account = aca.fixed_asset_account
			AND gle.is_opening = 'No' {condition}
		GROUP BY a.asset_category
	""".format(condition=condition),
		condition_values_dict,
		as_dict=1,
	)

	category_value_adjustment_map = {}

	for r in asset_value_adjustments:
		category_value_adjustment_map[r["asset_category"]] = {
			"adjustment_before_from_date": flt(r.get("value_adjustment_before_from_date", 0)),
			"adjustment_till_to_date": flt(r.get("value_adjustment_till_to_date", 0)),
		}

	return category_value_adjustment_map


def get_group_by_asset_data(filters):
	data = []

	asset_details = get_asset_details_for_grouped_by_category(filters)
	assets = get_assets_for_grouped_by_asset(filters)
	asset_value_adjustment_map = get_asset_value_adjustment_map(filters)

	for asset_detail in asset_details:
		row = frappe._dict()
		row.update(asset_detail)

		row.update(next(asset for asset in assets if asset["asset"] == asset_detail.get("name", "")))
		adjustments = asset_value_adjustment_map.get(
			asset_detail.get("name", ""),
			{
				"adjustment_before_from_date": 0.0,
				"adjustment_till_to_date": 0.0,
			},
		)
		row.adjustment_before_from_date = adjustments["adjustment_before_from_date"]
		row.adjustment_till_to_date = adjustments["adjustment_till_to_date"]
		row.adjustment_during_period = flt(row.adjustment_till_to_date) - flt(row.adjustment_before_from_date)

		row.value_as_on_from_date += row.adjustment_before_from_date

		row.value_as_on_to_date = (
			flt(row.value_as_on_from_date)
			+ flt(row.value_of_new_purchase)
			- flt(row.value_of_sold_asset)
			- flt(row.value_of_scrapped_asset)
			- flt(row.value_of_capitalized_asset)
			+ flt(row.adjustment_during_period)
		)

		row.accumulated_depreciation_as_on_to_date = (
			flt(row.accumulated_depreciation_as_on_from_date)
			+ flt(row.depreciation_amount_during_the_period)
			- flt(row.depreciation_eliminated_during_the_period)
			- flt(row.depreciation_eliminated_via_reversal)
		)

		row.net_asset_value_as_on_from_date = flt(row.value_as_on_from_date) - flt(
			row.accumulated_depreciation_as_on_from_date,
		)

		row.net_asset_value_as_on_to_date = flt(row.value_as_on_to_date) - flt(
			row.accumulated_depreciation_as_on_to_date,
		)

		data.append(row)

	return data


def get_asset_details_for_grouped_by_category(filters):

	condition_values_dict, condition, _finance_book_filter = get_conditions(filters)
	# nosemgrep
	return frappe.db.sql(
		f"""
		SELECT a.name, a.asset_name, a.cost_center, a.asset_category, a.asset_category_group,
			   ifnull(sum(case when a.purchase_date < %(from_date)s then
							   case when ifnull(a.disposal_date, 0) = 0 or a.disposal_date >= %(from_date)s then
									a.gross_purchase_amount
							   else
									0
							   end
						   else
								0
						   end), 0) as value_as_on_from_date,
			   ifnull(sum(case when a.purchase_date >= %(from_date)s then
			   						a.gross_purchase_amount
			   				   else
			   				   		0
			   				   end), 0) as value_of_new_purchase,
			   ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
			   						and a.disposal_date >= %(from_date)s
			   						and a.disposal_date <= %(to_date)s then
							   case when a.status = "Sold" then
							   		a.gross_purchase_amount
							   else
							   		0
							   end
						   else
								0
						   end), 0) as value_of_sold_asset,
			   ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
			   						and a.disposal_date >= %(from_date)s
			   						and a.disposal_date <= %(to_date)s then
							   case when a.status = "Scrapped" then
							   		a.gross_purchase_amount
							   else
							   		0
							   end
						   else
								0
						   end), 0) as value_of_scrapped_asset,
				ifnull(sum(case when ifnull(a.disposal_date, 0) != 0
			   						and a.disposal_date >= %(from_date)s
			   						and a.disposal_date <= %(to_date)s then
							   case when a.status = "Capitalized" then
							   		a.gross_purchase_amount
							   else
							   		0
							   end
						   else
								0
						   end), 0) as value_of_capitalized_asset
		from `tabAsset` a
		where a.company=%(company)s and a.purchase_date <= %(to_date)s {condition}
		group by a.name
	""",
		condition_values_dict,
		as_dict=1,
	)


def get_assets_for_grouped_by_asset(filters):

	condition_values_dict, condition, finance_book_filter = get_conditions(filters)
	# nosemgrep
	return frappe.db.sql(
		f"""
		SELECT results.name as asset,results.status as status,
			   results.total_number_of_depreciations as total_number_of_depreciations,
			   results.useful_life as useful_life,
			   sum(results.accumulated_depreciation_as_on_from_date) as accumulated_depreciation_as_on_from_date,
			   sum(results.depreciation_eliminated_via_reversal) as depreciation_eliminated_via_reversal,
			   sum(results.depreciation_eliminated_during_the_period) as depreciation_eliminated_during_the_period,
			   sum(results.depreciation_amount_during_the_period) as depreciation_amount_during_the_period
		from (SELECT a.name as name,a.status as status,
				   a.total_number_of_depreciations,
				   a.useful_life,
				   ifnull(sum(case when gle.posting_date < %(from_date)s and (ifnull(a.disposal_date, 0) = 0 or a.disposal_date >= %(from_date)s) then
								   gle.debit
							  else
								   0
							  end), 0) as accumulated_depreciation_as_on_from_date,
				   ifnull(sum(case when gle.posting_date <= %(to_date)s and ifnull(a.disposal_date, 0) = 0 then
								   gle.credit
							  else
								   0
							  end), 0) as depreciation_eliminated_via_reversal,
				   ifnull(sum(case when ifnull(a.disposal_date, 0) != 0 and a.disposal_date >= %(from_date)s
										and a.disposal_date <= %(to_date)s and gle.posting_date <= a.disposal_date then
								   gle.debit
							  else
								   0
							  end), 0) as depreciation_eliminated_during_the_period,
				   ifnull(sum(case when gle.posting_date >= %(from_date)s and gle.posting_date <= %(to_date)s
										and (ifnull(a.disposal_date, 0) = 0 or gle.posting_date <= a.disposal_date) then
								   gle.debit
							  else
								   0
							  end), 0) as depreciation_amount_during_the_period
			from `tabGL Entry` gle
			join `tabAsset` a on
				gle.against_voucher = a.name
			join `tabAsset Category Account` aca on
				aca.parent = a.asset_category and aca.company_name = %(company)s
			join `tabCompany` company on
				company.name = %(company)s
			where
				a.docstatus=1
				and a.company=%(company)s
				and a.purchase_date <= %(to_date)s
				and gle.account = ifnull(aca.depreciation_expense_account, company.depreciation_expense_account)
				{finance_book_filter} {condition}
			group by a.name
			union
			SELECT a.name as name, a.status,
				   a.total_number_of_depreciations,
				   a.useful_life,
				   ifnull(sum(case when ifnull(a.disposal_date, 0) != 0 and a.disposal_date < %(from_date)s then
									0
							   else
									a.opening_accumulated_depreciation
							   end), 0) as accumulated_depreciation_as_on_from_date,
				   0 as depreciation_as_on_from_date_credit,
				   ifnull(sum(case when a.disposal_date >= %(from_date)s and a.disposal_date <= %(to_date)s then
								   a.opening_accumulated_depreciation
							  else
								   0
							  end), 0) as depreciation_eliminated_during_the_period,
				   0 as depreciation_amount_during_the_period
			from `tabAsset` a
			where a.company=%(company)s and a.purchase_date <= %(to_date)s {condition}
			group by a.name) as results
		group by results.name
		""",
		condition_values_dict,
		as_dict=1,
	)


def get_asset_value_adjustment_map(filters):

	condition_values_dict, condition, _finance_book_filter = get_conditions(filters)

	asset_with_value_adjustments = frappe.db.sql(
		"""
		SELECT
			a.name AS asset,
			IFNULL(
				SUM(
					CASE
						WHEN gle.posting_date < %(from_date)s
								AND (a.disposal_date IS NULL OR a.disposal_date >= %(from_date)s)
						THEN gle.debit - gle.credit
						ELSE 0
					END
				),
			0) AS value_adjustment_before_from_date,
			IFNULL(
				SUM(
					CASE
						WHEN gle.posting_date <= %(to_date)s
								AND (a.disposal_date IS NULL OR a.disposal_date >= %(to_date)s)
						THEN gle.debit - gle.credit
						ELSE 0
					END
				),
			0) AS value_adjustment_till_to_date

		FROM `tabGL Entry` gle
		JOIN `tabAsset` a ON gle.against_voucher = a.name
		JOIN `tabAsset Category Account` aca
			ON aca.parent = a.asset_category
			AND aca.company_name = %(company)s
		WHERE a.company = %(company)s
			AND a.purchase_date <= %(to_date)s
			AND gle.account = aca.fixed_asset_account
			AND gle.is_opening = 'No' {condition}
		GROUP BY a.name
	""".format(condition=condition),
		condition_values_dict,
		as_dict=1,
	)

	asset_value_adjustment_map = {}

	for r in asset_with_value_adjustments:
		asset_value_adjustment_map[r["asset"]] = {
			"adjustment_before_from_date": flt(r.get("value_adjustment_before_from_date", 0)),
			"adjustment_till_to_date": flt(r.get("value_adjustment_till_to_date", 0)),
		}

	return asset_value_adjustment_map


def get_conditions(filters):
	condition_values_dict = {
			"to_date": filters.to_date,
			"from_date": filters.from_date,
			"company": filters.company,
			"finance_book": filters.get("finance_book"),
	}
	condition = ""

	if filters.get("asset_category_group"):
		condition += " and a.asset_category_group in %(asset_category_group)s"
		condition_values_dict["asset_category_group"] = tuple(filters.get("asset_category_group"))

	if filters.get("asset_category"):
		condition += " and a.asset_category in %(asset_category)s"
		condition_values_dict["asset_category"] = tuple(filters.get("asset_category"))

	finance_book_filter = ""
	if filters.get("finance_book"):
		finance_book_filter += " and ifnull(gle.finance_book, '')=%(finance_book)s"
		condition += " and exists (select 1 from `tabAsset Depreciation Schedule` ads where ads.asset = a.name and ads.finance_book = %(finance_book)s)"

	if filters.get("document_status"):
		if filters.get("document_status") == "Submit":
			document_status = 1
		if filters.get("document_status") == "Draft":
			document_status = 0
		if filters.get("document_status") == "Cancel":
			document_status = 2
		condition += " and a.docstatus = {document_status}".format(document_status=document_status)

	if filters.get("status"):
		condition += " and a.status = %(status)s"
		condition_values_dict["status"] = filters.get("status")

	if filters.get("cost_center"):
		condition += " and a.cost_center = %(cost_center)s"
		condition_values_dict["cost_center"] = filters.get("cost_center")

	if match_conditions := get_report_match_conditions("Asset", alias="a"):
		condition += f" and {match_conditions}"

	return condition_values_dict, condition, finance_book_filter


def get_columns(filters):
	columns = []
	if filters.get("group_by") == "Asset Category Group":
		columns.append(
			{
				"label": _("Asset Categroy Group"),
				"fieldname": "asset_category_group",
				"fieldtype": "Link",
				"options": "Account Group",
				"width": 140,
			},
		)
	elif filters.get("group_by") == "Asset Category":
		columns.append(
			{
				"label": _("Asset Category"),
				"fieldname": "asset_category",
				"fieldtype": "Link",
				"options": "Asset Category",
				"width": 120,
			},
		)
		columns.append(
			{
				"label": _("Asset Categroy Group"),
				"fieldname": "asset_category_group",
				"fieldtype": "Link",
				"options": "Account Group",
				"width": 140,
			},
		)
	elif filters.get("group_by") == "Asset":
		columns.append(
			{
				"label": _("Asset"),
				"fieldname": "asset",
				"fieldtype": "Link",
				"options": "Asset",
				"width": 120,
			},
		)
		columns.append(
			{
				"label": _("Asset Name"),
				"fieldname": "asset_name",
				"fieldtype": "Data",
				"width": 140,
			},
		)
		columns.append(
			{
				"label": _("Status"),
				"fieldname": "status",
				"fieldtype": "Data",
				"width": 140,
			},
		)
		columns.append(
			{
				"label": _("Asset Categroy"),
				"fieldname": "asset_category",
				"fieldtype": "Link",
				"options": "Asset Category",
				"width": 140,
			},
		)
		columns.append(
			{
				"label": _("Asset Categroy Group"),
				"fieldname": "asset_category_group",
				"fieldtype": "Link",
				"options": "Account Group",
				"width": 140,
			},
		)
		columns.append(
			{
				"label": _("Cost Center"),
				"fieldname": "cost_center",
				"fieldtype": "Link",
				"options": "Cost Center",
				"width": 140,
			},
		)
		columns.append(
			{
				"label": _("Total Number Of Depreciations"),
				"fieldname": "total_number_of_depreciations",
				"fieldtype": "Int",
				"width": 140,
			},
		)
		columns.append(
			{
				"label": _("Useful Life (Years)"),
				"fieldname": "useful_life",
				"fieldtype": "Float",
				"width": 140,
			},
		)

	columns += [
		{
			"label": _("Value as on") + " " + formatdate(filters.day_before_from_date),
			"fieldname": "value_as_on_from_date",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("Value of New Purchase"),
			"fieldname": "value_of_new_purchase",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("Value of Sold Asset"),
			"fieldname": "value_of_sold_asset",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("Value of Scrapped Asset"),
			"fieldname": "value_of_scrapped_asset",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("Value of New Capitalized Asset"),
			"fieldname": "value_of_capitalized_asset",
			"fieldtype": "Currency",
			"hidden": 1,
			"width": 140,
		},
		{
			"label": _("Value as on") + " " + formatdate(filters.to_date),
			"fieldname": "value_as_on_to_date",
			"fieldtype": "Currency",
			"width": 140,
		},
		{
			"label": _("Accumulated Depreciation as on") + " " + formatdate(filters.day_before_from_date),
			"fieldname": "accumulated_depreciation_as_on_from_date",
			"fieldtype": "Currency",
			"width": 270,
		},
		{
			"label": _("Depreciation Amount during the period"),
			"fieldname": "depreciation_amount_during_the_period",
			"fieldtype": "Currency",
			"width": 240,
		},
		{
			"label": _("Depreciation Eliminated due to disposal of assets"),
			"fieldname": "depreciation_eliminated_during_the_period",
			"fieldtype": "Currency",
			"width": 300,
		},
		{
			"label": _("Accumulated Depreciation as on") + " " + formatdate(filters.to_date),
			"fieldname": "accumulated_depreciation_as_on_to_date",
			"fieldtype": "Currency",
			"width": 270,
		},
		{
			"label": _("Depreciation eliminated via reversal"),
			"fieldname": "depreciation_eliminated_via_reversal",
			"fieldtype": "Currency",
			"width": 270,
		},
		{
			"label": _("Net Asset value as on") + " " + formatdate(filters.day_before_from_date),
			"fieldname": "net_asset_value_as_on_from_date",
			"fieldtype": "Currency",
			"width": 200,
		},
		{
			"label": _("Net Asset value as on") + " " + formatdate(filters.to_date),
			"fieldname": "net_asset_value_as_on_to_date",
			"fieldtype": "Currency",
			"width": 200,
		},
	]

	return columns
