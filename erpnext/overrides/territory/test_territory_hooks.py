import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.utils import get_fiscal_year

test_dependencies = ["Monthly Distribution"]


class TestTerritoryHooks(IntegrationTestCase):
	def test_targets(self):
		target = {
			"fiscal_year": get_fiscal_year(frappe.utils.nowdate(), company="_Test Company")[0],
			"distribution_id": "_Test Distribution",
		}
		self.assertRaises(frappe.ValidationError, make_territory, targets=[target])

		for field in ("target_qty", "target_alt_uom_qty", "target_amount"):
			territory = make_territory(targets=[{**target, field: 10}])
			self.assertEqual(territory.targets[0].get(field), 10)


def make_territory(**kwargs):
	territory = frappe.get_doc({
		"doctype": "Territory",
		"territory_name": "_Test Territory " + frappe.generate_hash(length=8),
		"parent_territory": "All Territories",
	})
	territory.update(kwargs)
	territory.insert()
	return territory
