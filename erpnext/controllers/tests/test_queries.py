from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
from erpnext.controllers import queries
from erpnext.projects.doctype.project.test_project import create_project
from erpnext.projects.doctype.task.test_task import make_service_template
from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note, make_proforma_invoice
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.pick_list.pick_list import get_pending_work_orders
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.tests.utils import get_user_without_roles

test_dependencies = ["Project"]

COMPANY = "_Test Company"
CUSTOMER = "_Test Customer"
CLAIM_CUSTOMER = "_Test Customer 1"
WAREHOUSE = "_Test Warehouse - _TC"
ITEM = "_Test Queries Item"
SERVICE_ITEM = "_Test Queries Service Item"


class TestQueries(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(ITEM, {"is_stock_item": 1, "description": "_Test Queries Description"})
		make_item(SERVICE_ITEM, {"is_stock_item": 0})

	def setUp(self):
		frappe.db.savepoint("before_test_queries")
		self.addCleanup(frappe.db.rollback, save_point="before_test_queries")

	def test_employee_query(self):
		employee = frappe.get_doc("Employee", {"employee_name": "_Test Employee 1"})
		self.assertIn(employee.name, names(search(queries.employee_query, "_Test Employee 1", doctype="Employee")))

		# A filter with a wildcard
		results = search(queries.employee_query, "", {"employee_name": ["like", "%Employee 1%"]}, doctype="Employee")
		self.assertIn(employee.name, names(results))

		frappe.db.set_value("Employee", employee.name, "status", "Left")
		self.assertNotIn(employee.name, names(search(queries.employee_query, "_Test Employee 1", doctype="Employee")))

	def test_customer_and_supplier_query(self):
		self.assertEqual(search(queries.customer_query, CUSTOMER, {"name": CUSTOMER}, doctype="Customer")[0][0], CUSTOMER)
		self.assertEqual(search(queries.supplier_query, "_Test Supplier", {"name": "_Test Supplier"}, doctype="Supplier")[0][0], "_Test Supplier")

		# Named by naming series, the name column is followed by the customer/supplier name
		with patch.object(frappe.defaults, "get_user_default", return_value="Naming Series"):
			customer = search(queries.customer_query, CUSTOMER, {"name": CUSTOMER}, doctype="Customer")[0]
			supplier = search(queries.supplier_query, "_Test Supplier", {"name": "_Test Supplier"}, doctype="Supplier")[0]
		self.assertEqual(customer[:2], (CUSTOMER, CUSTOMER))
		self.assertEqual(supplier[:2], ("_Test Supplier", "_Test Supplier"))

		frappe.db.set_value("Customer", CUSTOMER, "disabled", 1)
		self.assertEqual(search(queries.customer_query, CUSTOMER, {"name": CUSTOMER}, doctype="Customer"), ())

	def test_tax_account_query(self):
		results = search(queries.tax_account_query, "", {"company": COMPANY, "account_type": ["Tax"]}, doctype="Account")
		self.assertTrue(results)
		self.assertTrue(all(frappe.db.get_value("Account", d[0], "account_type") == "Tax" for d in results))

		# Without accounts of that type, any account is listed
		results = search(queries.tax_account_query, "Sales", {"company": COMPANY, "account_type": ["Depreciation"]}, doctype="Account")
		self.assertIn("Sales - _TC", names(results))

	def test_item_query(self):
		self.assertEqual(names(search(queries.item_query, ITEM, doctype="Item")), [ITEM])
		self.assertEqual(names(search(queries.item_query, "_Test Queries Description", doctype="Item")), [ITEM])

		item = frappe.get_doc("Item", ITEM)
		item.append("barcodes", {"barcode": "QUERIES-BARCODE-1"})
		item.save()
		self.assertEqual(names(search(queries.item_query, "QUERIES-BARCODE", doctype="Item")), [ITEM])
		self.assertEqual(search(queries.item_query, ITEM, doctype="Item", as_dict=True)[0].item_name, ITEM)

		# Disabled and end of life items are only found when asked for
		frappe.db.set_value("Item", ITEM, "disabled", 1)
		self.assertEqual(search(queries.item_query, ITEM, {}, doctype="Item"), ())
		self.assertEqual(names(search(queries.item_query, ITEM, {"include_disabled": 1}, doctype="Item")), [ITEM])
		frappe.db.set_value("Item", ITEM, {"disabled": 0, "end_of_life": add_days(nowdate(), -1)})
		self.assertEqual(search(queries.item_query, ITEM, {}, doctype="Item"), ())
		frappe.db.set_value("Item", ITEM, "end_of_life", None)

		# Product bundles
		self.assertEqual(names(search(queries.item_query, ITEM, {"has_product_bundle": 0}, doctype="Item")), [ITEM])
		self.assertEqual(search(queries.item_query, ITEM, {"has_product_bundle": 1}, doctype="Item"), ())

		# Items with applicable items
		self.assertEqual(search(queries.item_query, ITEM, {"has_applicable_items": 1}, doctype="Item"), ())
		item.reload()
		item.append("applicable_items", {"applicable_item_code": SERVICE_ITEM, "applicable_qty": 1})
		item.save()
		self.assertEqual(names(search(queries.item_query, ITEM, {"has_applicable_items": 1}, doctype="Item")), [ITEM])

		# The Item Group of the applicable item is listed
		groups = names(search(queries.applicable_item_group, "", doctype="Item Group"))
		self.assertIn(frappe.db.get_value("Item", SERVICE_ITEM, "item_group"), groups)

	def test_item_query_templates_and_variants(self):
		template = "_Test Variant Item"
		variant = frappe.get_all("Item", {"variant_of": template}, pluck="name", limit=1)
		if not variant:
			from erpnext.controllers.item_variant import create_variant
			variant = [create_variant(template, {"Test Size": "Small"}).insert().name]
		variant = variant[0]

		def find(filters):
			return set(names(search(queries.item_query, "_Test Variant Item", filters, doctype="Item", page_len=100)))

		self.assertNotIn(template, find({}))
		self.assertIn(variant, find({}))
		self.assertTrue({template, variant} <= find({"include_templates": 1}))
		self.assertIn(template, find({"is_model": 1}))
		self.assertNotIn(variant, find({"is_model": 1}))
		self.assertEqual(find({"is_variant": 1, "variant_of": template}) - {template}, find({"variant_of": template}))
		self.assertIn(template, find({"has_variants": 1}))

	def test_subcontracted_item_query(self):
		make_item("_Test Queries Subcontracted Item", {"is_stock_item": 1, "is_sub_contracted_item": 1})
		results = names(search(queries.subcontracted_item_query, "_Test Queries", None, doctype="Item"))
		self.assertEqual(results, ["_Test Queries Subcontracted Item"])

		po = frappe.get_doc({
			"doctype": "Purchase Order",
			"company": COMPANY,
			"supplier": "_Test Supplier",
			"schedule_date": nowdate(),
			"items": [{"item_code": ITEM, "qty": 1, "rate": 10, "warehouse": WAREHOUSE, "schedule_date": nowdate()}],
		}).insert()
		self.assertEqual(search(queries.subcontracted_item_query, "_Test Queries", {"purchase_order": po.name}, doctype="Item"), ())

	def test_service_template_query(self):
		if not frappe.db.exists("Item Group", "_Test Queries Item Group"):
			frappe.get_doc({"doctype": "Item Group", "item_group_name": "_Test Queries Item Group", "parent_item_group": "All Item Groups"}).insert()
		for_item = make_service_template(applies_to_item=ITEM)
		for_group = make_service_template(applies_to_item_group="_Test Queries Item Group")
		for_all = make_service_template()
		other = make_service_template(applies_to_item=SERVICE_ITEM)
		other_group = make_service_template(applies_to_item_group="_Test Item Group")
		templates = {for_item.name, for_group.name, for_all.name, other.name, other_group.name}

		def find(filters):
			return set(names(search(queries.service_template_query, "_Test Service Template", filters, doctype="Service Template", page_len=500))) & templates

		self.assertEqual(find({}), templates)
		self.assertEqual(find({"applies_to_item": ITEM}), {for_item.name, for_all.name})
		# A group alone lists templates for specific items only if the item is in the group
		self.assertEqual(find({"applies_to_item_group": "_Test Queries Item Group"}), {for_group.name, for_all.name})

		# Templates for an ancestor of the item's group apply too
		# Item caches outlive the rollback
		self.addCleanup(frappe.db.set_value, "Item", ITEM, "item_group", frappe.db.get_value("Item", ITEM, "item_group"))
		frappe.db.set_value("Item", ITEM, "item_group", "_Test Queries Item Group")
		self.assertEqual(find({"applies_to_item": ITEM}), {for_item.name, for_group.name, for_all.name})
		self.assertEqual(find({"applies_to_item_group": "_Test Queries Item Group"}), {for_item.name, for_group.name, for_all.name})

	def test_bom_and_workstation_query(self):
		boms = search(queries.bom, "", {"item": "_Test FG Item"}, doctype="BOM")
		self.assertTrue(boms)
		self.assertTrue(all(d[1] == "_Test FG Item" for d in boms))

		workstation = frappe.get_doc({"doctype": "Workstation", "workstation_name": "_Test Queries Workstation"}).insert()
		self.assertIn(workstation.name, names(search(queries.workstation_query, "_Test Queries", {"operation": "_Test Operation 1"}, doctype="Workstation")))

		# A workstation with operations is only listed for them
		workstation.append("allowed_operations", {"operation": "_Test Operation 1"})
		workstation.save()
		self.assertIn(workstation.name, names(search(queries.workstation_query, "_Test Queries", {"operation": "_Test Operation 1"}, doctype="Workstation")))
		self.assertNotIn(workstation.name, names(search(queries.workstation_query, "_Test Queries", {"operation": "_Test Operation 2"}, doctype="Workstation")))

		workstation.db_set("disabled", 1)
		self.assertNotIn(workstation.name, names(search(queries.workstation_query, "_Test Queries", {"operation": "_Test Operation 1"}, doctype="Workstation")))

	def test_get_project_name(self):
		project = create_project(customer=CUSTOMER)
		other = create_project(customer=CLAIM_CUSTOMER)

		results = names(search(queries.get_project_name, "_Test Project", {"customer": CUSTOMER}, doctype="Project", page_len=500))
		self.assertIn(project.name, results)
		self.assertNotIn(other.name, results)

		frappe.db.set_value("Project", project.name, "status", "Completed")
		self.assertNotIn(project.name, names(search(queries.get_project_name, project.name, {}, doctype="Project")))

	def test_documents_to_be_billed(self):
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=10, basic_rate=10)
		project = create_project(customer=CUSTOMER)
		so = make_billing_sales_order(project.name, ITEM)
		dn = make_delivery_note(so.name)
		dn.items[0].claim_customer = CLAIM_CUSTOMER
		dn.insert()
		dn.submit()

		filters = {"customer": CUSTOMER}
		self.assertIn(so.name, names(queries._get_sales_orders_to_be_billed(filters=dict(filters))))
		self.assertIn(dn.name, names(queries._get_delivery_notes_to_be_billed(filters=dict(filters))))
		self.assertIn(so.name, names(search(queries.get_sales_orders_to_be_billed, so.name, filters, doctype="Sales Order", as_dict=False)))
		self.assertIn(dn.name, names(search(queries.get_delivery_notes_to_be_billed, dn.name, filters, doctype="Delivery Note", as_dict=False)))

		# Claim billing lists documents with rows claimed from the customer
		claim_filters = {"customer": CLAIM_CUSTOMER, "claim_billing": 1}
		self.assertIn(dn.name, names(queries._get_delivery_notes_to_be_billed(filters=dict(claim_filters))))
		self.assertNotIn(so.name, names(queries._get_sales_orders_to_be_billed(filters=dict(claim_filters))))
		self.assertIn(dn.name, names(queries._get_delivery_notes_to_be_billed(filters={"claim_billing": 1})))

		# Closed orders aren't billed
		frappe.db.set_value("Sales Order", so.name, "status", "Closed")
		self.assertNotIn(so.name, names(queries._get_sales_orders_to_be_billed(filters=dict(filters))))

	def test_proforma_invoices_to_be_billed(self):
		so = make_billing_sales_order(create_project(customer=CUSTOMER).name)
		proforma = make_proforma_invoice(so.name)
		proforma.insert()
		proforma.submit()

		self.assertIn(proforma.name, names(queries._get_proforma_invoices_to_be_billed(filters={"customer": CUSTOMER})))
		results = search(queries.get_proforma_invoices_to_be_billed, "", {"customer": CUSTOMER}, doctype="Proforma Invoice", as_dict=False)
		self.assertIn(proforma.name, names(results))

		# A claim billing Sales Invoice asks for Proforma Invoices too, but they don't support claim billing
		self.assertEqual(queries._get_proforma_invoices_to_be_billed(filters={"customer": CUSTOMER, "claim_billing": 1}), [])
		self.assertEqual(queries._get_proforma_invoices_to_be_billed(filters={"claim_billing": 1}), [])

	def test_projects_to_be_billed(self):
		project = create_project(customer=CUSTOMER)
		unbilled = create_project(customer=CUSTOMER)
		so = make_billing_sales_order(project.name)

		def find(filters):
			return names(search(queries.get_projects_to_be_billed, "", filters, doctype="Project", page_len=500))

		self.assertIn(project.name, find({"customer": CUSTOMER}))
		self.assertNotIn(unbilled.name, find({"customer": CUSTOMER}))
		self.assertEqual(find({"project": project.name}), [project.name])
		self.assertEqual(find({"name": project.name, "project_date": project.project_date}), [project.name])
		self.assertEqual(find({"customer": CLAIM_CUSTOMER, "claim_billing": 1}), [])

		# Sales Order fields filter the Sales Orders, and Delivery Note fields the Delivery Notes
		self.assertEqual(find({"name": project.name, "delivery_status": so.delivery_status}), [project.name])
		self.assertEqual(find({"name": project.name, "delivery_status": "Fully Delivered"}), [])

	def test_get_batch_no(self):
		item = make_item("_Test Queries Batch Item", {
			"is_stock_item": 1, "has_batch_no": 1, "create_new_batch": 1, "has_expiry_date": 0,
		}).name
		batch_items = [make_stock_entry(item_code=item, target=WAREHOUSE, qty=qty, basic_rate=10).items[0] for qty in (5, 3)]
		batches = [d.batch_no for d in batch_items]
		empty_batch = frappe.get_doc({"doctype": "Batch", "item": item, "batch_id": "_Test Queries Empty Batch"}).insert().name

		def find(**filters):
			return search(queries.get_batch_no, "", {"item_code": item, **filters}, doctype="Batch")

		results = find(warehouse=WAREHOUSE, posting_date=nowdate())
		self.assertEqual(sorted(d[0] for d in results), sorted(batches))
		self.assertTrue(all(d[3].startswith("Received: ") and d[2] is None for d in results))

		self.assertIn(empty_batch, [d[0] for d in find(show_all=1)])
		self.assertIn(empty_batch, [d[0] for d in find(is_receipt=1)])
		self.assertNotIn(empty_batch, [d[0] for d in find(show_negative=1)])

	def test_account_queries(self):
		results = search(queries.get_account_list, "Sales", {"company": COMPANY, "root_type": ["=", "Income"]}, doctype="Account")
		self.assertIn("Sales - _TC", names(results))
		results = search(queries.get_account_list, "Sales", [["Account", "company", "=", COMPANY]], doctype="Account")
		self.assertIn("Sales - _TC", names(results))

		self.assertIn("Sales - _TC", names(search(queries.get_income_account, "Sales", {"company": COMPANY}, doctype="Account")))
		self.assertIn("Sales - _TC", names(search(queries.get_income_account, "Sales - _TC", None, doctype="Account")))
		self.assertIn("_Test Account Cost for Goods Sold - _TC",
			names(search(queries.get_expense_account, "Cost for Goods Sold", {"company": COMPANY}, doctype="Account")))
		self.assertTrue(search(queries.get_expense_account, "Cost for Goods Sold", None, doctype="Account"))

	def test_warehouse_query(self):
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=7, basic_rate=10)
		results = dict(search(queries.warehouse_query, WAREHOUSE, [
			["Bin", "item_code", "=", ITEM],
			["Warehouse", "company", "=", COMPANY],
		], doctype="Warehouse"))
		self.assertEqual(results[WAREHOUSE], "Actual Qty : 7.00")

	def test_purchase_document_queries(self):
		pr = make_purchase_receipt(item_code=ITEM, qty=1, rate=10)
		pi = make_purchase_invoice(item_code=ITEM, qty=1, rate=10)

		self.assertIn(pr.name, names(search(queries.get_purchase_receipts, "", {"item_code": ITEM}, doctype="Purchase Receipt")))
		self.assertIn(pi.name, names(search(queries.get_purchase_invoices, "", {"item_code": ITEM}, doctype="Purchase Invoice")))

		# Searching by name, as the Asset form does
		self.assertIn(pr.name, names(search(queries.get_purchase_receipts, pr.name, {"item_code": ITEM}, doctype="Purchase Receipt")))
		self.assertIn(pi.name, names(search(queries.get_purchase_invoices, pi.name, {"item_code": ITEM}, doctype="Purchase Invoice")))

	def test_get_batch_numbers(self):
		item = make_item("_Test Queries Batch Item", {"is_stock_item": 1, "has_batch_no": 1}).name
		batch = frappe.get_doc({"doctype": "Batch", "item": item, "batch_id": "_Test Queries Batch"}).insert().name
		self.assertEqual(names(search(queries.get_batch_numbers, "", {"item": item}, doctype="Batch")), [batch])
		self.assertEqual(names(search(queries.get_batch_numbers, "_Test Queries", {"item": item}, doctype="Batch")), [batch])

	def test_item_uom_query(self):
		item = make_item("_Test Queries UOM Item", {"stock_uom": "Nos"})
		item.append("uom_conversion_graph", {"from_uom": "Box", "from_qty": 1, "to_uom": "Nos", "to_qty": 12})
		item.save()
		self.assertEqual(names(search(queries.item_uom_query, "", {"item_code": item.name}, doctype="UOM")), ["Nos", "Box"])
		self.assertIn("Kg", names(search(queries.item_uom_query, "Kg", None, doctype="UOM")))

		frappe.db.set_value("Item", item.name, "do_not_restrict_uom_selection", 1)
		# Item caches outlive the rollback
		self.addCleanup(frappe.db.set_value, "Item", item.name, "do_not_restrict_uom_selection", 0)
		self.assertIn("Kg", names(search(queries.item_uom_query, "Kg", {"item_code": item.name}, doctype="UOM")))

		with patch("erpnext.stock.doctype.item.item.get_convertible_item_uoms", return_value=[]):
			frappe.db.set_value("Item", item.name, "do_not_restrict_uom_selection", 0)
			self.assertEqual(search(queries.item_uom_query, "", {"item_code": item.name}, doctype="UOM"), [])

	def test_item_manufacturer_query(self):
		if not frappe.db.exists("Manufacturer", "_Test Queries Manufacturer"):
			frappe.get_doc({"doctype": "Manufacturer", "short_name": "_Test Queries Manufacturer"}).insert()
		frappe.get_doc({
			"doctype": "Item Manufacturer",
			"item_code": ITEM,
			"manufacturer": "_Test Queries Manufacturer",
			"manufacturer_part_no": "QM-1",
		}).insert()

		results = search(queries.item_manufacturer_query, "_Test Queries", {"item_code": ITEM}, doctype="Item Manufacturer")
		self.assertEqual([tuple(d) for d in results], [("_Test Queries Manufacturer", "QM-1")])

	def test_vehicle_queries(self):
		if not frappe.db.exists("Brand", "_Test Queries Brand"):
			frappe.get_doc({"doctype": "Brand", "brand": "_Test Queries Brand"}).insert()
		colors = [frappe.get_doc({"doctype": "Vehicle Color", "vehicle_color": f"_Test Queries Color {i}"}).insert().name for i in (1, 2)]
		interiors = [frappe.get_doc({"doctype": "Vehicle Interior", "vehicle_interior": f"_Test Queries Interior {i}"}).insert().name for i in (1, 2)]

		self.assertEqual(search(queries.vehicle_brand_query, "_Test Queries Brand", None, doctype="Brand"), ())
		model = make_item("_Test Queries Vehicle", {
			"is_stock_item": 1, "is_vehicle": 1, "brand": "_Test Queries Brand",
			"vehicle_colors": [{"vehicle_color": colors[0]}],
			"vehicle_interiors": [{"vehicle_interior": interiors[0]}],
		})
		self.assertEqual(names(search(queries.vehicle_brand_query, "_Test Queries Brand", None, doctype="Brand")), ["_Test Queries Brand"])

		def find(query, doctype, item_code):
			return names(search(query, "_Test Queries", {"item_code": item_code}, doctype=doctype))

		self.assertEqual(find(queries.vehicle_color_query, "Vehicle Color", model.name), [colors[0]])
		self.assertEqual(find(queries.vehicle_interior_query, "Vehicle Interior", model.name), [interiors[0]])
		self.assertEqual(sorted(find(queries.vehicle_color_query, "Vehicle Color", None)), colors)
		self.assertEqual(sorted(find(queries.vehicle_interior_query, "Vehicle Interior", None)), interiors)

		# Variants without their own colors use the template's
		frappe.db.set_value("Item", ITEM, "variant_of", model.name)
		# Item caches outlive the rollback
		self.addCleanup(frappe.db.set_value, "Item", ITEM, "variant_of", None)
		self.assertEqual(find(queries.vehicle_color_query, "Vehicle Color", ITEM), [colors[0]])
		self.assertEqual(find(queries.vehicle_interior_query, "Vehicle Interior", ITEM), [interiors[0]])

	def test_carton_type_query(self):
		carton = frappe.get_doc({"doctype": "Package Type", "package_type_name": "_Test Queries Carton", "package_uom": "Nos"}).insert()
		item = frappe.get_doc("Item", ITEM)
		item.append("package_types", {"carton_type": carton.name, "qty_per_carton": 12})
		item.save()

		results = search(queries.carton_type_query, "_Test Queries", {"item_code": ITEM}, doctype="Package Type")
		self.assertEqual(results[0][0], carton.name)
		self.assertEqual(results[0][-1], "12 Nos Per Carton")
		self.assertRaises(frappe.ValidationError, search, queries.carton_type_query, "", {}, doctype="Package Type")

	def test_get_blanket_orders(self):
		blanket_order = frappe.get_doc({
			"doctype": "Blanket Order",
			"blanket_order_type": "Selling",
			"customer": CUSTOMER,
			"company": COMPANY,
			"from_date": nowdate(),
			"to_date": add_days(nowdate(), 30),
			"items": [{"item_code": ITEM, "qty": 10, "rate": 100}],
		}).insert()
		blanket_order.submit()

		results = search(queries.get_blanket_orders, "", {"item": ITEM, "blanket_order_type": "Selling", "company": COMPANY}, doctype="Blanket Order")
		self.assertEqual(names(results), [blanket_order.name])

	def test_permissions(self):
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())

		# Checked on the doctype the query reads, whatever doctype the caller sends
		for query in (
			queries.employee_query,
			queries.customer_query,
			queries.supplier_query,
			queries.item_query,
			queries.bom,
			queries.get_project_name,
		):
			self.assertRaises(frappe.PermissionError, search, query, "", {}, doctype="ToDo")

		self.assertRaises(frappe.PermissionError, search, queries.get_purchase_receipts, "", {"item_code": ITEM})
		self.assertRaises(frappe.PermissionError, search, queries.get_purchase_invoices, "", {"item_code": ITEM})
		self.assertRaises(frappe.PermissionError, search, queries.get_blanket_orders, "", {
			"item": ITEM, "blanket_order_type": "Selling", "company": COMPANY,
		})

	def test_other_dropdown_query_permissions(self):
		from erpnext.accounts.doctype.account_group.account_group import account_group_query
		from erpnext.accounts.doctype.payment_order.payment_order import get_mop_query, get_supplier_query
		from erpnext.accounts.doctype.pos_profile.pos_profile import pos_profile_query
		from erpnext.accounts.report.fbr_advance_tax_report.fbr_advance_tax_report import advance_tax_account_query
		from erpnext.buying.doctype.request_for_quotation.request_for_quotation import get_supplier_contacts
		from erpnext.hr.doctype.department_approver.department_approver import get_approvers
		from erpnext.hr.doctype.payroll_entry.payroll_entry import get_payroll_entries_for_jv
		from erpnext.manufacturing.doctype.work_order.work_order import get_bom_operations
		from erpnext.manufacturing.report.bom_variance_report.bom_variance_report import get_work_orders
		from erpnext.projects.doctype.task.task import get_project
		from erpnext.selling.doctype.sales_order.sales_order import get_supplier

		employee = frappe.db.get_value("Employee", {}, "name")
		bom = frappe.db.get_value("BOM", {"docstatus": 1}, "name")
		sales_order = make_sales_order().name
		payment_order = frappe.get_doc({
			"doctype": "Payment Order",
			"company": COMPANY,
			"payment_order_type": "Payment Entry",
		}).insert(ignore_mandatory=True).name

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		company = {"company": COMPANY}
		for query, filters in (
			(get_project, {}),
			(account_group_query, {}),
			(get_approvers, {"employee": employee, "doctype": "Leave Application"}),
			(get_supplier_contacts, {"supplier": "_Test Supplier"}),
			(get_mop_query, {"parent": payment_order}),
			(get_supplier_query, {"parent": payment_order}),
			(get_supplier, {"parent": sales_order}),
			(get_bom_operations, {"parent": bom}),
			(get_work_orders, {}),
			(get_payroll_entries_for_jv, {}),
			(pos_profile_query, company),
			(advance_tax_account_query, company),
		):
			# The doctype argument comes from the caller: the check must not depend on it
			self.assertRaises(frappe.PermissionError, search, query, "", filters, doctype="ToDo")

		# Without a BOM, the operations query returns nothing
		self.assertEqual(get_bom_operations("Operation", "", "name", 0, 20, {}), [])

		self.assertRaises(frappe.PermissionError, get_pending_work_orders, "Work Order", "", "name", 0, 20, company, False)


def search(query, txt="", filters=None, doctype=None, searchfield="name", start=0, page_len=20, **kwargs):
	return query(doctype, txt, searchfield, start, page_len, filters, **kwargs)


def names(results):
	return [d.name if isinstance(d, dict) else d[0] for d in results]


def make_billing_sales_order(project, item_code=SERVICE_ITEM):
	so = make_sales_order(item_code=item_code, qty=1, rate=100, warehouse=WAREHOUSE, do_not_save=True)
	so.project = project
	so.insert()
	so.submit()
	return so
