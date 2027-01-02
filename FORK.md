# How this fork differs from upstream ERPNext

This fork split from ERPNext's `develop` branch at the end of 2019, between v12 and v13, and upstream hasn't been
merged in since. It runs on [ParaLogic's Frappe fork](https://github.com/ParaLogicTech/frappe) (Frappe v15), which is
why the branch is called `version-15`, but its code is not upstream ERPNext v15. Most files differ, so this file
doesn't list every change: it describes the differences by area. When it doesn't cover something, read the code
here rather than ERPNext's documentation.

To compare a file or folder with upstream:

```bash
git fetch https://github.com/frappe/erpnext version-15
git diff FETCH_HEAD version-15 -- <path>
```

## Features

What the fork adds over stock ERPNext, by area. Its hooks for other apps are listed
under [Hooks for other apps](#hooks-for-other-apps).

### Financial reporting
- **Account Groups** are a report designer for financial statements, inspired by Microsoft Dynamics' Management
  Reporter: rows of accounts, sub-groups, formulas with variables, section totals and formatting.
- Summarized Balance Sheet, Profit and Loss, Cash Flow and Statement of Changes in Equity, Fixed Assets Statement and
  Financial Ratios are built from them; the General Ledger can be filtered by Account Group.
- Up to three **Group By** levels in about twenty reports, including General Ledger, Accounts Receivable and
  Payable, Gross Profit, Sales and Purchase Details, Stock Ledger, Stock Projected Qty, Salary Register and
  Production Register.
- Further reports: customer and supplier payment ageing, sales, purchase and claim items to be billed, Unbilled
  Stock Balance, Monthly Trial Balance, Sales Tax Summary, and Pakistan's FBR sales tax, FBR advance tax and SRB
  service tax reports.
- **User Permissions in reports**: reports apply them in their own queries, so totals and charts are restricted
  too. Reports built from ledgers (GL Entry, Stock Ledger Entry, Bin) go by the ledger's fields: company, account,
  cost center, warehouse and project. An Accounting Dimension's **Apply User Permissions** adds the dimension.

### Accounts and payments
- **Bank Deposit Tool**, inspired by QuickBooks: deposit undeposited receipts together, with adjustments and deposit
  voucher numbers; and **Bank Reconciliation**, kept from older ERPNext and reworked here.
- **POS**: cashiers, cash denominations at opening and closing, a closing entry that transfers the till balance to
  each mode of payment's account, and POS payments recorded when the cashier's POS wasn't open (deferred POS
  closing).
- **Expense Entry**: record many expense bills in one document, with tax, project and cost centre per bill, and
  post and pay them in one go.
- **Proforma Invoice**: made from Sales Orders, Delivery Notes or Projects, and turned into a Sales Invoice later.
- **Freezing accounts** per company, with a Freeze Accounts button on Company that asks for a reason and has its own
  role in Accounts Settings. It covers stock vouchers too. Upstream v15 has one date for all companies in Accounts
  Settings, and a separate one in Stock Settings.
- **Stock Accounting Adjustments**: Journal Entries that post what a stock transaction's own accounting entries should
  have, when those are in a closed or frozen period. Users with a role set in Accounts Settings post them automatically
  for Sales Invoices whose cost a Stock Reconciliation changes, and for every stock voucher whose cost a Landed Cost
  Voucher or Purchase Invoice changes, on the date of that transaction. They can also post them for any stock voucher
  from the Stock and Account Value Comparison report, which also compares invoices with the deliveries they bill.
  Once the role is set, only its users can post other Journal Entries to stock accounts.
- **Stock Accounting Repost**: when a stock transaction changes the cost of more vouchers than a limit in Accounts
  Settings, their accounting entries are updated in the background, one voucher at a time. This list shows those still
  waiting and those that failed, and accounts can't be frozen or closed until they are done.
- **Letter of Credit**, advances on Landed Cost Vouchers, goodwill customers and accounts, and card types on
  payments.
- **Sales commissions**: commission categories, commission withheld while an invoice is unpaid, and deductions for
  late payment.

### Pricing and taxes
- **Price List Editor** (the Item Prices report): edit item prices across price lists and print them as price
  lists, comparing price lists (with ratios) and showing BOM rates and pricing rules alongside; **Bulk Price Update**
  to edit prices in bulk.
- **Cost-based pricing rules**: the selling rate from the valuation rate, the last purchase rate, or the higher of the
  two, plus a margin.
- **Discount Rules**: maximum discount by role, user, item, item group, brand or customer.
- Pricing rules with mix and match, recursive free quantity, and rules that can't be ignored; Price List
  Settings.
- Item-level tax breakdowns (tax-exclusive and tax-inclusive rates and amounts, totals before and after discount),
  retail price lists and tax on the retail price.
- Pakistan tax fields: STRN and CNIC on parties and transactions, sales tax invoice numbers, income tax status.

### Stock
- Global UOM-aware conversions: a conversion graph between units on the item, and an alternative unit of measure
  on every transaction.
- Automatic batch selection on deliveries, stock entries and packing.
- Warehouse users and roles.
- **Cost dependency chain** (stock ledger dependencies): the cost of manufactured, repacked and packed goods is
  worked out from the stock they consumed, so costing stays consistent when an earlier entry changes.
- Customer-provided materials and consumed-materials tracking on Stock Entry.
- **Stock reordering by area**, replacing ERPNext's per-warehouse reorder levels and daily automatic Material
  Requests. A **Reorder Area** plans over a warehouse group (with excluded warehouses and item filters) and receives
  into one warehouse. A **Reorder Policy** sets movement classes by picks, safety stock, extra cover by unit cost and
  default lead times. Monthly **Item Reorder Plans** hold each item's forecast and reorder and max levels (in purchase
  packs smaller than a stock unit); the Item Reorder Status and Summary reports compare them with live stock, and a
  **Reorder Proposal** turns what's needed into Material Requests per request type. Supplier lead times and default
  suppliers come from the Supplier Lead Time and Item Default Supplier reports.
