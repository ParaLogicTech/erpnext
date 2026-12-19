frappe.provide("erpnext.stock.reorder");

// Reorder status colours: Item Reorder Status and Summary, Item Reorder Plan and Reorder Proposal
erpnext.stock.reorder.status_colors = {
	"Backorder": "orange",
	"Out of Stock": "red",
	"Low Stock": "orange",
	"On Order": "blue",
	"OK": "green",
	"Excess": "purple",
};

// Same shades as other erpnext reports: green and blue need darker ones to read as text
erpnext.stock.reorder.theme_color = (color) => `var(--${color}-${{green: 800, blue: 700}[color] || 600})`;
