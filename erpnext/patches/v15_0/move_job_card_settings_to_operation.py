import frappe
from frappe.utils import cint

DONE_KEY = "job_card_settings_moved_to_operation"


def execute():
	# Running again would overwrite switches set on Operations since
	if frappe.db.get_global(DONE_KEY):
		return

	# The fields are gone from the DocType, but their values stay in tabSingles. No row: never saved, so the default 0.
	rows = frappe.db.sql("""
		select field, value
		from `tabSingles`
		where doctype = 'Manufacturing Settings'
			and field in ('auto_submit_job_card', 'disable_capacity_planning')
	""")
	old_settings = dict(rows)

	planning = 0 if cint(old_settings.get("disable_capacity_planning")) else 1
	# Auto submit only works without time tracking: with it, Finish Operation failed on missing time logs
	auto_submit = cint(old_settings.get("auto_submit_job_card")) if not planning else 0
	frappe.db.sql("""
		update `tabOperation`
		set plan_job_cards = %(planning)s, track_time = %(planning)s, auto_submit_job_card = %(auto_submit)s
	""", {"planning": planning, "auto_submit": auto_submit})

	frappe.db.sql("""
		update `tabWork Order Operation` woo
		inner join `tabOperation` op on op.name = woo.operation
		set woo.plan_job_cards = op.plan_job_cards, woo.track_time = op.track_time,
			woo.auto_submit_job_card = op.auto_submit_job_card
		where woo.parenttype = 'Work Order'
	""")

	frappe.db.sql("""
		update `tabJob Card` jc
		inner join `tabOperation` op on op.name = jc.operation
		set jc.is_planned = op.plan_job_cards, jc.track_time = op.track_time
	""")

	frappe.db.sql("""
		delete from `tabSingles`
		where doctype = 'Manufacturing Settings'
			and field in ('auto_submit_job_card', 'disable_capacity_planning')
	""")
	frappe.defaults.clear_default("disable_capacity_planning")
	frappe.clear_cache(doctype="Operation")

	frappe.db.set_global(DONE_KEY, 1)
