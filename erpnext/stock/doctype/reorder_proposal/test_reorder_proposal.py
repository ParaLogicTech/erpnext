# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from erpnext.stock.doctype.batch.test_batch import make_batch_with_stock
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return
from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.item_reorder_plan.reorder_planning import calculate_area
from erpnext.stock.doctype.item_reorder_plan.test_reorder_planning import (
	AREA,
	FAST_ITEM,
	OUTSIDE_WAREHOUSE,
	SLOW_ITEM,
	WAREHOUSE,
	clear_reorder_caches,
	make_reorder_setup,
)
from erpnext.stock.doctype.reorder_proposal.reorder_proposal import (
	get_available_in_other_areas,
	get_item_details_for_form,
	get_order_qty,
)
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.report.item_reorder_status.test_item_reorder_status import make_report_data
from erpnext.stock.utils import get_bin


class TestReorderProposal(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_reorder_setup()

	def setUp(self):
		frappe.db.savepoint("before_test_reorder_proposal")
		self.addCleanup(frappe.db.rollback, save_point="before_test_reorder_proposal")
		clear_reorder_caches()
		# Fast: 3 in stock, reorder level 4, max level 8. Slow and New have nothing to order.
		make_report_data()

	def test_get_items(self):
		proposal = make_proposal(get_items=False)
		proposal.append("items", {})
		proposal.get_items()
		self.assertEqual([(d.idx, d.item_code) for d in proposal.items], [(1, FAST_ITEM)])

		row = proposal.items[0]
		self.assertEqual((row.movement_class, row.reorder_status, row.projected_qty, row.reorder_level, row.max_level),
			("Fast", "Low Stock", 3, 4, 8))
		self.assertEqual((row.suggested_qty, row.qty, row.stock_qty, row.uom, row.lead_time_days), (5, 5, 5, "Nos", 30))
		# Cost at the receiving warehouse
		self.assertEqual((row.rate, row.amount, proposal.total_value), (10, 50, 50))
		self.assertTrue(row.item_reorder_plan)

	def test_items_filter(self):
		# A parent group includes its children
		proposal = make_proposal(get_items=False)
		proposal.item_group = "All Item Groups"
		proposal.get_items()
		self.assertEqual([d.item_code for d in proposal.items], [FAST_ITEM])

		proposal = make_proposal(get_items=False)
		proposal.brand = "_Test Brand"
		proposal.get_items()
		self.assertEqual(proposal.items, [])

	def test_order_qty(self):
		item = frappe.get_doc("Item", FAST_ITEM)
		item.append("uom_conversion_graph", {"from_uom": "Box", "from_qty": 1, "to_uom": "Nos", "to_qty": 4})
		item.purchase_uom = "Box"
		item.save()
		frappe.db.set_value("UOM", "Box", "must_be_whole_number", 1)

		# 5 to order: 2 boxes of 4
		row = make_proposal().items[0]
		self.assertEqual((row.uom, row.conversion_factor, row.qty, row.stock_qty, row.rate), ("Box", 4, 2, 8, 40))

		# At least the minimum order qty, in stock UOM: 10 is 3 boxes
		item.db_set("min_order_qty", 10)
		frappe.clear_document_cache("Item", FAST_ITEM)
		self.addCleanup(frappe.clear_document_cache, "Item", FAST_ITEM)
		row = make_proposal().items[0]
		self.assertEqual(row.qty, 3)

		# A transfer is in the stock UOM
		details = get_item_details_for_form(make_proposal(get_items=False).as_dict(), FAST_ITEM, "Material Transfer")
		self.assertEqual((details.uom, details.qty), ("Nos", 10))

		# Where the UOM allows fractions: a pack smaller than a unit is still ordered whole, a bigger one isn't
		frappe.db.set_value("UOM", "Box", "must_be_whole_number", 0)
		self.assertEqual(get_order_qty(frappe._dict(suggested_qty=0.6, conversion_factor=0.5, uom="Box")), 2)
		self.assertEqual(get_order_qty(frappe._dict(suggested_qty=5, conversion_factor=4, uom="Box")), 1.25)

	def test_qty_rounding_to_zero(self):
		# A qty rounding to 0 makes no Material Request line
		frappe.db.set_value("UOM", "Nos", "must_be_whole_number", 0)
		proposal = make_proposal()
		proposal.append("items", {"item_code": SLOW_ITEM, "qty": 0.0002})
		proposal.insert()
		self.assertEqual(proposal.items[-1].qty, 0)

		proposal.submit()
		request = frappe.get_doc("Material Request", {"reorder_proposal": proposal.name})
		self.assertEqual([d.item_code for d in request.items], [FAST_ITEM])

	def test_title(self):
		proposal = make_proposal(get_items=False)
		proposal.append("items", {"item_code": FAST_ITEM, "qty": 1})
		proposal.insert()
		self.assertEqual(proposal.title, AREA)

		proposal.movement_class = "Fast"
		proposal.brand = "_Test Brand"
		proposal.save()
		self.assertEqual(proposal.title, f"{AREA}: Fast, _Test Brand")

	def test_one_draft_per_area(self):
		first = make_proposal()
		first.insert()

		second = make_proposal()
		second.movement_class = "Fast"
		self.assertRaisesRegex(frappe.ValidationError, "is already the draft proposal", second.insert)

		# Once submitted, the next one can start
		first.submit()
		second = make_proposal(get_items=False)
		second.append("items", {"item_code": SLOW_ITEM, "qty": 1})
		second.insert()

	def test_refresh(self):
		proposal = make_proposal()
		proposal.append("items", {"item_code": SLOW_ITEM, "qty": 2})
		proposal.insert()
		fast = proposal.items[0]
		self.assertEqual((fast.qty, fast.proposed_qty), (5, 5))

		# Stock falls further: the untouched row gets the new qty, the row added by hand stays
		make_stock_entry(item_code=FAST_ITEM, source=WAREHOUSE, qty=1)
		proposal.get_items()
		self.assertEqual([(d.item_code, d.qty) for d in proposal.items], [(FAST_ITEM, 6), (SLOW_ITEM, 2)])

		# The buyer's qty is kept, with fresh numbers beside it
		proposal.items[0].qty = 4
		make_stock_entry(item_code=FAST_ITEM, target=WAREHOUSE, qty=1, rate=10)
		proposal.get_items()
		self.assertEqual((proposal.items[0].qty, proposal.items[0].suggested_qty), (4, 5))

		# No longer below its reorder level: an untouched row goes, a changed one stays
		proposal.items[0].qty = proposal.items[0].proposed_qty
		make_stock_entry(item_code=FAST_ITEM, target=WAREHOUSE, qty=10, rate=10)
		frappe.clear_messages()
		proposal.get_items()
		self.assertEqual([d.item_code for d in proposal.items], [SLOW_ITEM])
		self.assertIn("1 removed", str(frappe.message_log))

		make_stock_entry(item_code=FAST_ITEM, source=WAREHOUSE, qty=10)
		proposal.get_items()
		self.assertEqual([(d.idx, d.item_code) for d in proposal.items], [(1, SLOW_ITEM), (2, FAST_ITEM)])

	def test_refresh_fractional_qty(self):
		item = frappe.get_doc("Item", FAST_ITEM)
		item.append("uom_conversion_graph", {"from_uom": "Box", "from_qty": 1, "to_uom": "Nos", "to_qty": 3})
		item.purchase_uom = "Box"
		item.save()
		frappe.db.set_value("UOM", "Box", "must_be_whole_number", 0)

		# 5 to order is 1.667 boxes, then 7 is 2.333: neither rounding is the buyer's change
		for qty, refreshed_qty in ((1.667, 2.333), (2, 2.333), (1, 1), (3, 3)):
			proposal = make_proposal()
			self.assertEqual(proposal.items[0].qty, 1.667)
			proposal.items[0].qty = qty
			make_stock_entry(item_code=FAST_ITEM, source=WAREHOUSE, qty=2)
			proposal.get_items()
			self.assertEqual(proposal.items[0].qty, refreshed_qty)
			make_stock_entry(item_code=FAST_ITEM, target=WAREHOUSE, qty=2, rate=10)

	def test_onload(self):
		proposal = make_proposal()
		proposal.insert()
		row = proposal.items[0]
		self.assertEqual((row.projected_qty, row.rate, proposal.total_value), (3, 10, 50))

		# Live values, the buyer's qty kept
		make_stock_entry(item_code=FAST_ITEM, target=WAREHOUSE, qty=1, rate=20)
		loaded = frappe.get_doc("Reorder Proposal", proposal.name)
		loaded.run_method("onload")
		row = loaded.items[0]
		self.assertEqual((row.projected_qty, row.qty, row.rate, loaded.total_value), (4, 5, 12.5, 62.5))
		self.assertEqual(frappe.db.get_value("Reorder Proposal Item", row.name, "projected_qty"), 3)

	def test_items_already_covered(self):
		proposal = make_proposal()
		proposal.insert()

		# Ordered elsewhere since: suggested drops to 0 on submit, and it says so
		make_stock_entry(item_code=FAST_ITEM, target=WAREHOUSE, qty=10, rate=10)
		frappe.clear_messages()
		proposal.submit()
		self.assertIn("Items Already Covered", str(frappe.message_log))

	def test_material_request_error(self):
		proposal = make_proposal()
		proposal.insert()

		frappe.db.set_value("Item", FAST_ITEM, "is_purchase_item", 0)
		frappe.clear_document_cache("Item", FAST_ITEM)
		self.addCleanup(frappe.clear_document_cache, "Item", FAST_ITEM)
		self.assertRaisesRegex(frappe.ValidationError, "Couldn't create the Purchase Material Request", proposal.submit)

	def test_item_added_by_hand(self):
		proposal = make_proposal(get_items=False)
		proposal.append("items", {"item_code": SLOW_ITEM, "qty": 2})
		proposal.append("items", {"item_code": "_Test Item", "qty": 1})
		proposal.insert()

		slow, other = proposal.items
		# Slow has a plan but nothing to order: the qty entered is kept
		self.assertEqual((slow.movement_class, slow.reorder_status, slow.suggested_qty, slow.qty, slow.amount),
			("Slow", "Excess", 0, 2, 4000))
		# No plan in this area: no levels, the policy's lead time
		self.assertEqual((other.item_reorder_plan, other.reorder_level, other.lead_time_days), (None, 0, 30))

		proposal.append("items", {"item_code": SLOW_ITEM, "qty": 1})
		self.assertRaisesRegex(frappe.ValidationError, "listed more than once", proposal.save)

		proposal.reload()
		proposal.items[1].dismiss = 1
		self.assertRaisesRegex(frappe.ValidationError, "no reorder plan in this area to dismiss", proposal.save)

	def test_submit(self):
		proposal = make_proposal(get_items=False)
		proposal.append("items", {"item_code": FAST_ITEM, "qty": 5})
		proposal.append("items", {"item_code": SLOW_ITEM, "qty": 1, "material_request_type": "Material Transfer"})
		proposal.append("items", {"item_code": "_Test Item", "qty": 0})
		proposal.remarks = "Weekly order"
		proposal.insert()
		proposal.submit()

		requests = {d.material_request_type: d for d in frappe.get_all("Material Request",
			filters={"reorder_proposal": proposal.name},
			fields=["name", "material_request_type", "docstatus", "set_warehouse", "schedule_date", "remarks"])}
		self.assertEqual({d.remarks for d in requests.values()}, {"Weekly order"})
		self.assertEqual(set(requests), {"Purchase", "Material Transfer"})

		purchase = requests["Purchase"]
		self.assertEqual((purchase.docstatus, purchase.set_warehouse, str(purchase.schedule_date)), (1, WAREHOUSE, add_days(nowdate(), 30)))
		self.assertEqual(frappe.get_all("Material Request Item", filters={"parent": purchase.name}, pluck="item_code"), [FAST_ITEM])
		# A transfer waits for the user to pick the source warehouse
		self.assertEqual(requests["Material Transfer"].docstatus, 0)

		# Each request row links back to its proposal row
		request_rows = frappe.get_all("Material Request Item", filters={"parent": ["in", [d.name for d in requests.values()]]},
			fields=["parent", "reorder_proposal_item"], as_list=1)
		self.assertEqual(set(request_rows),
			{(purchase.name, proposal.items[0].name), (requests["Material Transfer"].name, proposal.items[1].name)})

		# Ordered: Fast is no longer below its reorder level
		self.assertEqual(make_proposal().items, [])

	def test_cancel(self):
		proposal = make_proposal()
		proposal.insert()
		proposal.submit()
		request = frappe.get_doc("Material Request", {"reorder_proposal": proposal.name})

		# The request is cancelled first
		frappe.db.savepoint("before_cancel")
		self.assertRaises(frappe.LinkExistsError, proposal.cancel)
		frappe.db.rollback(save_point="before_cancel")
		request.cancel()
		proposal.reload()
		proposal.cancel()
		self.assertEqual(proposal.docstatus, 2)

	def test_transfer_request(self):
		proposal = make_proposal()
		proposal.items[0].material_request_type = "Material Transfer"
		proposal.insert()
		proposal.submit()
		request = frappe.db.get_value("Material Request", {"reorder_proposal": proposal.name})
		self.assertEqual(frappe.db.get_value("Material Request", request, "docstatus"), 0)

		# A draft request isn't in projected qty: left out, and said so
		frappe.clear_messages()
		self.assertEqual(make_proposal().items, [])
		self.assertIn("1 in draft Material Requests", str(frappe.message_log))

		# Cancelling the proposal deletes the draft it made
		proposal.cancel()
		self.assertFalse(frappe.db.exists("Material Request", request))
		self.assertEqual([d.item_code for d in make_proposal().items], [FAST_ITEM])

	def test_dismiss(self):
		proposal = make_proposal()
		proposal.items[0].dismiss = 1
		proposal.insert()
		self.assertEqual(proposal.total_value, 0)
		proposal.submit()

		self.assertFalse(frappe.get_all("Material Request", filters={"reorder_proposal": proposal.name}))
		plan = proposal.items[0].item_reorder_plan
		self.assertEqual(frappe.db.get_value("Item Reorder Plan", plan, "dismissed_until_movement"), 1)

		# Left out, and said so
		frappe.clear_messages()
		self.assertEqual(make_proposal().items, [])
		self.assertIn("Left out: 1 dismissed", str(frappe.message_log))

		# A customer's return after the dismissal isn't demand: still out
		delivery = create_delivery_note(item_code=FAST_ITEM, warehouse=WAREHOUSE, qty=1, posting_date=add_days(nowdate(), -1))
		make_sales_return(delivery.name).submit()
		self.assertEqual(make_proposal().items, [])

		# Taken out again after the dismissal: back in, and ordering it clears the dismissal
		make_stock_entry(item_code=FAST_ITEM, source=WAREHOUSE, qty=1)
		reorder = make_proposal()
		self.assertEqual([d.item_code for d in reorder.items], [FAST_ITEM])
		reorder.insert()
		reorder.submit()
		self.assertEqual(frappe.db.get_value("Item Reorder Plan", plan, "dismissed_until_movement"), 0)

		proposal.cancel()
		self.assertEqual(frappe.db.get_value("Item Reorder Plan", plan, ["dismissed_until_movement", "dismissed_on"]), (0, None))

	def test_cancel_keeps_newer_dismissal(self):
		first = make_proposal()
		first.items[0].dismiss = 1
		first.insert()
		first.submit()

		# Dismissed again by hand on a later proposal
		second = make_proposal(get_items=False)
		second.append("items", {"item_code": FAST_ITEM, "dismiss": 1})
		second.insert()
		second.submit()
		plan = second.items[0].item_reorder_plan
		second_dismissed_on = frappe.db.get_value("Item Reorder Plan", plan, "dismissed_on")

		first.cancel()
		self.assertEqual(frappe.db.get_value("Item Reorder Plan", plan, ["dismissed_until_movement", "dismissed_on"]),
			(1, second_dismissed_on))

		second.cancel()
		self.assertEqual(frappe.db.get_value("Item Reorder Plan", plan, ["dismissed_until_movement", "dismissed_on"]),
			(0, None))

	def test_cancel_restores_cleared_dismissal(self):
		dismissal = make_proposal()
		dismissal.items[0].dismiss = 1
		dismissal.insert()
		dismissal.submit()
		plan = dismissal.items[0].item_reorder_plan
		dismissed_on = frappe.db.get_value("Item Reorder Plan", plan, "dismissed_on")

		# Ordered by hand: submitting clears the dismissal, cancelling puts it back
		order = make_order_by_hand()
		self.assertEqual(frappe.db.get_value("Item Reorder Plan", plan, "dismissed_until_movement"), 0)
		cancel_order(order)
		self.assertEqual(frappe.db.get_value("Item Reorder Plan", plan, ["dismissed_until_movement", "dismissed_on"]),
			(1, dismissed_on))

		# Unless the proposal that dismissed it is cancelled first
		order = make_order_by_hand()
		dismissal.reload()
		dismissal.cancel()
		cancel_order(order)
		self.assertEqual(frappe.db.get_value("Item Reorder Plan", plan, "dismissed_until_movement"), 0)

	def test_amend_after_plan_is_deleted(self):
		order = make_order_by_hand()
		cancel_order(order)
		frappe.db.delete("Item Reorder Plan", {"item_code": FAST_ITEM, "reorder_area": AREA})

		amended = frappe.copy_doc(order)
		amended.amended_from = order.name
		amended.docstatus = 0
		amended.items[0].item_reorder_plan = order.items[0].item_reorder_plan
		amended.insert()
		self.assertFalse(amended.items[0].item_reorder_plan)

	def test_expired_stock_in_other_areas(self):
		area = frappe.get_doc("Reorder Area", AREA)
		other_area = frappe.copy_doc(area)
		other_area.update({
			"area_name": "_Test Other Reorder Area",
			"planning_warehouse": OUTSIDE_WAREHOUSE,
			"receiving_warehouse": OUTSIDE_WAREHOUSE,
			"excluded_warehouses": [],
		})
		other_area.insert()

		item_code = make_item("_Test Expiry Item in Other Area", {"is_stock_item": 1, "has_batch_no": 1}).name
		make_batch_with_stock(item_code, "_Test Other Area Usable", qty=4, warehouse=OUTSIDE_WAREHOUSE)
		make_batch_with_stock(item_code, "_Test Other Area Expired", qty=6, warehouse=OUTSIDE_WAREHOUSE,
			expiry_date=add_days(nowdate(), -1), days_ago=5)

		self.assertEqual(get_available_in_other_areas(area, [item_code]), {item_code: 4})

	def test_customer_provided(self):
		frappe.db.set_value("Item", FAST_ITEM, "default_material_request_type", "Customer Provided")
		frappe.clear_document_cache("Item", FAST_ITEM)
		self.addCleanup(frappe.clear_document_cache, "Item", FAST_ITEM)
		self.assertEqual(make_proposal().items, [])

		proposal = make_proposal(get_items=False)
		proposal.append("items", {"item_code": FAST_ITEM, "qty": 1})
		self.assertRaisesRegex(frappe.ValidationError, "provided by the customer", proposal.insert)

	def test_disabled_item(self):
		frappe.db.set_value("Item", FAST_ITEM, "disabled", 1)
		frappe.clear_document_cache("Item", FAST_ITEM)
		self.addCleanup(frappe.clear_document_cache, "Item", FAST_ITEM)
		self.assertEqual(make_proposal().items, [])

		proposal = make_proposal(get_items=False)
		proposal.append("items", {"item_code": FAST_ITEM, "qty": 1})
		self.assertRaisesRegex(frappe.ValidationError, "is disabled", proposal.insert)

	def test_draft_with_disabled_item(self):
		proposal = make_proposal()
		proposal.insert()
		frappe.db.set_value("Item", FAST_ITEM, "disabled", 1)
		frappe.clear_document_cache("Item", FAST_ITEM)
		self.addCleanup(frappe.clear_document_cache, "Item", FAST_ITEM)

		# Disabled since: the draft still opens
		loaded = frappe.get_doc("Reorder Proposal", proposal.name)
		loaded.run_method("onload")
		self.assertEqual((loaded.items[0].projected_qty, loaded.items[0].suggested_qty, loaded.total_value), (3, 0, 50))
		self.assertRaisesRegex(frappe.ValidationError, "is disabled", loaded.save)

	def test_backorder_without_demand(self):
		# Reserved for a customer, never stocked or used here: ordered for the customer
		item_code = "_Test Reorder Item Reserved"
		make_item(item_code, {"is_stock_item": 1, "valuation_rate": 10})
		get_bin(item_code, WAREHOUSE).db_set({"reserved_qty": 2, "projected_qty": -2})
		calculate_area(AREA)

		# Left out unless asked for, and said so
		frappe.clear_messages()
		self.assertNotIn(item_code, [d.item_code for d in make_proposal().items])
		self.assertIn("1 backordered", str(frappe.message_log))

		proposal = make_proposal(get_items=False)
		proposal.include_backorders = 1
		proposal.get_items()
		row = next(d for d in proposal.items if d.item_code == item_code)
		self.assertEqual((row.reorder_status, row.reserved_qty, row.suggested_qty, row.qty), ("Backorder", 2, 2, 2))

	def test_item_details_permission(self):
		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertRaises(frappe.PermissionError, get_item_details_for_form, {"reorder_area": AREA}, FAST_ITEM)


def make_order_by_hand():
	proposal = make_proposal(get_items=False)
	proposal.append("items", {"item_code": FAST_ITEM, "qty": 2})
	proposal.insert()
	proposal.submit()
	return proposal


def cancel_order(proposal):
	frappe.get_doc("Material Request", {"reorder_proposal": proposal.name, "docstatus": 1}).cancel()
	proposal.reload()
	proposal.cancel()


def make_proposal(get_items=True):
	proposal = frappe.new_doc("Reorder Proposal")
	proposal.reorder_area = AREA
	if get_items:
		proposal.get_items()
	return proposal
