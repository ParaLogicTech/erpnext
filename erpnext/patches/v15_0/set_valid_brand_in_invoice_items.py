import frappe


def execute():
	for dt in ("Sales Invoice Item", "Purchase Invoice Item", "Proforma Invoice Item"):
		# brand was a Data field, so renamed or deleted Brands were left behind
		frappe.db.sql(f"""
			update `tab{dt}` i
			left join `tabBrand` b on b.name = i.brand
			left join `tabItem` item on item.name = i.item_code
			left join `tabBrand` item_brand on item_brand.name = item.brand
			set i.brand = item_brand.name
			where i.brand is not null and i.brand != '' and b.name is null
		""")