- Projected qty follows transfers between warehouses: a transfer request is outgoing at its source warehouse, and
  stock sent with Send to Warehouse counts at its target until received (Bin In Transit Qty, negative in the transit
  warehouse), so totals across warehouses don't count it twice.
- Bin Packed Qty: how much of the stock in a warehouse is in packages, shown in Stock Projected Qty.
- Packages for external customers with no open Sales Order (packed without one, or for an order that is Closed or
  delivered) are taken out of projected qty (Bin Packed for Customers), like stock reserved by an open order.
- Bin Expired Qty: loose stock of batches past their expiry date. It stays in stock but is taken out of projected and
  available qty, and counts as used up in reorder planning's status and cover. Updated with stock movements, when a
  batch's expiry date changes and by a daily job.
- Available Qty on sales documents, Material Requests and bundled items: in stock, less what open orders, other
  customers' packages, production and subcontracting hold, with the document's own orders and its customer's
  packages added back. Stock Projected Qty shows it for a customer or document, with Pickable Qty (loose stock and
  packages that aren't someone else's). Update Qty from Availability on Delivery Notes shares only loose stock that
  isn't expired, unless the Transaction Type allows expired stock.

### Orders
- % completed (billed and returned), packed and billed, with packing and billing statuses, on orders.
- Customer credit balance, limit and outstanding amount on the Sales Order; a return can reopen the order's quantity
  so it is delivered again.

### Defaults and controls
- **Transaction Types**: per-type defaults and controls (accounts, required and disallowed documents, billing).
- **Item Default Rules**: default warehouse, price list, cost centre, supplier and terms by item group, brand, source
  or transaction, instead of per item.
- **Item Source** and naming formats for variant item codes and names.

### Manufacturing
- **Carton and package integration**: Work Orders pack their output into cartons and pallets (see Packing and
  traceability), producing into the work-in-progress warehouse and packing into the finished-goods warehouse.
- **Stock rejection**: rejected quantities are moved to a rejected warehouse and tracked on the Work Order, alongside
  reconciled quantities.
- Process loss against operations.
- **Job Card settings per Operation**: planning Job Cards ahead, time tracking and auto submit are set on each
  Operation and copied onto Work Order operations and Job Cards, instead of site-wide in Manufacturing Settings.
- Subcontracting from the Work Order.
- Operating, packaging and additional costs per unit in the BOM and Work Order; production warehouses and settings
  from Item Default Rules.

