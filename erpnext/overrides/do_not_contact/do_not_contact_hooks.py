import frappe
from crm.crm.do_not_contact import get_blocked_party_recipients, get_parties


def get_blocked_recipients(message):
	"""Hook for frappe.utils.blocked_recipients"""
	return get_blocked_party_recipients("Customer", message, get_more_parties=get_customers_of_leads)


def get_customers_of_leads(message, doc):
	leads, _other_leads = get_parties("Lead", message, doc)
	if not leads:
		return []

	return frappe.get_all("Lead", filters={"name": ["in", list(leads)], "customer": ["is", "set"]}, pluck="customer")
