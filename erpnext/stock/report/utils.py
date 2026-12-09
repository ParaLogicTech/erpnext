# Helpers for reports grouped with frappe's group_report_data


def get_group_by(filters, group_fields, default=None):
	"""The fields chosen in the Group By filters (`group_by_1`, `group_by_2`, ...) in order, without repeats, else the
	default"""
	levels = sorted((int(key.removeprefix("group_by_")), key) for key in filters
		if key.startswith("group_by_") and key.removeprefix("group_by_").isdigit())

	group_by = []
	for _level, key in levels:
		group_field = group_fields.get(filters.get(key))
		if group_field and group_field not in group_by:
			group_by.append(group_field)

	return group_by or ([default] if default else [])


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
