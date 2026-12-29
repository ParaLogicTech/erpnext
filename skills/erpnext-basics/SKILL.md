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
- Amounts starting with `base_` are in the company's currency. The same field without it is in the document's currency.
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
in total, use the Accounts Receivable Summary report.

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
4. Submit, cancel or delete only when the person has clearly asked for it on that document. Submitting posts to the
   accounts and stock.

### Make a document from the one before it

Use these instead of filling in a new document yourself. They carry over the items, prices, terms and the links that
keep delivered and billed quantities right. **Sales Invoice taxes need a decision**, see below.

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

If goods were already delivered, invoice the Delivery Note rather than the Sales Order.

#### Decide the tax on every new Sales Invoice

`has_stin` ("Is Tax Invoice") isn't carried over from the order or delivery. The invoice starts with the site's default,
which is 1 on some sites and 0 on others, and gets that default's taxes. So a taxed delivery can become an invoice
without tax, or an untaxed one can gain tax, with no error.

1. Decide whether it's a tax invoice, from the first of these that tells you:
   - what the person said
   - `has_stin` on the customer's latest submitted invoice that isn't a return
   - `has_stin` on the order or delivery

   If the last two disagree, tell the person. If nothing tells you, ask.
2. Set all three fields yourself before creating the invoice:
   - Tax invoice: `has_stin` 1, with `taxes_and_charges` and the `taxes` rows from the order or delivery. If that has
     none, take them from the customer's latest tax invoice.
   - Not a tax invoice: `has_stin` 0, `taxes_and_charges` `""` and `taxes` `[]`.
3. Read it back and compare `grand_total` with the order or delivery. Explain any difference.

### Prices

A `rate` sent on its own is replaced by the price list's rate, without a warning. To set a price:

- Send `price_list_rate` with the price you want.
- For a discount, send `price_list_rate` and `discount_percentage`.
- Send neither to use the price list.

To change the price on a saved row, change these same fields. Changing `rate` alone does nothing.

### Taxes

- A tax template named in `taxes_and_charges` doesn't mean tax was added. Read the document back and check that its
  `taxes` table has rows and that `grand_total` includes them.
- If a document was made from another, take the tax rows from that one: a template's rates may have changed since.
- Otherwise, if `taxes` is empty although the template should charge tax, get the rows from
  `erpnext.controllers.transaction_controller.get_taxes_and_charges`, with
  `{"master_doctype": "Sales Taxes and Charges Template", "master_name": "<template>"}`, and save them in `taxes`.
  For purchases it's `Purchase Taxes and Charges Template`.
- `has_stin` says whether a sales document is taxed. It's labelled "Apply Taxes" on orders and "Is Tax Invoice" on
  invoices. When you leave it out, the site's default is used, and it can decide which template is chosen. So always
  send it, decided the same way as for invoices above.
- One template can hold several taxes, for example sales tax plus a further tax for unregistered customers. So "18% tax"
  may not mean 18% in total. Tell the person each tax and its rate.
- Don't choose a tax rate yourself. Take it from the customer's latest documents. If that differs from what the person
  said or from the template, ask. If you can't ask first, draft what the person said and point out the difference.

### After saving

Tell the person the document's number and that it's a draft, and mention any value the system filled in or changed.
