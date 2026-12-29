---
name: erpnext-basics
description: How ParaLogic ERPNext differs from stock ERPNext, and the rules for reading and creating its records. Covers customers, items, quotations, orders, deliveries, invoices, payments, taxes, prices and stock quantities. Use before looking up, creating or changing any record on this site.
---

# Working with ParaLogic ERPNext

This site runs ParaLogic's fork of ERPNext, not stock ERPNext. Many DocTypes, fields, methods and reports were
renamed, added or removed.

- Don't rely on names you remember from ERPNext or its documentation. Check them with `search_doctypes`,
  `get_doctype_schema`, `search_methods` and `get_method_schema`.
- HR and payroll are part of this app, not a separate `hrms` app. Leads, opportunities, territories and sales persons
  come from ParaLogic CRM, which isn't Frappe CRM.
- The site may have its own instructions and custom fields. They come before this guide.
- For reports, totals and balances, use the `erpnext-reports` skill.

## Reading records

- `docstatus` is 0 for a draft, 1 for submitted and 2 for cancelled. Filter on `docstatus = 1` for anything about real
  sales, purchases, stock or money.
- Lists return 20 rows unless you ask for more. Check `has_next_page`, or use `count_documents`, before saying how
  many there are.
- A customer's or supplier's ID can be a code. Search by `customer_name` or `supplier_name`, and show people the name.
- Amounts starting with `base_` are in the company's currency. The same field without it is in the document's currency,
  except `outstanding_amount`, which is in `party_account_currency`. Don't compare it with `grand_total` when the two
  currencies differ.
- `get_doctype_schema` is long for orders and invoices. Fetch it once and reuse it.

### How far along an order is

| Question | Where to look |
| --- | --- |
| Left to deliver on a Sales Order | `delivery_status`, `per_delivered`; per row `qty - delivered_qty` |
| Left to invoice on a Sales Order or Delivery Note | `billing_status`, `per_billed`; per row `qty - billed_qty - returned_qty` |
| Left to receive on a Purchase Order | `receipt_status`, `per_received`; per row `qty - received_qty` |
| Unpaid on an invoice | `outstanding_amount` |

The status fields are `To Deliver`, `To Bill` or `To Receive` while something is left. Leave out documents with status
`Closed`, where nothing more is expected, and returns (`is_return` 1). For example, deliveries not invoiced yet are
Delivery Notes with `{"docstatus": 1, "is_return": 0, "billing_status": "To Bill", "status": ["!=", "Closed"]}`.

An invoice's `outstanding_amount` doesn't include advances that aren't allocated to it yet. For what a customer owes
in total, see "What a customer owes" in the `erpnext-reports` skill.

### Stock

Stock per item and warehouse is in `Bin`:

- `actual_qty`: in the warehouse now, including stock promised to others.
- `reserved_qty`: promised to open Sales Orders. `reserved_qty_for_production`, `reserved_qty_for_sub_contract` and
  `packed_qty_for_customers` are held too.
- Free to promise is roughly `actual_qty` less all four of those. For the exact figure, use `available_qty` in the Stock
  Projected Qty report. Below zero means more is promised than is in stock.
- `projected_qty` also counts stock that hasn't arrived yet. Don't present it as stock in hand.
- Old orders that were never closed still reserve stock or count as arriving. If a figure looks odd, check the dates of
  the open orders behind it.

## Creating records

Drafts are safe to correct, submitted documents aren't.

1. Look for an existing record first, so you don't create a second customer, item or order.
2. Create a draft, and read it back.
3. Show the person the party, items, quantities, rates, taxes and total.
4. Submitting and cancelling are the person's responsibility. Do either only when they ask for it on that document, and
   say what it will do first. Submitting posts to the accounts and stock. The same goes for deleting.

### Make a document from the one before it

