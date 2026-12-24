# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


from datetime import date

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, get_last_day, getdate, today

from erpnext.buying.doctype.supplier_scorecard.supplier_scorecard import (
	get_scorecard_date,
	get_timeline_data,
	make_all_scorecards,
)
from erpnext.buying.doctype.supplier_scorecard_period.supplier_scorecard_period import (
	make_supplier_scorecard as make_scorecard_period,
)
from erpnext.tests.utils import get_user_without_roles

test_dependencies = ["Supplier Group"]

SUPPLIER = "_Test Scorecard Supplier"
QUALITY_CRITERIA = "_Test Quality"


class TestSupplierScorecard(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_supplier_scorecard")
		self.addCleanup(frappe.db.rollback, save_point="before_test_supplier_scorecard")

	def test_score_and_standing(self):
		scorecard = make_scorecard()
		# without periods a supplier scores full marks
		self.assertEqual((scorecard.supplier_score, scorecard.status), (100, "Excellent"))

		older = make_period(scorecard, add_days(today(), -20), add_days(today(), -11))
		latest = make_period(scorecard, add_days(today(), -10), add_days(today(), -1))

		def set_scores(latest_score, older_score):
			frappe.db.set_value("Supplier Scorecard Period", latest.name, "total_score", latest_score)
			frappe.db.set_value("Supplier Scorecard Period", older.name, "total_score", older_score)
			scorecard.reload()
			scorecard.save()
			return scorecard.supplier_score, scorecard.status

		# the weighting function counts the latest period in full and the one before at 11/12
		self.assertEqual(set_scores(40, 100), (68.7, "Average"))
		self.assertEqual(frappe.db.get_value("Supplier", SUPPLIER, ["prevent_pos", "prevent_rfqs"]), (0, 0))

		self.assertEqual(set_scores(0, 30), (14.3, "Very Poor"))
		self.assertEqual(frappe.db.get_value("Supplier", SUPPLIER, ["prevent_pos", "prevent_rfqs"]), (1, 1))

	def test_periods_created_since_the_supplier_was_added(self):
		# added on a month's last day, so its first period is that one day
		first_day = getdate(get_last_day(add_months(today(), -4)))
		make_supplier()
		frappe.db.set_value("Supplier", SUPPLIER, "creation", first_day)

		scorecard = make_scorecard()
		periods = frappe.get_all("Supplier Scorecard Period", {"scorecard": scorecard.name, "docstatus": 1},
			["start_date", "end_date"], order_by="start_date")

		# one per whole month that has ended
		expected, start = [], first_day
		while get_last_day(start) <= getdate(today()):
			expected.append((start, get_last_day(start)))
			start = add_days(get_last_day(start), 1)
		self.assertEqual([(d.start_date, d.end_date) for d in periods], expected)
		self.assertEqual(make_all_scorecards(scorecard.name), 0)

	def test_period_end_dates(self):
		start = date(2026, 3, 2)
		self.assertEqual(get_scorecard_date("Per Week", start), date(2026, 3, 8))
		self.assertEqual(get_scorecard_date("Per Month", start), date(2026, 3, 31))
		self.assertEqual(get_scorecard_date("Per Year", start), date(2027, 3, 1))

	def test_timeline_data(self):
		scorecard = make_scorecard()
		period = make_period(scorecard, add_days(today(), -3), add_days(today(), -1))

		timeline = get_timeline_data("Supplier Scorecard", scorecard.name)["timeline_data"]
		self.assertEqual(list(timeline.values()), [period.total_score] * 3)

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_timeline_data, "Supplier Scorecard", scorecard.name)

	def test_create_scorecard(self):
		delete_test_scorecards()
		my_doc = make_supplier_scorecard()
		doc = my_doc.insert()
		self.assertEqual(doc.name, valid_scorecard[0].get("supplier"))

	def test_criteria_weight(self):
		delete_test_scorecards()
		my_doc = make_supplier_scorecard()
		for d in my_doc.criteria:
			d.weight = 0
		self.assertRaises(frappe.ValidationError, my_doc.insert)


def make_supplier():
	if not frappe.db.exists("Supplier", SUPPLIER):
		frappe.get_doc({
			"doctype": "Supplier",
			"supplier_name": SUPPLIER,
			"supplier_group": "_Test Supplier Group",
		}).insert()


def make_quality_criteria():
	if not frappe.db.exists("Supplier Scorecard Criteria", QUALITY_CRITERIA):
		frappe.get_doc({
			"doctype": "Supplier Scorecard Criteria",
			"criteria_name": QUALITY_CRITERIA,
			"max_score": 100,
			"formula": "({total_accepted_items} / {total_received_items} * 100) if {total_received_items} > 0 else 100",
		}).insert()


