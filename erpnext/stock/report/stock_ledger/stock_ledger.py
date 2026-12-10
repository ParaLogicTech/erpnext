# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _, scrub
from frappe.desk.query_report import group_report_data
from frappe.desk.reportview import build_match_conditions
from frappe.utils import cint, flt

from erpnext.accounts.party import set_party_name_in_list
from erpnext.permissions import has_valuation_read_permission
from erpnext.stock.report.stock_balance.stock_balance import get_items_for_stock_report
from erpnext.stock.utils import update_included_uom_in_dict_report

# filters that leave out some of an item's entries
partial_entry_filters = ["voucher_no", "batch_no", "packing_slip", "project", "party_type", "party", "serial_no"]
# the fields of the groups that open with a balance
opening_group_fields = {
	"Group by Item": ("item_code",),
	"Group by Item-Warehouse": ("item_code", "warehouse"),
	"Group by Warehouse": ("warehouse",),
}


def execute(filters=None):
	show_amounts = has_valuation_read_permission()

	show_item_name = frappe.defaults.get_global_default("item_naming_by") != "Item Name"

	include_uom = filters.get("include_uom")
	items = get_items_for_stock_report(filters)
	sl_entries = get_stock_ledger_entries(filters, items)
	item_details = get_item_details(items, sl_entries, include_uom)

	# one item's report lists all its stock, even without a balance, as the row above its entries does without grouping
	one_item = bool(items and len(items) == 1)
	show_without_entries = filters.get("show_items_without_entries") or one_item
	opening_items = get_opening_items(filters, items, sl_entries, show_without_entries)
	opening_entries = get_opening_entries(filters, opening_items)
	warehouse_balances = get_warehouse_balances(opening_items, opening_entries, sl_entries)
	running_balance_items = get_running_balance_items(filters, warehouse_balances)

	# items without entries in the period aren't in the item details yet
	items_without_details = list({item_code for item_code, _warehouse in opening_entries} - set(item_details))
	if items_without_details:
		item_details.update(get_item_details(items_without_details, include_uom=include_uom))

	openings = get_openings(filters, opening_entries, warehouse_balances)
	for opening in openings.values():
		set_opening_details(opening, item_details.get(opening.item_code), filters, show_amounts, show_item_name)

	data = []
	conversion_factors = []
	for sle in sl_entries:
		if sle.item_code in running_balance_items:
			set_running_balance(sle, warehouse_balances[sle.item_code])

		item_detail = item_details[sle.item_code]
		alt_uom_size = get_alt_uom_size(item_detail, filters)

		row = frappe._dict({
			"date": sle.date,
			"item_code": sle.item_code,
			**get_item_fields(item_detail, filters, show_item_name),
			"warehouse": sle.warehouse,
			"party_type": sle.party_type,
			"party": sle.party,
			"actual_qty": sle.actual_qty * alt_uom_size,
			"qty_after_transaction": sle.qty_after_transaction * alt_uom_size,
			"batch_qty_after_transaction": sle.batch_qty_after_transaction * alt_uom_size,
			"packed_qty_after_transaction": sle.packed_qty_after_transaction * alt_uom_size,
			"voucher_type": sle.voucher_type,
			"voucher_no": sle.voucher_no,
			"batch_no": sle.batch_no,
			"serial_no": sle.serial_no,
			"packing_slip": sle.packing_slip,
			"project": sle.project,
			"company": sle.company,
		})

		if row.get("packing_slip"):
			filters.has_packing_slip = True
		if row.get("serial_no"):
			filters.has_serial_no = True

		if show_amounts:
			row.update({
				"valuation_rate": sle.valuation_rate / alt_uom_size,
				"batch_valuation_rate": sle.batch_valuation_rate / alt_uom_size,
				"stock_value": sle.stock_value,
				"batch_stock_value": sle.batch_stock_value,
				"stock_value_difference": sle.stock_value_difference,
			})

			if sle.actual_qty:
				if sle.actual_qty > 0:
					row["transaction_rate"] = sle.incoming_rate
				else:
					row["transaction_rate"] = sle.stock_value_difference / sle.actual_qty
				row["transaction_rate"] /= alt_uom_size

		data.append(row)

		if include_uom:
			conversion_factors.append(flt(item_detail.conversion_factor) * alt_uom_size)

	columns = get_columns(filters, item_details, show_amounts, show_item_name)
	update_included_uom_in_dict_report(columns, data, include_uom, conversion_factors)

	# grouped, the openings go in the group headers
	if openings.get(()):
		openings[()]._bold = True
		data.insert(0, openings[()])

	if show_without_entries:
		data += get_rows_without_entries(filters, data, openings, include_without_balance=one_item)

	set_party_name_in_list(data)

	data = get_grouped_data(filters, data, openings)

	skip_total_row = False if filters.get("voucher_no") else True

	return columns, data, None, None, None, skip_total_row


