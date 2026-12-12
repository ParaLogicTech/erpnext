frappe.treeview_settings["Warehouse"] = {
	get_tree_nodes: "erpnext.stock.doctype.warehouse.warehouse.get_children",
	add_tree_node: "erpnext.stock.doctype.warehouse.warehouse.add_node",
	get_tree_root: false,
	root_label: "Warehouses",
	filters: [{
		fieldname: "company",
		fieldtype: "Select",
		options: erpnext.utils.get_tree_options("company"),
		label: __("Company"),
		default: erpnext.utils.get_tree_default("company"),
	}],
	fields: [
		{fieldtype: "Data", fieldname: "warehouse_name",
			label: __("New Warehouse Name"), reqd: true},
		{fieldtype: "Check", fieldname: "is_group", label: __("Is Group"),
			description: __("Child nodes can be only created under 'Group' type nodes")},
	],
	ignore_fields: ["parent_warehouse"],
	get_label: (node) => {
		let label = frappe.utils.escape_html(__(node.title || node.label));
		let branch = node.data && node.data.branch;
		if (branch) {
			// blue where the branch starts, grey where it's inherited from the parent
			let parent_branch = node.parent_node && node.parent_node.data && node.parent_node.data.branch;
			let color = branch == parent_branch ? "gray" : "blue";
			label += ` <span class="indicator-pill ${color} ml-2">${frappe.utils.escape_html(branch)}</span>`;
		}
		return label;
	},
	onrender: function(node) {
		if (node.data && node.data.balance !== undefined) {
			$('<span class="balance-area pull-right text-muted small">'
			+ format_currency(Math.abs(node.data.balance), node.data.company_currency)
			+ "</span>").insertBefore(node.$ul);
		}
	},
};