def make_scorecard(period="Per Month"):
	make_supplier()
	make_quality_criteria()
	standing_fields = ("standing_name", "standing_color", "min_grade", "max_grade", "prevent_pos", "prevent_rfqs",
		"warn_pos", "warn_rfqs", "notify_supplier", "notify_employee")
	return frappe.get_doc({
		"doctype": "Supplier Scorecard",
		"supplier": SUPPLIER,
		"period": period,
		"weighting_function": valid_scorecard[0]["weighting_function"],
		"standings": [{f: d[f] for f in standing_fields} for d in valid_scorecard[0]["standings"]],
		"criteria": [{"criteria_name": QUALITY_CRITERIA, "weight": 100}],
	}).insert()


def make_period(scorecard, start_date, end_date, submit=True):
	period = make_scorecard_period(scorecard.name)
	period.start_date = start_date
	period.end_date = end_date
	period.insert()
	if submit:
		period.submit()
	return period


def make_supplier_scorecard():
	my_doc = frappe.get_doc(valid_scorecard[0])

	# Make sure the criteria exist (making them)
	for d in valid_scorecard[0].get("criteria"):
		if not frappe.db.exists("Supplier Scorecard Criteria", d.get("criteria_name")):
			d["doctype"] = "Supplier Scorecard Criteria"
			d["name"] = d.get("criteria_name")
			my_criteria = frappe.get_doc(d)
			my_criteria.insert()
	return my_doc


def delete_test_scorecards():
	my_doc = make_supplier_scorecard()
	if frappe.db.exists("Supplier Scorecard", my_doc.name):
		# Delete all the periods, then delete the scorecard
		frappe.db.sql("""delete from `tabSupplier Scorecard Period` where scorecard = %(scorecard)s""", {"scorecard": my_doc.name})
		frappe.db.sql("""delete from `tabSupplier Scorecard Scoring Criteria` where parenttype = 'Supplier Scorecard Period'""")
		frappe.db.sql("""delete from `tabSupplier Scorecard Scoring Standing` where parenttype = 'Supplier Scorecard Period'""")
		frappe.db.sql("""delete from `tabSupplier Scorecard Scoring Variable` where parenttype = 'Supplier Scorecard Period'""")
		frappe.delete_doc(my_doc.doctype, my_doc.name)


valid_scorecard = [
	{
		"standings": [
			{
				"min_grade": 0.0, "name": "Very Poor",
				"prevent_rfqs": 1,
				"notify_supplier": 0,
				"doctype": "Supplier Scorecard Standing",
				"max_grade": 30.0,
				"prevent_pos": 1,
				"warn_pos": 0,
				"warn_rfqs": 0,
				"standing_color": "Red",
				"notify_employee": 0,
				"standing_name": "Very Poor",
				"parenttype": "Supplier Scorecard",
				"parentfield": "standings",
			},
			{
				"min_grade": 30.0,
				"name": "Poor",
				"prevent_rfqs": 1,
				"notify_supplier": 0,
				"doctype": "Supplier Scorecard Standing",
				"max_grade": 50.0,
				"prevent_pos": 0,
				"warn_pos": 0,
				"warn_rfqs": 0,
				"standing_color": "Red",
				"notify_employee": 0,
				"standing_name": "Poor",
				"parenttype": "Supplier Scorecard",
				"parentfield": "standings",
			},
			{
				"min_grade": 50.0,
				"name": "Average",
				"prevent_rfqs": 0,
				"notify_supplier": 0,
				"doctype": "Supplier Scorecard Standing",
				"max_grade": 80.0,
				"prevent_pos": 0,
				"warn_pos": 0,
				"warn_rfqs": 0,
				"standing_color": "Green",
				"notify_employee": 0,
				"standing_name": "Average",
				"parenttype": "Supplier Scorecard",
				"parentfield": "standings",
			},
			{
				"min_grade": 80.0,
				"name": "Excellent",
				"prevent_rfqs": 0,
				"notify_supplier": 0,
				"doctype": "Supplier Scorecard Standing",
				"max_grade": 100.0,
				"prevent_pos": 0,
				"warn_pos": 0,
				"warn_rfqs": 0,
				"standing_color": "Blue",
				"notify_employee": 0,
				"standing_name": "Excellent",
				"parenttype": "Supplier Scorecard",
				"parentfield": "standings",
			},
		],
		"prevent_pos": 0,
		"period": "Per Month",
		"doctype": "Supplier Scorecard",
		"warn_pos": 0,
		"warn_rfqs": 0,
		"notify_supplier": 0,
		"criteria": [
			{
				"weight": 100.0,
				"doctype": "Supplier Scorecard Scoring Criteria",
				"criteria_name": "Delivery",
				# used when make_supplier_scorecard creates the criteria
				"max_score": 100.0,
				"formula": "(({cost_of_on_time_shipments} / {tot_cost_shipments}) if {tot_cost_shipments} > 0 else 1 )* 100 ",
			},
		],
		"supplier": "_Test Supplier",
		"name": "_Test Supplier",
		"weighting_function": "{total_score} * max( 0, min ( 1 , (12 - {period_number}) / 12) )",
	},
]
