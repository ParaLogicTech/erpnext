# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json

import frappe
from frappe import _, throw
from frappe.model.document import Document
from frappe.utils import add_days, cint, formatdate, getdate


class OverlapError(frappe.ValidationError):
	pass


class HolidayList(Document):
	def validate(self):
		self.validate_days()
		self.total_holidays = len(self.holidays)

	@frappe.whitelist()
	def get_weekly_off_dates(self):
		self.validate_values()
		date_list = self.get_weekly_off_date_list(self.from_date, self.to_date)
		last_idx = max([cint(d.idx) for d in self.get("holidays")] or [0,])
		for i, d in enumerate(date_list):
			ch = self.append("holidays", {})
			ch.description = self.weekly_off
			ch.holiday_date = d
			ch.idx = last_idx + i + 1

	def validate_values(self):
		if not self.weekly_off:
			throw(_("Please select weekly off day"))

	def validate_days(self):
		if self.from_date > self.to_date:
			throw(_("To Date cannot be before From Date"))

		for day in self.get("holidays"):
			if not (getdate(self.from_date) <= getdate(day.holiday_date) <= getdate(self.to_date)):
				frappe.throw(_("The holiday on {0} is not between From Date and To Date").format(formatdate(day.holiday_date)))

	def get_weekly_off_date_list(self, start_date, end_date):
		start_date, end_date = getdate(start_date), getdate(end_date)

		import calendar
		from datetime import timedelta

		from dateutil import relativedelta

		date_list = []
		existing_date_list = []
		weekday = getattr(calendar, (self.weekly_off).upper())
		reference_date = start_date + relativedelta.relativedelta(weekday=weekday)

		existing_date_list = [getdate(holiday.holiday_date) for holiday in self.get("holidays")]

		while reference_date <= end_date:
			if reference_date not in existing_date_list:
				date_list.append(reference_date)
			reference_date += timedelta(days=7)

		return date_list

	def clear_table(self):
		self.set("holidays", [])


@frappe.whitelist()
def get_events(start: str, end: str, filters: str | None = None):
	"""Returns events for Gantt / Calendar view rendering.

	:param start: Start date-time.
	:param end: End date-time.
	:param filters: Filters (JSON).
	"""
	if filters:
		filters = json.loads(filters)
	else:
		filters = []

	if start:
		filters.append(["Holiday", "holiday_date", ">", getdate(start)])
	if end:
		filters.append(["Holiday", "holiday_date", "<", getdate(end)])

	return frappe.get_list("Holiday List",
		fields=["name", "`tabHoliday`.holiday_date", "`tabHoliday`.description", "`tabHoliday List`.color"],
		filters=filters,
		update={"allDay": 1})


def is_holiday(holiday_list, date=None):
	"""Returns true if the given date is a holiday in the given holiday list
	"""
	def generator():
		return frappe.db.get_value("Holiday", filters={"parent": holiday_list, "holiday_date": date}, fieldname="description")

	if not holiday_list:
		return False

	date = getdate(date)
	return frappe.local_cache("is_holiday", (holiday_list, date), generator)


def get_holiday_dates_between(holiday_list, start_date, end_date):
	if not holiday_list:
		return []

	start_date = getdate(start_date)
	end_date = getdate(end_date)

	doc = frappe.get_cached_doc("Holiday List", holiday_list)

	dates = []
	for d in doc.get("holidays"):
		holiday_date = getdate(d.holiday_date)
		if start_date <= holiday_date <= end_date:
			dates.append(holiday_date)

	return sorted(dates)


def adjust_date_for_holidays(date, holiday_list, backward=False):
	if not date:
		return None

	date = getdate(date)
	if not holiday_list:
		return date

	holiday_list_doc = frappe.get_cached_doc("Holiday List", holiday_list)
	holiday_dates = {getdate(d.holiday_date) for d in holiday_list_doc.holidays}

	days = -1 if backward else 1
	while date in holiday_dates:
		date = add_days(date, days)

	return date


def get_default_holiday_list(company):
	if company:
		return frappe.get_cached_value("Company", company, "default_holiday_list")

	return None


def get_holiday_map_from_holiday_lists(holiday_lists, from_date=None, to_date=None):
	holiday_map = frappe._dict()

	date_condition = ""
	if from_date:
		date_condition += " and holiday_date >= %(from_date)s"
	if to_date:
		date_condition += " and holiday_date <= %(to_date)s"

	for holiday_list in holiday_lists:
		if holiday_list:
			args = {"holiday_list": holiday_list, "from_date": from_date, "to_date": to_date}
			holidays = frappe.db.sql_list("""
				select holiday_date
				from `tabHoliday`
				where parent=%(holiday_list)s {0}
				order by holiday_date
			""".format(date_condition), args)

			holiday_map.setdefault(holiday_list, holidays)

	return holiday_map
