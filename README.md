<div align="center">
	<img src="erpnext/public/images/erpnext-logo.svg" height="80">
	<h2>ERPNext</h2>
	<p>ERP made simple</p>
</div>

<div align="center">
	<a target="_blank" href="#license" title="License: GPL v3"><img src="https://img.shields.io/badge/License-GPLv3-success.svg"></a>
	<a target="_blank" href="https://www.python.org/downloads/" title="Python version"><img src="https://img.shields.io/badge/python-%3E=_3.14-success.svg"></a>
	<a href="https://github.com/ParaLogicTech/erpnext/actions/workflows/server-tests.yml"><img src="https://github.com/ParaLogicTech/erpnext/actions/workflows/server-tests.yml/badge.svg?branch=version-16"></a>
	<a href="https://github.com/ParaLogicTech/erpnext/actions/workflows/codeql.yml"><img src="https://github.com/ParaLogicTech/erpnext/actions/workflows/codeql.yml/badge.svg?branch=version-16"></a>
	<a href="https://codecov.io/gh/ParaLogicTech/erpnext"><img src="https://codecov.io/gh/ParaLogicTech/erpnext/branch/version-16/graph/badge.svg"></a>
</div>

> [!NOTE]
> **This is ParaLogic's fork of ERPNext.**
> ERPNext is built by [Frappe Technologies](https://frappe.io) and its community; the original repository is
> [frappe/erpnext](https://github.com/frappe/erpnext). This fork split from ERPNext's development branch at the end of
> 2019 and has been developed separately since. It is not an official ERPNext release and is not supported by Frappe
> Technologies.

ERPNext covers accounting, inventory, manufacturing, sales, purchasing, projects, and HR and payroll. This fork runs
on [ParaLogic's Frappe fork](https://github.com/ParaLogicTech/frappe) (Frappe v16) and is the base of ParaLogic's
industry and client apps.

## Why a fork?

ParaLogic started building on ERPNext in 2018 and sent dozens of pull requests upstream. Frappe couldn't review them
as fast as our clients needed the changes, so at the end of 2019 we began developing ERPNext on our own branch, and it
has grown in its own direction since.

Having our own fork lets us build ways to customise into ERPNext itself. Client and industry apps (Textile,
ParaLogic Auto, …) extend it through hooks and controller subclasses made for them, instead of patching around it, so
their customisations are cleaner, more stable, and keep working as the fork evolves.

We keep adopting good ideas, from upstream ERPNext and from other software such as Microsoft Dynamics, SAP and
QuickBooks, and reimplement them in our own way, to fit how our clients work.

## Highlights

What this fork adds over stock ERPNext, in brief ([FORK.md](FORK.md#features) has the details):

- **Built to be extended**: hooks that let industry and client apps change behaviour without patching.
- **Reports** with up to three grouping levels, and many reports stock ERPNext doesn't have. Automated customer
  statements (receivables and ledger) are coming soon.
- **Financial statement designer**, inspired by Microsoft Dynamics' Management Reporter: build your own statements
  and management reports.
- **Accounts**: Bank Deposit Tool (inspired by QuickBooks), Bank Reconciliation, POS till transfers, Expense Entry,
  Proforma Invoice and Letter of Credit.
- **Tax detail**: item-level tax breakdowns, tax on retail price, Pakistan sales tax fields and FBR/SRB reports.
- **Stock**: global UOM-aware conversions, automatic batch selection, and a cost dependency chain that keeps costing
  consistent when earlier entries change.
- **Transaction Types** and **Item Default Rules** for defaults and controls without per-item setup.
- **Pricing**: a Price List Editor to edit prices across price lists and print them as price lists, a bulk price
  editing tool, cost-based pricing rules (markup on valuation or last purchase rate) and Discount Rules.
- **Manufacturing**: packing into cartons and pallets straight from the Work Order, process loss, stock rejection,
  subcontracting from the Work Order, operating and packaging costs.
- **Carton and pallet traceability**, inspired by SAP's handling units, with packages kept in stock.
- **POS**: cashiers, cash denominations and deferred POS closing.
- **Sales commissions** with late-payment deductions.
- **HR and payroll built in**, instead of the separate HRMS app.
- **Projects as service jobs**: service templates, statuses with transitions, warranty and insurance claims.
- **Split billing** for insurance and other claims: Bill To, co-pay, insurance excess and claim billing.

**[FORK.md](FORK.md)** describes how the fork differs from upstream: its features, modules and DocTypes, upstream
features that aren't here, and the hooks it offers other apps.

## Apps built on this fork

- [ParaLogic CRM](https://github.com/ParaLogicTech/crm): leads, opportunities, territories and sales persons.
  ERPNext requires it.
- [Sales Portal](https://github.com/ParaLogicTech/portal): sales persons and customers browse items with their
  prices and place orders online, in an interface made for mobiles and tablets.
- [Textile](https://github.com/ParaLogicTech/textile): digital printing, coating and pre-treatment of fabric.
- [FBR Integration](https://github.com/ParaLogicTech/fbr_integration): reports tax invoices to Pakistan's Federal Board
  of Revenue through FBR POS and Digital Invoicing.
- ParaLogic Auto: an ERP for auto dealerships and workshops, from vehicle sales to repair orders (private).
- ParaLogic also builds client apps on this fork.

## Installation

Install [bench](https://github.com/frappe/bench), create a bench from ParaLogic's Frappe fork as described in
[its README](https://github.com/ParaLogicTech/frappe), then:

```bash
bench get-app https://github.com/frappe/payments --branch version-16
bench get-app https://github.com/ParaLogicTech/crm --branch version-16
bench get-app https://github.com/ParaLogicTech/erpnext --branch version-16
bench --site <site> install-app erpnext
```

ERPNext requires Payments and [ParaLogic CRM](https://github.com/ParaLogicTech/crm), which holds Lead, Opportunity,
Territory and Sales Person. `version-16` runs on Frappe v16; for Frappe v15, use the `version-15` branch.

## Compatibility

- This fork is not upstream ERPNext v16. Apps written for stock ERPNext, including HRMS, won't work on it, and
  ERPNext's documentation and forum answers often don't match it. Check [FORK.md](FORK.md) and the code.
- Python 3.14+ and Node 24+.

## Support

For support, implementation or other inquiries, contact ParaLogic through [paralogic.io](https://paralogic.io).

## Reporting issues

- **Bugs**: open an issue on [ParaLogicTech/erpnext](https://github.com/ParaLogicTech/erpnext/issues).
- **Security issues**: don't open a public issue. Report them privately through
  [GitHub's private vulnerability reporting](https://github.com/ParaLogicTech/erpnext/security/advisories/new).
  See [SECURITY.md](SECURITY.md).

## Contributing

1. Branch from `version-16` and open a pull request against `version-16` on this repository.
2. Run `pre-commit install` once in your checkout. ruff and ESLint fix what they can and keep the layout you write;
   there is no formatter.
3. Add or update tests: the test suite is maintained and must pass in CI. Run the affected modules on a test site
   with frappe, payments, crm and erpnext installed: `bench --site <site> run-tests --module <dotted.module>`.
4. CI runs the tests in parallel, migrates a site from the base commit to check new patches, and runs Semgrep and
   CodeQL.
5. A pull request that needs an unmerged frappe or crm change names it in its description, on a line of its own:
   "Depends on" followed by the pull request (`ParaLogicTech/frappe` or `ParaLogicTech/crm` and its number, joined
   by `#`). CI then tests against that branch.
6. Commit messages and pull request titles follow [Conventional Commits](https://www.conventionalcommits.org)
   (`fix: …`, `feat: …`).
7. Fill in the "Release notes" section of the pull request template for changes users will notice, in plain words
   for System Managers. Leave it empty for tests, CI and refactors.

ERPNext's [Code of Conduct](CODE_OF_CONDUCT.md) applies here too.

## Releases

Versions are `16.MINOR.PATCH`, numbered by this repository (not upstream ERPNext's). On each day with new merges into
`version-16`, the Prepare Release workflow opens a release pull request:
- a minor release when a merged pull request's title starts with `feat`, a patch release otherwise;
- the merged pull requests' release notes, collected into `erpnext/change_log/v16/v16_MINOR_PATCH.md`. Edit them in
  the release pull request if needed, keeping each item on one line (GitHub's release page shows every line break).
  System Managers see them after their site is updated.

Merging it publishes the [GitHub release](https://github.com/ParaLogicTech/erpnext/releases).

## License

GNU General Public License v3, see [license.txt](license.txt). Copyright for ERPNext remains with Frappe Technologies
Pvt. Ltd. and its contributors; ParaLogic's changes are released under the same license. Third-party code is listed
in [attributions.md](attributions.md).

## Trademark

ERPNext and the ERPNext logo are trademarks of Frappe Technologies Pvt. Ltd., used here to identify the software this
fork is based on. This fork is not affiliated with or endorsed by Frappe Technologies. See Frappe's
[Logo and Trademark Policy](https://github.com/frappe/erpnext/blob/version-15/TRADEMARK_POLICY.md).