### Packing and traceability
Inspired by SAP's handling units.

- **Packing Slips are stock documents**: packed goods move into a package, packaging material is consumed from stock,
  and each package carries its net, tare and gross weight.
- **Cartons and pallets**: cartons are packed into pallets, with **Package Types** defining packaging materials.
  Packages can be unpacked, or reassigned to another customer.
- Work Orders and Sales Orders pack straight into cartons and pallets (including bulk carton packing), and Delivery
  Notes and Sales Invoices are made from packages.

### HR and payroll
- Employees, attendance, check-ins (with device location), shifts, leave, payroll, salary structures, loans, expense
  claims, appraisals and training, with reports such as the Employee Checkin Sheet and employee receivables.

### Projects and service
- **Service Templates** with categories, items, consumables and tasks; Project Statuses with allowed transitions.
- Billing and delivery status, warranty claims and Service Warranty, and insurance details (company, surveyor,
  policy and loss numbers) on projects.

### Billing
- **Bill To**: a Quotation, Sales Order or Sales Invoice can be billed to a different party than the customer.
- **Insurance split billing** on Projects: the customer pays the co-pay (depreciation on replaced parts, either the
  depreciation amount only or the amount after it, and any underinsurance) and the insurance excess on their own
  invoices; the insurer pays the rest.
- **Claim billing**: claimed rows go to whoever pays for them, such as the manufacturer for warranty claims, through
  the Claim Items to be Billed report. Claim customers can come from pricing rules or the project.
- One invoice can bill several projects.
- **Cash billing** customers, and options to allow invoices without a Sales Order or Delivery Note per customer.

## Modules

- **HR** stays in ERPNext: employees, attendance and check-ins, leave, shifts, payroll, salary structures, loans,
  expense claims, appraisals and training. Upstream moved HR to the separate HRMS app, which doesn't work with this
  fork.
- **Vehicles**: vehicle masters (Vehicle, colours, interiors, model years, plate regions, vehicle log) that ParaLogic's
  automotive app builds on.
