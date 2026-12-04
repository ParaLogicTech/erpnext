# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

# import frappe
from erpnext.accounts.report.customer_payment_ageing.customer_payment_ageing import PaymentAgeingReport
from erpnext.permissions import check_gl_report_permission


def execute(filters=None):
	check_gl_report_permission()

	return PaymentAgeingReport("Supplier", filters).run()
