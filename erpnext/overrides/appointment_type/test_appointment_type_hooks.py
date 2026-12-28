import frappe
from crm.crm.doctype.appointment_type.test_appointment_type import make_appointment_type
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate

from erpnext.hr.doctype.holiday_list.test_holiday_list import make_holiday_list


class TestAppointmentTypeHooks(IntegrationTestCase):
	def test_holidays(self):
		holiday = add_days(getdate(), 3)
		holiday_list = make_holiday_list(
			"_Test Appointment Holiday List",
			from_date=getdate(),
			to_date=add_days(getdate(), 10),
			holiday_dates=[{"holiday_date": holiday, "description": "_Test Holiday"}],
		).name

		appointment_type = make_appointment_type(holiday_list=holiday_list)
		self.assertTrue(appointment_type.is_holiday(holiday))
		self.assertFalse(appointment_type.is_holiday(add_days(holiday, 1)))
		self.assertEqual(appointment_type.get_holidays(getdate(), add_days(getdate(), 10)), [holiday])
		self.assertEqual(appointment_type.get_holidays(add_days(holiday, 1), add_days(getdate(), 10)), [])

		# Without its own list, the company's default list applies
		frappe.db.set_value("Company", "_Test Company", "default_holiday_list", holiday_list)
		appointment_type = make_appointment_type(company="_Test Company")
		self.assertEqual(appointment_type.get_holidays(getdate(), add_days(getdate(), 10)), [holiday])

		# Without either, no holidays (new documents may get the user's default company, so clear it)
		appointment_type = make_appointment_type()
		appointment_type.company = None
		self.assertFalse(appointment_type.is_holiday(holiday))
		self.assertEqual(appointment_type.get_holidays(getdate(), add_days(getdate(), 10)), [])
