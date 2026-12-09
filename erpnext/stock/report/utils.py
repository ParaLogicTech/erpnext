# Helpers for reports grouped with frappe's group_report_data


def get_group_by(filters, group_fields, default=None):
	"""The fields chosen in the Group By 1 and 2 filters, without repeats, else the default"""
	group_by = []
	for level in ("group_by_1", "group_by_2"):
		group_field = group_fields.get(filters.get(level))
		if group_field and group_field not in group_by:
			group_by.append(group_field)

	return group_by or ([default] if default else [])


def get_all_rows(data):
	"""Every group's totals and every row under them, as the objects the report returns, so they can be changed in
	place. frappe's flatten_grouped_report_data walks the same way, but also sets indents the grid works out itself."""
	for d in data:
		if d.get("_isGroup"):
			if d.get("totals"):
				yield d.totals
			yield from get_all_rows(d.get("rows") or [])
		else:
			yield d


def remove_small_groups(data, count_field, min_count):
	"""Groups and rows whose count is below the minimum to trust, and parents left empty"""
	if not min_count:
		return data

	out = []
	for d in data:
		if d.get("_isGroup"):
			d.rows = remove_small_groups(d.rows, count_field, min_count)
			if d.totals[count_field] >= min_count and d.rows:
				out.append(d)
		elif d[count_field] >= min_count:
			out.append(d)
	return out
