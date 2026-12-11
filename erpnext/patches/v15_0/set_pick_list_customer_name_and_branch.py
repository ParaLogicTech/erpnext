import frappe


def execute():
	"""Pick Lists now have Customer Name and Branch. Branch comes from the source documents, and only where they
	all have the same one"""
	frappe.db.sql("""
		update `tabPick List` p
		inner join `tabCustomer` c on c.name = p.customer
		set p.customer_name = c.customer_name
		where ifnull(p.customer_name, '') = ''
	""")

	frappe.db.sql("""
		update `tabPick List` p
		inner join (
			select i.parent, max(so.branch) as branch
			from `tabPick List Item` i
			inner join `tabSales Order` so on so.name = i.sales_order
			group by i.parent
			having count(distinct so.branch) = 1 and sum(ifnull(so.branch, '') = '') = 0
		) b on b.parent = p.name
		set p.branch = b.branch
		where ifnull(p.branch, '') = ''
	""")

	frappe.db.sql("""
		update `tabPick List` p
		inner join `tabMaterial Request` mr on mr.name = p.material_request
		set p.branch = mr.branch
		where ifnull(p.branch, '') = '' and ifnull(mr.branch, '') != ''
	""")