- **CRM** isn't here: Lead, Opportunity, Campaign, Appointment, Contract, Territory, Sales Person, Call Log and SMS
  Center live in [ParaLogic CRM](https://github.com/ParaLogicTech/crm), which ERPNext requires and imports from
  (`crm.crm.*`).

## Added by ParaLogic

The main DocTypes this fork adds (child tables left out):

- **Accounts**: Proforma Invoice, Expense Entry, Letter of Credit, Bank Deposit Tool, Transaction Type, Discount
  Rule, Account Group (the financial statement designer), Account Type, Payment Card Type.
- **Selling**: Sales Commission Category, Insurance Surveyor and Insurance Surveyor Company.
- **Stock**: Package Type, Bulk Price Update, Price List Settings; packages, packaging materials and unpacking on
  Packing Slip; Item Movement Class, Reorder Policy, Reorder Area, Item Reorder Plan and Reorder Proposal.
- **Setup**: Item Default Rule, Item Source, Order Picker, Transporter.
- **Projects**: Service Template and its categories, Project Status, Service Warranty, Claim Billing Type.

Core documents also carry many fork-only fields, for example on Sales Invoice: *Bill To*, claim billing,
depreciation and underinsurance, insurance details, item-level tax breakdowns and retail price totals, transaction
type and branch.

## Regional code

Regional setup and reports are kept for Pakistan, the United Arab Emirates, Saudi Arabia and the United States.
India's (GST, e-Way Bill, C-Form, Tax Withholding (TDS) and Lower Deduction Certificate), Italy's (e-invoicing),
France's, Germany's and Turkey's were removed.
`erpnext.allow_regional` and the `regional_overrides` hook stay for country-specific overrides.

## Upstream v15 features not in this fork

Upstream added these after the split; they aren't here, or the fork does the same job its own way:

- **Accounts**: Payment Ledger, Repost Accounting Ledger, POS Invoice (POS sales are Sales Invoices here), Dunning,
  Process Statement of Accounts, Cost Center Allocation, Ledger Merge, deferred accounting and subscription
  processing.
- **Stock**: Serial and Batch Bundle, Stock Reservation, Inventory Dimension, Putaway Rule, Shipment, Repost Item
  Valuation. Item reorder levels (the Item Reorder table), automatic Material Requests from them and the Itemwise
  Recommended Reorder Level report were removed: stock reordering by area replaces them. The target warehouse on
  Sales Orders, Delivery Notes and Sales Invoices, and sample retention, were removed too.
- **Manufacturing**: the Subcontracting module (Subcontracting Order and Receipt; this fork subcontracts from the
  Work Order), BOM Creator, Plant Floor, Downtime Entry.
- **Assets**: Asset Capitalization and Asset Depreciation Schedule.
- **Other**: Telephony, EDI, Bulk Transaction, and upstream's CRM module (see above).

## Hooks for other apps

Apps above ERPNext (textile, automotive, client apps) change its behaviour through hooks it calls, instead of
patching it. The main ones:

- **Document mapping**: `update_<target>_from_<source>_mapper` (for example
  `update_delivery_note_from_sales_order_mapper`, `update_sales_invoice_from_delivery_note_mapper`), plus
  `postprocess_*` hooks for packing.
- **Item details and pricing**: `get_item_details`, `get_item_details_process_args`, `stock_entry_get_item_details`,
  `packing_slip_get_item_details`, `get_price_list_rate`, `get_force_applies_to_fields`.
- **Item, customer and default rules**: `update_item_override_fields`, `update_customer_override_fields`,
  `update_item_default_rule_item_filter_fields`, `update_item_default_rule_transaction_filter_fields`,
  `item_cant_change_fields_based_on_*`.
- **Manufacturing**: `update_work_order_default_settings`, `update_work_order_on_create`, `update_job_card_on_create`,
  `update_stock_entry_from_work_order`.
- **Order trackers**: `update_production_tracker_stages` adds an app's orders as sources of the Production Tracker's
  Order stage (the Work Order field holding their line), `sales_tracker_link_filters` lists link fields on sales lines
  that filter the Sales Tracker by the document they name, and `erpnext.order_tracker.add_filters` in an app's script
  adds their filters to a report.
- **Project form**: `add_view_buttons` and `add_report_button` (`erpnext.projects.ProjectController`) add an app's
  reports to the View menu, and `get_button_group_order` places its button groups. `erpnext.utils.has_report_permission`
  tells a form whether to show a report button. The View menu opens reports by the project with empty dates: a report
  allows that with `validate_date_range` (`erpnext/accounts/report/utils.py`), which leaves the dates out when a project
  or document is picked and asks for From Date otherwise.
- **Accounting and stock queries**: `set_gl_conditions`, `set_sle_item_conditions`, `set_sales_analytics_conditions`,
  `accounting_dimension_doctypes`, `override_claim_items_to_be_billed`, `override_asset_depreciations_and_balances`.
- **Reordering**: `reorder_pick_fields`, Stock Entry fields naming an order above the work order (a production or
  print order), so that order's entries on one day count as one pick in reorder planning.
- **Stock availability**: a document's controller defines `get_stock_availability_context()` (customer, sales
  orders, packing slips, work orders) for Stock Projected Qty to add back what is the document's own; `SellingController` has
  one. Add the doctype to `erpnext.utils.stock_availability_doctypes` (JS) to offer it in the report's document
  filter. A submitted transaction refreshes its rows' stock figures on load while `has_stock_work_to_do()` is true
  (Sales Order, Quotation and Material Request define it).

Search the code for `get_hooks(` and `call_hook_method(` for the full list and the arguments each hook receives.

erpnext's whitelisted methods are for desk users only (`desk_only_whitelist` in `hooks.py`): website users are
refused unless a method is marked `allow_website=True`. Python calls aren't affected. Permission checks other apps can
reuse are in `erpnext/permissions.py`: `check_form_permission` / `has_form_permission` (create or edit one of the
given forms), `check_page_permission` / `has_page_permission`, and `check_is_system_user` / `is_system_user`.
Whitelisted lookups that check permissions take an `ignore_permissions` argument; Python callers, in erpnext and in
other apps, pass `ignore_permissions=True`. Frappe strips it from requests.

## Keeping this file current

Update this file in the same pull request when a change adds a module or a main DocType, removes one, or adds or
changes a hook other apps use. Don't add version numbers or counts that change with every merge.
