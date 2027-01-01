from erpnext.stock.stock_balance import get_item_warehouses_with_expired_qty, update_bin_expired_qty


def execute():
	update_bin_expired_qty(get_item_warehouses_with_expired_qty())
