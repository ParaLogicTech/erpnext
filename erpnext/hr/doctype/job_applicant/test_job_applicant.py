# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase

# test_records = frappe.get_test_records('Job Applicant')


class TestJobApplicant(IntegrationTestCase):
	pass


def create_job_applicant(**args):
	args = frappe._dict(args)
	filters = {
		"applicant_name": args.applicant_name or "_Test Applicant",
		"email_id": args.email_id or "test_applicant@example.com",
	}
	if frappe.db.exists("Job Applicant", filters):
		return frappe.get_doc("Job Applicant", filters)

	job_applicant = frappe.get_doc({
		"doctype": "Job Applicant",
		"status": args.status or "Open",
		**filters,
	})
	job_applicant.save()
	return job_applicant
