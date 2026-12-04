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
  and check permissions as described in [Permission checks](#permission-checks-in-whitelisted-methods).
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

## Permission checks in whitelisted methods

erpnext's `hooks.py` sets `desk_only_whitelist`, so website (portal) users can't call its whitelisted methods. A
method a website user needs is marked `@frappe.whitelist(allow_website=True)` (or `allow_guest=True`), and then checks
like any other. Python calls aren't affected: portal code can still call erpnext's functions.

Any desk user can still call any whitelisted method, and frappe checks only read on the document before a doc method
runs. So each method checks what it returns or changes:

- **Returns a document's data:** read on that document. A mapper (`get_mapped_doc`) checks read on the source itself.
- **Changes a document:** write (or submit/cancel) on it, unless all it does is `save()`/`insert()`/`submit()`, which
  check by themselves. A doc method that writes calls `self.check_permission("write")`.
- **Data about an employee:** read on that Employee.
- **Lookups that fill in a form:** `check_form_permission(<the forms that use it>)` (create or write on one of them).
- **Methods behind a desk page:** `check_page_permission(<page>)`.
- **Dropdown queries** (`doctype, txt, searchfield, start, page_len, filters`): set `doctype` to the table the query
  reads before calling `get_match_cond`/`get_filters_cond`, because the caller chooses that argument. Raw SQL adds
  `get_match_cond(<doctype>)`.
- **Settings with nothing sensitive** (account names, party types, company defaults) need no check. Say so in the
  pull request.

The helpers are in `erpnext/permissions.py`: a `has_…`/`is_…` check and a `check_…` that throws. Apps above erpnext
use them too.

Python code calls plain functions, and clients call APIs. A whitelisted method that only clients call keeps its name
and checks for itself. When Python also needs what it does, the work goes into a plain function that isn't
whitelisted, so Python callers (other methods, a document's own save, background jobs, other apps) never run checks
meant for requests, and the API becomes a wrapper next to it that checks, then calls the plain function. The wrapper
is named for its caller: `<name>_for_form` (a form script, its buttons and doc methods), `<name>_for_page` (a desk
page), `<name>_for_portal` (website users, with `allow_website=True`), `<name>_for_report` (a report's buttons or
filters) or `<name>_api` (external integrations). Python calls a wrapper only when it acts for the user and wants
their check, e.g. Project billing several Sales Orders through `make_sales_invoice_for_form`.

A mapper is the one exception: its plain function takes `ignore_permissions: bool = True` and passes it to
`get_mapped_doc`, and its wrapper passes `False`, so `get_mapped_doc` runs its own read and create checks. Otherwise
don't take an `ignore_permissions` argument, and don't read other flags from `frappe.local.form_dict` or the
arguments: the client controls them. Throw with `frappe.throw(_("…"), exc=frappe.PermissionError)` for custom rules
and `frappe.has_permission(…, throw=True)` for doctypes.
