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
erpnext.stock.reorder.text_shades = {
	green: 800,
	blue: 700,
};

erpnext.stock.reorder.theme_color = function(color) {
	let shade = erpnext.stock.reorder.text_shades[color] || 600;
	return `var(--${color}-${shade})`;
};

erpnext.stock.reorder.class_color = function(movement_class) {
	let color = locals[":Item Movement Class"]?.[movement_class]?.indicator_color;
	return color ? erpnext.stock.reorder.theme_color(color) : null;
};
