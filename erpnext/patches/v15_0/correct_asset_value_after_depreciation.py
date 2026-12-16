import frappe
from frappe.utils import cint, flt


def execute():
	"""Assets saved with an existing Manual schedule (amended, imported) kept a wrong value after depreciation"""
	assets = frappe.get_all("Asset", filters={
		"docstatus": 1,
		"calculate_depreciation": 1,
		"status": ("in", ["Submitted", "Partially Depreciated", "Fully Depreciated"]),
	}, pluck="name")

	# Value adjustments change the value outside the schedule
	adjusted = set(frappe.get_all("Asset Value Adjustment", filters={"docstatus": 1}, pluck="asset"))

	for name in assets:
		if name in adjusted:
			continue

		asset = frappe.get_doc("Asset", name)
		changed = False
		for book in asset.finance_books:
			precision = book.precision("value_after_depreciation")
			posted = sum(flt(d.depreciation_amount) for d in asset.schedules
				if d.journal_entry and (cint(d.finance_book_id) or 1) == book.idx)
			value = flt(flt(asset.gross_purchase_amount) - flt(asset.opening_accumulated_depreciation) - posted, precision)

			if value != flt(book.value_after_depreciation, precision):
				book.value_after_depreciation = value
				book.db_update()
				changed = True

		if changed:
			asset.set_status()
