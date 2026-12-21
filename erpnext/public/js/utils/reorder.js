frappe.provide("erpnext.stock.reorder");

erpnext.stock.reorder.status_colors = {
	"Backorder": "orange",
	"Out of Stock": "red",
	"Low Stock": "orange",
	"On Order": "blue",
	"OK": "green",
	"Excess": "purple",
};

// Darker green and blue to read as text
erpnext.stock.reorder.theme_color = (color) => `var(--${color}-${{green: 800, blue: 700}[color] || 600})`;
