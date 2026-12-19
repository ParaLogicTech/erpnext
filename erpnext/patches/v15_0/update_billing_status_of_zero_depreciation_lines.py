import frappe

from erpnext.stock.doctype.delivery_note.delivery_note import (
	update_directly_billed_qty_for_dn,
	update_indirectly_billed_qty_for_dn_against_so,
)


def execute():
	# Lines billed to the insurance company with no depreciation or underinsurance left for the customer now count as
	# billed without the customer's invoice
	data = get_unbilled_zero_depreciation_lines()

	delivery_notes = set(data.delivery_notes)
	for sales_order_item in data.sales_order_items:
		delivery_notes.update(update_indirectly_billed_qty_for_dn_against_so(sales_order_item, update_modified=False))
	for delivery_note, delivery_note_item in data.delivery_note_items:
		update_directly_billed_qty_for_dn(delivery_note, delivery_note_item, update_modified=False)

	for name in delivery_notes:
		doc = frappe.get_doc("Delivery Note", name)
		doc.set_billing_status(update=True, update_modified=False)
		doc.set_proforma_status(update=True, update_modified=False)
		doc.set_status(update=True, update_modified=False)
		doc.clear_cache()

	for name in data.sales_orders:
		doc = frappe.get_doc("Sales Order", name)
		doc.set_billing_status(update=True, update_modified=False)
		doc.set_proforma_status(update=True, update_modified=False)
		doc.set_status(update=True, update_modified=False)
		doc.clear_cache()

	projects = data.projects | set(frappe.get_all("Sales Order", {
		"name": ["in", list(data.sales_orders)], "project": ["is", "set"],
	}, pluck="project")) | set(frappe.get_all("Delivery Note", {
		"name": ["in", list(delivery_notes)], "project": ["is", "set"],
	}, pluck="project"))

	for name in projects:
		doc = frappe.get_doc("Project", name)
		doc.set_billing_and_delivery_status(update=True, update_modified=False)
		doc.set_sales_amount(update=True, update_modified=False)
		doc.set_gross_margin(update=True, update_modified=False)

		# A status change runs other apps' hooks, which may refuse it: leave that project's status as it was
		frappe.db.savepoint("project_status")
		try:
			doc.set_status(update=True, update_modified=False)
		except Exception:
			frappe.db.rollback(save_point="project_status")
			print(f"Project {name}: status not updated")

		doc.clear_cache()


def get_unbilled_zero_depreciation_lines():
	lines = frappe.db.sql("""
		select i.sales_order, i.sales_order_item, i.delivery_note, i.delivery_note_item, i.project,
			so.billing_status as so_billing_status, dn.billing_status as dn_billing_status,
			prj.billing_status as project_billing_status,
			exists(select dn_i.name
				from `tabDelivery Note Item` dn_i
				inner join `tabDelivery Note` dn_p on dn_p.name = dn_i.parent
				where dn_p.docstatus = 1 and dn_p.billing_status = 'To Bill' and dn_i.sales_order_item = i.sales_order_item
			) as has_unbilled_delivery
		from `tabSales Invoice Item` i
		inner join `tabSales Invoice` p on p.name = i.parent
		left join `tabSales Order` so on so.name = i.sales_order
		left join `tabDelivery Note` dn on dn.name = i.delivery_note
		left join `tabProject` prj on prj.name = i.project
		where p.docstatus = 1
			and p.depreciation_type = 'After Depreciation Amount'
			and i.ignore_depreciation = 0
			and i.depreciation_percentage = 0
			and i.underinsurance_percentage = 0
	""", as_dict=1)

	out = frappe._dict({
		"sales_orders": set(),
		"sales_order_items": set(),
		"delivery_notes": set(),
		"delivery_note_items": set(),
		"projects": set(),
	})

	for d in lines:
		if d.delivery_note_item:
			if d.dn_billing_status == "To Bill":
				out.delivery_notes.add(d.delivery_note)
				out.delivery_note_items.add((d.delivery_note, d.delivery_note_item))
		elif d.sales_order_item and (d.so_billing_status == "To Bill" or d.has_unbilled_delivery):
			# Billing an order directly also bills its deliveries
			out.sales_order_items.add(d.sales_order_item)

		if d.sales_order_item and d.so_billing_status == "To Bill":
			out.sales_orders.add(d.sales_order)

		if d.project and d.project_billing_status in ("Not Billed", "Partly Billed"):
			out.projects.add(d.project)

	return out
