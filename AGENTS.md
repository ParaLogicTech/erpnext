# Agent instructions

This repository is **ParaLogic's fork of ERPNext**. It split from ERPNext's development branch at the end of 2019 and
upstream hasn't been merged in since, so it is **not upstream ERPNext v16**, even though the branch is `version-16`.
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

- **Branch** from `version-16` and target `version-16` in pull requests. A change that also applies to v15 goes to
  `version-15` first and reaches `version-16` with the next forward merge.
- **Style**: tabs and double quotes. ruff `check --fix` and ESLint (with ESLint Stylistic) fix code but don't
  reformat it, so line breaks are the author's choice (aim for 120 characters). Hug brackets, put `and`/`or` at the
  start of a continued line, and add a trailing comma after the last item of a multi-line call, list or dict. When a
  call or signature gets too long for one line, put each argument or parameter on its own line. JS: semicolons,
  `function()` (no space), `{key: value}` (no spaces inside braces), `(x) =>`. More in [Conventions](#conventions).
- **Tests**: the test suite is maintained and CI must pass. Add or update tests for every change in behaviour, and
  run the affected modules with `bench --site <test-site> run-tests --module <dotted.module>` on a site with frappe,
  payments, crm and erpnext installed and `developer_mode` off. Leftover data on a reused local site can cause
  failures that CI's fresh sites don't have: CI is the reference. A test goes in the test module of the DocType that
  owns the method (dropdown queries in `controllers/tests/test_queries.py`). For an expected stock validation error
  use `assert_raises_and_rollback`, and never call `frappe.db.rollback()` inside a test class.
- **Sensitive changes**: changes to the stock ledger or general ledger, and refactors, need tests that compare values
  before and after: write them first and check they pass on the old code.
- **Patches** go in `erpnext/patches.txt` and must be idempotent. Keep old patches, including ones no longer listed in
  `patches.txt`: they are migration history, even when they no longer match today's schema. Only a patch whose
  imports fail gets fixed (point it at the new location) or removed, file and `patches.txt` entry together. CI
  migrates a site from the base commit to check new ones. Verify them with `migrate`, not unit tests. Work needed
  before model sync whose follow-up needs new columns is split into a `[pre_model_sync]` and a `[post_model_sync]`
  patch that hand over through `frappe.db.set_global`.
- **Whitelisted methods**: new or changed ones get type hints that match what callers send (frappe validates them; see
  [frappe's guide](https://github.com/ParaLogicTech/frappe/blob/version-16/AGENTS.md#type-hints-on-whitelisted-methods)),
  and check permissions as described in [Permission checks](#permission-checks-in-whitelisted-methods).
- **SQL**: pass values as query parameters, never formatted into the query. Semgrep and CodeQL check pull requests.
- **DocType changes**: save through the Desk or `bench console` in developer mode, which exports the JSON. Don't
  hand-edit DocType JSON. Run `bench --site <site> migrate` before inspecting or saving anything stored as JSON
  (DocTypes, Reports, Print Formats, Workspaces, …): saving from an out-of-date database exports the old version and
  undoes newer changes in the repo.
- **Cross-repo changes**: a pull request that needs an unmerged frappe or crm change names that pull request in its
  description on a "Depends on" line; CI tests against its branch.
- **FORK.md**: update it in the same pull request when a change adds or removes a module or main DocType, or adds or
  changes a hook other apps use.
- **Commit messages** follow Conventional Commits (`fix: …`, `feat: …`, `docs: …`), one subject line. So do pull
  request titles: `feat` makes the next release a minor one, anything else a patch.
- **Release notes**: a pull request users will notice fills in the template's "Release notes" section with one short
  sentence for System Managers on what they'll notice, no code names. Leave it empty for tests, CI and refactors.
  Outside a release pull request, don't edit `__version__` or `erpnext/change_log/`: the Prepare Release workflow
  writes them (see README "Releases").
- **No customer details**: don't name clients or quote client data in code, comments, commits or pull requests.
  Describe cases generically.

## Conventions

- **Comments**: minimal. Most code needs none. Add one short line only where a reader would otherwise get it wrong
  (a workaround, a trap, why an override exists), saying why, not what. Don't restate the code, repeat a comment, or
  describe the change: that belongs in the pull request.
- **Names**: name functions for what they do (`set_default_dimensions`, not `update_dimension`). A variable means what
  its name says: don't fold extra conditions into it (`has_company` stays "has a company field"). Put hardcoded
  exceptions in a short, named list (`exclude_doctypes`) so they can be extended. Use the words the fork already uses
  ("Pricing Rule", "free item"). In shared code or on a shared DocType, a feature's functions and fields carry its
  name: `post_stock_accounting_adjustments`, not `post_adjustments`.
- **Existing helpers**: search for one before writing it, also under a similar name.
- **Behaviour that differs per DocType**: a method on the base controller with the usual answer, overridden in the
  DocTypes that differ, instead of checking `doc.doctype` in shared code.
- **Module layout**: classes first, module-level functions below them. A function goes below the code that calls it
  (`validate_budget_against` above `get_budget_against_doctypes`).
- **Status updates**: a document that affects another's status notifies it, and the other document decides and sets
  its own status. The caller doesn't dictate it.
- **Multi-line calls**: assign a multi-line query or `get_all` result to a variable before passing it on.
- **Conditions**: one early return per reason (`if (is_excluded) return;`), and plain conditions like
  `!a && !b && !c` over `!(a || b || c)`. Don't add flags or options for hypothetical future cases.
- **Lists of similar calls** (e.g. the `update_*(bootinfo)` calls in `boot_session`): keep the list's order when
  adding one, alphabetical where it already is.
- **Rounding**: always `flt(value, precision)` (Python `frappe.utils.flt`, JS global `flt`), never `round()` or
  `Math.round()`. Python's `round()` uses banker's rounding, so client and server results would differ.
- **Division**: guard any divisor that can be 0 or empty (qty, exchange or conversion rates, totals), with a fallback
  that fits the case, usually 0: `amount / qty if qty else 0`, `qty ? amount / qty : 0`. An exchange rate is 0 until
  the user enters it when none is on record for the date.
- **Reads after waiting for a lock**: a transaction's normal reads keep showing the database as it was at its first
  read. Read with a lock what another user may have changed since. Don't count on MariaDB's "Record has changed" error:
  it depends on a server setting.
- **Lock little**: a locking read also locks rows it only scans, so give it an index that finds just the rows it needs.
  When a feature's transactions have to run one at a time, lock a row of its own (e.g. its setting), not Company or
  another shared record.
- **JS**: loops are `for (let x of list)`, not `.forEach()`. New code uses `this` and arrow callbacks; `let me = this`
  is the old style, fine where it's already used.
- **Form scripts** (`frappe.ui.form.on` objects and controller classes):
  - Handler order: lifecycle events first (`setup`, `onload`, `refresh`, then the helpers `refresh` uses such as
    `setup_buttons` or `setup_dashboard`), then field triggers. `company` is the first field trigger.
  - A blank line between handlers.
  - Inside a handler, set values first, then UI work (`set_dynamic_labels`, `toggle_display_*`, `hide_unhide_fields`)
    and async calls whose results update the form. Setup calls go first in `onload`.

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
  Stock lookups that many forms share (Bin details, serial nos, batch qty) take the asking form's DocType from the
  client instead: `check_doctype_read_permission(doctype)` (read on it).
- **Methods behind a desk page:** `check_page_permission(<page>)`.
- **Methods behind a report's buttons:** `check_report_permission(<report>)` (allowed to run the report), plus
  the checks above for what they change.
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
