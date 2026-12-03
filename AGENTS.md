# Agent instructions

This repository is **ParaLogic's fork of ERPNext**. It split from ERPNext's development branch at the end of 2019 and
upstream hasn't been merged in since, so it is **not upstream ERPNext v15**, even though the branch is `version-15`.
It runs on [ParaLogic's Frappe fork](https://github.com/ParaLogicTech/frappe), not stock Frappe.

## Read FORK.md first

[FORK.md](FORK.md) describes how the fork differs from upstream: modules (HR and Vehicles here, CRM in the crm app),
the DocTypes it adds, upstream features it doesn't have, and the hooks it offers other apps. ERPNext's documentation,
forum answers and your own knowledge of ERPNext describe upstream and often don't match: field names, APIs and file
locations differ. Read the code in this repository before relying on any of them.

## Where it sits

frappe fork → payments, crm → **erpnext** → textile, automotive, fbr_integration, portal and client apps.
Dependencies point downward:

- erpnext may import from frappe, payments and crm (`crm.crm.*`: Territory, Sales Person, Lead, Opportunity, …),
  never from an app above it.
- Apps above extend erpnext through `override_doctype_class` (subclasses of erpnext's controllers), `doc_events` and
  the hooks listed in FORK.md. Before changing a controller method, a hook's name or arguments, or a mapper, check
  how those apps use it.
- Put generic ERP behaviour here; industry- or client-specific behaviour belongs in the app above.

## Rules for changes

- **Branch** from `version-15` and target `version-15` in pull requests.
- **Style**: tabs and double quotes. ruff `check --fix` and ESLint (with ESLint Stylistic) fix code but don't
  reformat it, so line breaks are the author's choice (aim for 120 characters). Hug brackets, put `and`/`or` at the
  start of a continued line, and add a trailing comma after the last item of a multi-line call, list or dict.
- **Tests**: the test suite is maintained and CI must pass. Add or update tests for every change, and run the affected
  modules with `bench --site <test-site> run-tests --module <dotted.module>` on a site with frappe, payments, crm and
  erpnext installed and `developer_mode` off. Leftover data on a reused local site can cause failures that CI's fresh
  sites don't have: CI is the reference.
- **Patches** go in `erpnext/patches.txt` and must be idempotent. Keep old patches: they are migration history. CI
  migrates a site from the base commit to check new ones.
- **Whitelisted methods**: new or changed ones get type hints that match what callers send (frappe validates them),
  and check permissions.
- **SQL**: pass values as query parameters, never formatted into the query. Semgrep and CodeQL check pull requests.
- **DocType changes**: save through the Desk or `bench console` in developer mode, which exports the JSON. Don't
  hand-edit DocType JSON.
- **Cross-repo changes**: a pull request that needs an unmerged frappe or crm change names that pull request in its
  description on a "Depends on" line; CI tests against its branch.
- **FORK.md**: update it in the same pull request when a change adds or removes a module or main DocType, or adds or
  changes a hook other apps use.
- **Commit messages** follow Conventional Commits (`fix: …`, `feat: …`, `docs: …`), one subject line.
- **No customer details**: don't name clients or quote client data in code, comments, commits or pull requests.
  Describe cases generically.