Use these instead of filling in a new document yourself. They carry over the items, prices, terms and the links that
keep delivered and billed quantities right. Taxes can differ from the source, see [Taxes](#taxes).

| From | To | Method |
| --- | --- | --- |
| Quotation | Sales Order | `erpnext.selling.doctype.quotation.quotation.make_sales_order` |
| Sales Order | Delivery Note | `erpnext.selling.doctype.sales_order.sales_order.make_delivery_note` |
| Sales Order | Sales Invoice | `erpnext.selling.doctype.sales_order.sales_order.make_sales_invoice_for_form` |
| Delivery Note | Sales Invoice | `erpnext.stock.doctype.delivery_note.delivery_note.make_sales_invoice` |
| Purchase Order | Purchase Receipt | `erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_receipt` |
| Purchase Order | Purchase Invoice | `erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_invoice` |
| Purchase Receipt | Purchase Invoice | `erpnext.stock.doctype.purchase_receipt.purchase_receipt.make_purchase_invoice` |
| Invoice | Payment Entry | `erpnext.accounts.doctype.payment_entry.payment_entry.get_payment_entry_for_form` |

Call them with `call_method` and `{"source_name": "<document>"}`. The payment method takes
`{"dt": "Sales Invoice", "dn": "<invoice>"}` instead. They return an unsaved document: change what's needed, then pass
it to `create_document`.

Invoice the Delivery Note if there is one. Invoice the Sales Order for what isn't delivered yet, such as billing in
advance.

### Returns

Make a return from the document it's against, with `source_name` as above. The quantities come back negative: reduce
them if only part is returned.

- **Invoiced:** use `erpnext.accounts.doctype.sales_invoice.sales_invoice.make_sales_return`, and set `update_stock` to
  1 if the goods came back. With 0, only the customer's balance changes, not the stock.
- **Delivered but not invoiced:** use `erpnext.stock.doctype.delivery_note.delivery_note.make_sales_return`. A quantity
  of 0 in its draft means that the row is already invoiced or returned. Don't type a quantity in: return the invoice.
- **To a supplier:** use `erpnext.accounts.doctype.purchase_invoice.purchase_invoice.make_debit_note` or
  `erpnext.stock.doctype.purchase_receipt.purchase_receipt.make_purchase_return` in the same way.

### Prices

A `rate` sent on its own is replaced by the price list's rate, without a warning. To set a price:

- Send `price_list_rate` with the price you want.
- For a discount, send `price_list_rate` and `discount_percentage`.
- Send neither to use the price list.

To change the price on a saved row, change these same fields. Changing `rate` alone does nothing.

### Taxes

What the person asks for decides the tax. Otherwise the site's defaults and tax rules do. Don't work out a rate or a
template yourself from older documents.

**Sales**

- `has_stin` says whether the document is taxed. It's labelled "Apply Taxes" on orders and "Is Tax Invoice" on invoices.
  Its default differs per site and per DocType.
- If the person said nothing about tax, leave out `has_stin`, `taxes_and_charges` and `taxes`, so the site chooses
  the template and adds its taxes. On a document made from another, keep the three as they were returned.
- If they want it taxed or not taxed, send `has_stin` 1 or 0 and leave out the other two, also removing them from a
  document made from another. The site then does the same.
- If they named a rate, use the template that has it. Ask if several do. Send its `taxes` rows too: they're only added
  for a template the site chose.
- `has_stin` isn't carried over to a Sales Invoice, so an invoice can be untaxed when its order or delivery was taxed,
  or the other way round. When that happens, show the person both totals and ask which they want before you save it.

**Purchases**

- A Purchase Order follows the person's request or the defaults, like sales.
- A Purchase Receipt or Purchase Invoice follows the Purchase Order: send the order's `taxes_and_charges` and `taxes`,
  or `""` and `[]` if it had no tax. Don't keep the taxes that were returned: an untaxed order gets the default tax.
  Don't take them from the receipt either. Its items name the order in `purchase_order`.
- For a Purchase Invoice, the supplier's bill or what the person says about it comes first. Compare your total with the
  bill's.

**Always**

- Read the document back. A template in `taxes_and_charges` doesn't mean tax was added: check the `taxes` rows and
  `grand_total`.
- If `taxes` is empty although the template charges tax, get the rows from
  `erpnext.controllers.transaction_controller.get_taxes_and_charges`, with
  `{"master_doctype": "Sales Taxes and Charges Template", "master_name": "<template>"}`, and save them in `taxes`.
  For purchases it's `Purchase Taxes and Charges Template`.
- One template can hold several taxes, for example sales tax plus a further tax for unregistered customers. So "18% tax"
  may not mean 18% in total. Tell the person each tax and its rate.

### After saving

Tell the person the document's number and that it's a draft, and mention any value the system filled in or changed.