def get_columns(filters, item_details, show_amounts=True, show_item_name=True):
	columns = [
		{"label": _("Date"), "fieldname": "date", "fieldtype": "Datetime", "width": 95},
		{"label": _("Voucher Type"), "fieldname": "voucher_type", "width": 110},
		{"label": _("Voucher #"), "fieldname": "voucher_no", "fieldtype": "Dynamic Link", "options": "voucher_type", "width": 100},
		{"label": _("Item Code"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item", "width": 100 if show_item_name else 150, "hide_if_filtered": 1},
		{"label": _("Item Name"), "fieldname": "item_name", "fieldtype": "Data", "width": 150, "hide_if_filtered": 1},
		{"label": _("Warehouse"), "fieldname": "warehouse", "fieldtype": "Link", "options": "Warehouse", "width": 100, "hide_if_filtered": 1},
		{"label": _("UOM"), "fieldname": "uom", "fieldtype": "Link", "options": "UOM", "width": 50},
		{"label": _("Qty"), "fieldname": "actual_qty", "fieldtype": "Float", "width": 60, "convertible": "qty"},
		{"label": _("Balance Qty"), "fieldname": "qty_after_transaction", "fieldtype": "Float", "width": 90, "convertible": "qty"},
		{"label": _("Batch"), "fieldname": "batch_no", "fieldtype": "Link", "options": "Batch", "width": 100, "is_batch": 1},
		{"label": _("Batch Qty"), "fieldname": "batch_qty_after_transaction", "fieldtype": "Float", "width": 90, "convertible": "qty", "is_batch": 1},
		{"label": _("Package"), "fieldname": "packing_slip", "fieldtype": "Link", "options": "Packing Slip", "width": 95, "is_packing_slip": 1},
		# {"label": _("Packed Qty"), "fieldname": "packed_qty_after_transaction", "fieldtype": "Float", "width": 90, "convertible": "qty", "is_packing_slip": 1},
	]

	if show_amounts:
		columns += [
			{"label": _("In/Out Rate"), "fieldname": "transaction_rate", "fieldtype": "Currency", "width": 100,
				"options": "Company:company:default_currency", "convertible": "rate"},
			{"label": _("In/Out Amount"), "fieldname": "stock_value_difference", "fieldtype": "Currency", "width": 100,
				"options": "Company:company:default_currency"},
			{"label": _("Valuation Rate"), "fieldname": "valuation_rate", "fieldtype": "Currency", "width": 100,
				"options": "Company:company:default_currency", "convertible": "rate"},
			{"label": _("Batch Valuation Rate"), "fieldname": "batch_valuation_rate", "fieldtype": "Currency", "width": 100,
				"options": "Company:company:default_currency", "convertible": "rate", "is_batch": 1},
			{"label": _("Balance Value"), "fieldname": "stock_value", "fieldtype": "Currency", "width": 110,
				"options": "Company:company:default_currency"},
			{"label": _("Batch Value"), "fieldname": "batch_stock_value", "fieldtype": "Currency", "width": 110,
				"options": "Company:company:default_currency", "is_batch": 1},
		]

	columns += [
		{"label": _("Party Type"), "fieldname": "party_type", "fieldtype": "Data", "width": 70, "hide_if_filtered": 1},
		{"label": _("Party"), "fieldname": "party", "fieldtype": "Dynamic Link", "options": "party_type", "width": 150, "hide_if_filtered": 1},
		{"label": _("Serial #"), "fieldname": "serial_no", "fieldtype": "Link", "options": "Serial No", "width": 100, "is_serial_no": 1},
		{"label": _("Project"), "fieldname": "project", "fieldtype": "Link", "options": "Project", "width": 100, "hide_if_filtered": 1},
		{"label": _("Item Group"), "fieldname": "item_group", "fieldtype": "Link", "options": "Item Group", "width": 100, "hide_if_filtered": 1, "filter_fieldname": "item_code"},
		{"label": _("Brand"), "fieldname": "brand", "fieldtype": "Link", "options": "Brand", "width": 100, "hide_if_filtered": 1, "filter_fieldname": "item_code"},
		{"label": _("Company"), "fieldname": "company", "fieldtype": "Link", "options": "Company", "width": 110},
	]

	has_batch_no = any([d.has_batch_no for d in item_details.values()])
	if not has_batch_no:
		columns = [c for c in columns if not c.get("is_batch")]

	if not filters.has_packing_slip:
		columns = [c for c in columns if not c.get("is_packing_slip")]

	if not filters.has_serial_no:
		columns = [c for c in columns if not c.get("is_serial_no")]

	if not show_item_name:
		columns = [c for c in columns if c.get("fieldname") != "item_name"]

	return columns


def get_alt_uom_size(item_detail, filters):
	return item_detail.alt_uom_size if filters.qty_field == "Contents Qty" and item_detail.alt_uom else 1.0


def get_item_fields(item_detail, filters, show_item_name):
	return {
		"item_name": item_detail.item_name,
		"disable_item_formatter": cint(show_item_name),
		"item_group": item_detail.item_group,
		"brand": item_detail.brand,
		"description": item_detail.description,
		"uom": item_detail.alt_uom or item_detail.stock_uom if filters.qty_field == "Contents Qty" else item_detail.stock_uom,
	}


def set_opening_details(row, item_detail, filters, show_amounts, show_item_name):
	"""Adds the item's details to an opening, applies Contents Qty and Include UOM,
	and leaves out its amounts without the valuation role"""
	item_detail = item_detail or frappe._dict()
	row.update(get_item_fields(item_detail, filters, show_item_name))

	alt_uom_size = get_alt_uom_size(item_detail, filters)
	row.qty_after_transaction *= alt_uom_size
	row.valuation_rate /= alt_uom_size

	conversion_factor = flt(item_detail.conversion_factor) * alt_uom_size
	if filters.include_uom and conversion_factor:
		row.qty_after_transaction_alt = row.qty_after_transaction / conversion_factor
		row.valuation_rate_alt = row.valuation_rate * conversion_factor

	if not show_amounts:
		for f in ("stock_value", "valuation_rate", "valuation_rate_alt"):
			row.pop(f, None)


def get_stock_ledger_entries(filters, items):
	# an item filter that no item matches
	if items is not None and not items:
		return []

	item_conditions_sql = ""
	if items:
		item_conditions_sql = "and item_code in ({})"\
			.format(", ".join([frappe.db.escape(i) for i in items]))

	return frappe.db.sql("""select concat_ws(" ", posting_date, posting_time) as date,
			item_code, warehouse, actual_qty, qty_after_transaction, incoming_rate, valuation_rate,
			stock_value, voucher_type, voucher_no, batch_no, serial_no, company, project, stock_value_difference,
			party_type, party,
			batch_qty_after_transaction, batch_stock_value, batch_valuation_rate,
			packing_slip, packed_qty_after_transaction
		from `tabStock Ledger Entry`
		where posting_date between %(from_date)s and %(to_date)s
			{sle_conditions}
			{item_conditions_sql}
			order by posting_date asc, posting_time asc, creation asc"""
		.format(
			sle_conditions=get_sle_conditions(filters),
			item_conditions_sql=item_conditions_sql,
		), filters, as_dict=1)


def get_item_details(items, sl_entries=None, include_uom=None):
	item_details = {}
	if not items and sl_entries:
		items = list(set([d.item_code for d in sl_entries]))

	if not items:
		return item_details

	cf_field = cf_join = ""
	if include_uom:
		cf_field = ", ucd.conversion_factor"
		cf_join = "left join `tabUOM Conversion Detail` ucd on ucd.parent=item.name and ucd.uom=%s" \
			% frappe.db.escape(include_uom)

	res = frappe.db.sql("""
		select
			item.name, item.item_name, item.description, item.item_group, item.brand,
			item.stock_uom, item.alt_uom, item.alt_uom_size, item.has_batch_no {cf_field}
		from
			`tabItem` item
			{cf_join}
		where
			item.name in ({item_codes})
	""".format(cf_field=cf_field, cf_join=cf_join, item_codes=",".join(["%s"] * len(items))), items, as_dict=1)

	for item in res:
		item_details.setdefault(item.name, item)

	return item_details


def get_sle_conditions(filters):
	conditions = []

	if filters.get("company"):
		conditions.append("company = %(company)s")

	if filters.get("warehouse"):
		warehouse_condition = get_warehouse_condition(filters.get("warehouse"))
		if warehouse_condition:
			conditions.append(warehouse_condition)
	if filters.get("voucher_no"):
		conditions.append("voucher_no=%(voucher_no)s")
	if filters.get("batch_no"):
		conditions.append("batch_no=%(batch_no)s")
	if filters.get("packing_slip"):
		conditions.append("(packing_slip=%(packing_slip)s or (voucher_type='Packing Slip' and voucher_no=%(packing_slip)s))")
	if filters.get("project"):
		conditions.append("project=%(project)s")
	if filters.get("party_type"):
		conditions.append("party_type=%(party_type)s")
	if filters.get("party"):
		conditions.append("party=%(party)s")

	if filters.get("serial_no"):
		conditions.append("""exists(select sr.name from `tabStock Ledger Entry Serial No` sr
			where sr.parent = `tabStock Ledger Entry`.name and sr.serial_no = %(serial_no)s)""")

	match_conditions = build_match_conditions("Stock Ledger Entry")
	if match_conditions:
		conditions.append(match_conditions)

	return "and {}".format(" and ".join(conditions)) if conditions else ""


def get_opening_items(filters, items, sl_entries, show_without_entries):
	"""The items whose openings the report shows, in the row above the entries or in group headers,
	or None for every item with entries before From Date"""
	# with entries left out in between, an opening and the balances after it wouldn't add up,
	# and neither would running totals
	if any(filters.get(f) for f in partial_entry_filters):
		return set()

	group_by = filters.get("group_by")
	if group_by in ("Group by Item", "Group by Item-Warehouse"):
		if show_without_entries:
			return set(items) if items is not None else None

		return {sle.item_code for sle in sl_entries}

	# a single item's list, or its warehouses (a template's variants are several items)
	if group_by in (None, "", "Group by Warehouse") and items and len(items) == 1:
		return set(items)

	return set()


def get_opening_entries(filters, items):
	"""The last entry before From Date of each item in each warehouse, by (item_code, warehouse).
	items None is every item"""
	if (items is not None and not items) or not filters.get("from_date"):
		return {}

	conditions = []
	if items is not None:
		conditions.append("item_code in %(items)s")
	if filters.get("company"):
		conditions.append("company = %(company)s")
	if filters.get("warehouse"):
		warehouse_condition = get_warehouse_condition(filters.get("warehouse"))
		if warehouse_condition:
			conditions.append(warehouse_condition)

	# the warehouses the user may see, as for the report's rows
	match_conditions = build_match_conditions("Stock Ledger Entry")
	if match_conditions:
		conditions.append(match_conditions)

	conditions_sql = "".join(" and " + c for c in conditions)
	entries = frappe.db.sql(f"""
		select item_code, warehouse, qty_after_transaction, stock_value, valuation_rate,
			posting_date, posting_time, creation
		from (
			select item_code, warehouse, qty_after_transaction, stock_value, valuation_rate,
				posting_date, posting_time, creation,
				row_number() over (partition by item_code, warehouse
					order by posting_date desc, posting_time desc, creation desc) as entry_rank
			from `tabStock Ledger Entry`
			where posting_date < %(from_date)s
				and ifnull(is_cancelled, 'No') = 'No' and is_processed = 1 {conditions_sql}
		) last_entries
		where entry_rank = 1
	""", {"items": list(items or []), "from_date": filters.from_date, "company": filters.get("company")}, as_dict=1)

	return {(d.item_code, d.warehouse): d for d in entries}


def get_warehouse_balances(items, opening_entries, sl_entries):
	"""Each item's opening (qty, value) in each warehouse it has entries in, by item and warehouse.
	items None is every item"""
	balances = {item_code: {} for item_code in items or []}
	for (item_code, warehouse), entry in opening_entries.items():
		balances.setdefault(item_code, {})[warehouse] = (flt(entry.qty_after_transaction), flt(entry.stock_value))

	for sle in sl_entries:
		if items is None or sle.item_code in items:
			balances.setdefault(sle.item_code, {}).setdefault(sle.warehouse, (0, 0))

	return balances


def get_running_balance_items(filters, warehouse_balances):
	"""The items whose balance columns show the total of their warehouses instead of each entry's own warehouse"""
	# only where the rows of an item are listed together: one item, or a group by item
	if filters.get("group_by") not in (None, "", "Group by Item"):
		return set()

	return {item_code for item_code, balances in warehouse_balances.items() if len(balances) > 1}


def get_openings(filters, opening_entries, warehouse_balances):
	"""Opening rows by the values of the group they head: (item_code,), (item_code, warehouse) or (warehouse,),
	or () for the row above the entries without grouping"""
	group_by = filters.get("group_by")
	openings = {}
	for item_code, balances in warehouse_balances.items():
		if group_by in ("Group by Item-Warehouse", "Group by Warehouse"):
			for warehouse in balances:
				key = (item_code, warehouse) if group_by == "Group by Item-Warehouse" else (warehouse,)
				openings[key] = get_opening_row(item_code, [warehouse], opening_entries)

		# an item's rows show the total of its warehouses (see get_running_balance_items), as its opening does
		else:
			key = (item_code,) if group_by else ()
			openings[key] = get_opening_row(item_code, list(balances), opening_entries)

	return openings


def get_rows_without_entries(filters, data, openings, include_without_balance=False):
	"""Placeholder rows for groups of stock without entries in the period, so that grouping lists them with only
	their opening. Only stock with a balance, unless include_without_balance"""
	fields = opening_group_fields.get(filters.get("group_by"))
	if not fields:
		return []

	groups_with_entries = {tuple(d.get(f) for f in fields) for d in data}

	rows = []
	for key, opening in sorted(openings.items()):
		if key in groups_with_entries:
			continue

		if not include_without_balance and not has_balance(opening):
			continue

		rows.append(frappe._dict({
			**dict(zip(fields, key, strict=True)),
			"item_code": opening.item_code,
			"item_name": opening.item_name,
			"_without_entries": 1,
		}))

	return rows


def has_balance(opening):
	return bool(flt(opening.qty_after_transaction, frappe.get_precision("Stock Ledger Entry", "qty_after_transaction")))


def get_opening_row(item_code, warehouses, opening_entries):
	last_entries = [opening_entries[item_code, w] for w in warehouses if (item_code, w) in opening_entries]
	row = frappe._dict({
		"item_code": item_code,
		"warehouse": warehouses[0] if len(warehouses) == 1 else None,
		"voucher_type": _("Opening"),
		"qty_after_transaction": sum(flt(d.qty_after_transaction) for d in last_entries),
		"stock_value": sum(flt(d.stock_value) for d in last_entries),
	})

	if row.qty_after_transaction:
		row.valuation_rate = row.stock_value / row.qty_after_transaction
	elif last_entries:
		# without stock, the rate stays that of the latest entry, as in a warehouse's own ledger
		latest_entry = max(last_entries, key=lambda d: (d.posting_date, d.posting_time, d.creation))
		row.valuation_rate = flt(latest_entry.valuation_rate)
	else:
		row.valuation_rate = 0

	return row


def set_running_balance(sle, warehouse_balances):
	warehouse_balances[sle.warehouse] = (flt(sle.qty_after_transaction), flt(sle.stock_value))

	sle.qty_after_transaction = sum(qty for qty, _value in warehouse_balances.values())
	sle.stock_value = sum(value for _qty, value in warehouse_balances.values())
	# without stock, the rate stays the entry's own, as in its warehouse's ledger
	if sle.qty_after_transaction:
		sle.valuation_rate = sle.stock_value / sle.qty_after_transaction


def get_grouped_data(filters, data, openings):
	if not filters.get("group_by"):
		return data

	group_by = []
	group_by_label = filters.group_by.replace("Group by ", "")
	if group_by_label == "Item-Warehouse":
		group_by += ["item_code", "warehouse"]
	elif group_by_label == "Item":
		group_by.append("item_code")
	elif group_by_label == "Party":
		group_by += ["party", "party_type"]
	elif group_by_label == "Voucher":
		group_by.append(("voucher_no", "voucher_type"))
	else:
		group_by.append(scrub(group_by_label))

	def postprocess_group(group_object, grouped_by):
		if group_by_label in ["Item-Warehouse", "Party"] and len(grouped_by) < 2:
			return

		group_header = openings.get(tuple(grouped_by.values())) or frappe._dict()

		if "item_code" in grouped_by:
			group_object.item_name = group_object.rows[0].get("item_name")

		if "party" in grouped_by:
			group_object.party_name = group_object.rows[0].get("party_name")

		# placeholders of stock without entries only make the group
		group_object.rows = [d for d in group_object.rows if not d.get("_without_entries")]

		for f, g in grouped_by.items():
			group_header[f] = g

		group_header._bold = True
		group_header._isGroupTotal = True
		group_object.rows.insert(0, group_header)

	return group_report_data(data, group_by, postprocess_group=postprocess_group)


def get_warehouse_condition(warehouse):
	warehouse_details = frappe.db.get_value("Warehouse", warehouse, ["lft", "rgt"], as_dict=1)
	if warehouse_details:
		return " exists (select name from `tabWarehouse` wh \
			where wh.lft >= %s and wh.rgt <= %s and warehouse = wh.name)" % (warehouse_details.lft,
			warehouse_details.rgt)

	return ""


def get_item_group_condition(item_group):
	item_group_details = frappe.db.get_value("Item Group", item_group, ["lft", "rgt"], as_dict=1)
	if item_group_details:
		return "item.item_group in (select ig.name from `tabItem Group` ig \
			where ig.lft >= %s and ig.rgt <= %s and item.item_group = ig.name)" % (item_group_details.lft,
			item_group_details.rgt)

	return ""
