---
name: erpnext-reports
description: Run reports and get totals from ParaLogic ERPNext without loading too much data. Covers receivables, payables, sales, purchases, profit, ledgers, financial statements, stock, and pending deliveries or invoices. Use for any question about how much, how many, who owes, what is left, or trends over time.
---

# Reports and totals in ParaLogic ERPNext

There is no separate tool for reports. Run them with `call_method`. Report names and filters differ from stock
ERPNext, so take them from this guide or from the site.

## Choose the smallest way to answer

1. **A count:** `count_documents`.
2. **A total or a top list from one DocType:** a grouped list, below. It returns a few lines instead of thousands.
3. **Balances, ageing, profit, stock value, or anything the business checks on a report:** run the report. Its rules
   are hard to repeat by hand.

Reports have no row limit: a few hundred rows can be over 100,000 characters. Always filter by company, dates and
party or item where you can, and prefer a summary report or `totals_only`. Reports can't be sorted or cut to a top ten,
so find the top ones with a grouped list, then run the report for those.

## Grouped totals

`list_documents` can't add up. Use `call_method` with `frappe.client.get_list`:

```json
{
  "doctype": "Sales Invoice",
  "filters": {"docstatus": 1, "posting_date": ["between", ["2026-01-01", "2026-03-31"]]},
  "fields": ["customer", "customer_name", {"SUM": "base_net_total", "as": "sales"}, {"COUNT": "name", "as": "invoices"}],
  "group_by": "customer, customer_name",
  "order_by": "sales desc",
  "limit_page_length": 10
}
```

- `SUM`, `COUNT`, `AVG`, `MIN` and `MAX` work, and so do `MONTH` and `YEAR` on dates. Always name the result with `as`,
  and sort and group by that name. `"sum(x)"` as text is refused.
- For a child table, also send `"parent"`. To filter on the parent's fields, name it in the filter. Top items by sales:
  `"doctype": "Sales Invoice Item"`, `"parent": "Sales Invoice"`, `"filters": [["docstatus", "=", 1],
  ["Sales Invoice", "posting_date", ">=", "2026-01-01"]]`, grouped by `item_code, item_name` with `base_net_amount`.
- Without `limit_page_length` you get 20 rows, so a total you add up yourself would be wrong. 0 returns every row.
- Returns are negative invoices, so they reduce the totals.
- A month or customer with nothing isn't listed. Say zero for it, don't skip it.

## What a customer owes

Give the unpaid invoices, the advances and the balance, not just one of them:

- **Unpaid invoices:** `SUM` of `outstanding_amount` on `Sales Invoice` with `docstatus` 1.
- **Balance:** `SUM` of `debit` less `SUM` of `credit` on `GL Entry` with `{"party_type": "Customer"}`.
- **Advances and other credits:** the difference between the two.

For each customer, group the first by `customer` and the second by `party`. For one, filter on it. This is as of now.
For an earlier date or for ageing, use Accounts Receivable Summary, which shows advances and the balance too.

For suppliers, use `Purchase Invoice`, `Supplier` and `credit` less `debit`.

Some sites don't enter all their payments. If there are hardly any recent ones in `Payment Entry` and `Journal Entry`
compared with the invoices, say that paid invoices may still show as owed. That also affects ageing and bank balances.

## Running a report

Call `frappe.desk.query_report.run`:

```json
{
  "report_name": "Accounts Receivable Summary",
  "filters": {"company": "<company>", "report_date": "2026-03-31", "ageing_based_on": "Due Date"}
}
```

- The main reports are listed [below](#main-reports), with what they answer and their filters.
- If none of them fits, look for another before adding figures up yourself. List `Report` with `limit` 200 and
  `{"disabled": 0, "name": ["like", "%tax%"]}`, or with `"module": "Accounts"` in place of the name. With only
  `disabled` you get every report, custom ones included. Don't guess a report's name.
- For the filters of a report that isn't listed below, call `frappe.desk.query_report.get_script` with `report_name`
  and read the `filters` in its `script`.
- **A misspelled filter is ignored, not refused.** You'd get everything and might take it for the filtered answer.
  Check that the rows match what you asked for.
- Send every filter that has a default. The defaults are filled in by the screen, not by this call.
- Dates are `YYYY-MM-DD`. A fiscal year may not follow the calendar: look it up in `Fiscal Year`.

## Reading the result

- `columns` gives the names, labels and types. `result` holds the rows.
- With `add_total_row` set, the last row is the total: a plain list in the order of `columns`. Don't count it as a
  record. Its percentages are averages of the rows, so work them out from the totals instead: a margin is total profit
  divided by total sales.
- With a Group By filter, rows are nested: each group has `rows` and `totals`. The outermost `totals` is the overall
  total.
- If `prepared_report` is set, the report is made in the background and `result` may be empty or old. Say so rather
  than answering "none".
- An empty result can also mean a wrong filter or no permission. Check before saying there's nothing.
- If a report is refused, the user has no permission for it. Say so. If you answer from another source, name it and say
  that it isn't the report.

## Answering

- Say which report or list the figure came from, with the company, the dates and whether tax is included.
- Give the total and the few rows that matter, not the whole report.
- If the person needs every row, tell them which report to open and the filters to set. A file exported through
  `call_method` comes back to you as a name and size only, without its contents.
- Use only submitted documents, and say so if you included drafts.

## Main reports

`company` applies to every report here except Bank Reconciliation Statement: always send it. Filters in **bold** are
needed for a sensible answer. Link filters take the record's ID, not its display name.

### Who owes what

| Report | Answers | Filters |
| --- | --- | --- |
| Accounts Receivable Summary | What each customer owes, with ageing. Start here | **`report_date`**, **`ageing_based_on`** (`Posting Date`, `Due Date`), `ageing_range` (`"30, 60, 90, 120"`), `customer`, `customer_group`, `territory`, `sales_person`, `account_manager` |
| Accounts Receivable | The same per invoice | As above, plus `from_date`, `to_date`, `group_by` (`Group by Customer`, `Group by Territory`, …) |
| Accounts Payable Summary | What we owe each supplier | **`report_date`**, **`ageing_based_on`** (also `Supplier Invoice Date`), `ageing_range`, `supplier`, `supplier_group` |
| Accounts Payable | The same per bill | As above, plus `group_by` |
| Customer Ledger Summary | Opening, invoiced, paid, returned and closing per customer over a period | **`from_date`**, **`to_date`**, `party` (the customer), `customer_group`, `territory` |
| Supplier Ledger Summary | The same per supplier | **`from_date`**, **`to_date`**, `party` (the supplier), `supplier_group` |

- Outstanding here is after unallocated advances, so it can be lower than the unpaid invoices added up. Quote both, with
  the advances.
- The summaries still have a row of about 400 characters per party. For only the total or the largest balances, use the
  totals under [What a customer owes](#what-a-customer-owes).
- The ageing columns are `range1`, `range2`, …: their labels are in `columns`.
- `Due Date` ageing shows what is overdue. `Posting Date` ageing shows how old the invoices are.

### Sales and purchases

| Report | Answers | Filters |
| --- | --- | --- |
| Sales Details | Sales per item row, or totals by up to three groups | **`doctype`** (`Sales Order`, `Delivery Note`, `Sales Invoice`), **`qty_field`** (`Stock Qty`, `Contents Qty`, `Transaction Qty`), **`from_date`**, **`to_date`**, `customer`, `item_code`, `item_group`, `brand`, `territory`, `sales_person`, `group_by_1` to `group_by_3`, `totals_only`, `include_taxes` |
| Purchase Details | The same for purchases | **`doctype`** (`Purchase Order`, `Purchase Receipt`, `Purchase Invoice`), then as above with `supplier`, `supplier_group` |
| Sales Analytics | Sales over time, one column per period | **`tree_type`** (`Customer`, `Customer Group`, `Item`, `Item Group`, `Brand`, `Territory`, `Sales Person`, …), **`doctype`**, **`value_field`** (`Net Amount`, `Amount`, `Stock Qty`, …), **`from_date`**, **`to_date`**, **`range`** (`Weekly`, `Monthly`, `Quarterly`, `Yearly`) |
| Purchase Analytics | The same for purchases | **`tree_type`** (`Supplier`, `Item`, …), then as above |
| Gross Profit | Sales, cost and margin | **`from_date`**, **`to_date`**, `customer`, `item_code`, `sales_person`, `group_by_1` to `group_by_3`, `totals_only` |
| Sales Register | One row per invoice, with taxes | **`from_date`**, **`to_date`**, `customer` |
| Purchase Register | One row per bill, with taxes | **`from_date`**, **`to_date`**, `supplier` |

- Group by values read `Group by Customer`, `Group by Item`, `Group by Item Group`, `Group by Brand` and so on. Sales
  Details and Purchase Details use `Group by Transaction` for one group per document, Gross Profit uses
  `Group by Invoice`.
- `group_by_1` with `"totals_only": 1` gives one row per group, not sorted by value. That's short for brands, longer for
  items or customers.
- Net Amount is without tax. Say which one you're quoting.

### Orders still open

| Report | Answers | Filters |
| --- | --- | --- |
| Sales Items To Be Delivered | Order rows not fully delivered | **`qty_field`**, `name` (Sales Order), `customer`, `item_code`, `warehouse` |
| Sales Items To Be Billed | Delivered or ordered rows not fully invoiced | **`qty_field`**, `doctype` (`Sales Order`, `Delivery Note`; both when left out), `customer`, `item_code` |
| Purchase Items To Be Received | Purchase Order rows not fully received | **`qty_field`**, `name` (Purchase Order), `supplier`, `item_code` |
| Purchase Items To Be Billed | Received or ordered rows not fully billed | **`qty_field`**, `doctype` (`Purchase Order`, `Purchase Receipt`), `supplier`, `item_code` |

These reports have no date filter and can be very long. Filter by party or item, or count first with
`count_documents`, for example Sales Orders with `docstatus` 1, `delivery_status` `To Deliver` and `status` not
`Closed`.

Some sites don't close their finished orders, so an open row isn't always work to be done. Judge by the order and
delivery dates, whether part of it was delivered or billed, and whether a draft delivery exists. Say which ones look out
of date and why, and give the current ones separately. Don't state it as fact, and don't close any yourself.

### Accounts

| Report | Answers | Filters |
| --- | --- | --- |
| Profit and Loss Statement | Income, expenses and profit | **`from_fiscal_year`**, **`to_fiscal_year`**, **`periodicity`** (`Monthly`, `Quarterly`, `Half-Yearly`, `Yearly`), `cost_center`, `accumulated_values` |
| Balance Sheet | Assets, liabilities and equity | As above, usually with `"accumulated_values": 1` |
| Cash Flow | Where cash came from and went | As Profit and Loss Statement |
| Trial Balance | Opening, movement and closing per account | **`fiscal_year`**, **`from_date`**, **`to_date`** (both inside that year), `cost_center`, `show_zero_values` |
| General Ledger | The entries behind a balance | **`from_date`**, **`to_date`**, `account`, `party_type` with `party`, `voucher_no`, `group_by` (`Group by Voucher`, `Group by Account`, `Group by Party`) |
| Bank Reconciliation Statement | Bank entries not cleared yet | **`bank_account`**, **`from_date`**, **`to_date`** |

- Send `"include_default_book_entries": 1` with the financial statements and Trial Balance, as the screen does.
- `periodicity` `Yearly` covers the whole fiscal year, including a year still in progress. Say the period.
- Never run General Ledger without an account, a party or a voucher.
- For a customer's statement, use General Ledger with `"party_type": "Customer"` and `party`. Its first row is the
  opening balance.

### Stock

| Report | Answers | Filters |
| --- | --- | --- |
| Stock Balance | Opening, in, out, closing and value for a period | **`from_date`**, **`to_date`**, `item_code`, `warehouse`, `item_group`, `brand`, `consolidate_warehouse`, `show_amounts`, `show_projected_qty` |
| Stock Projected Qty | In stock, ordered and reserved now, and free to promise (`available_qty`) | `item_code`, `warehouse`, `item_group`, `brand`, `for_customer`, `group_by_1` |
| Stock Ledger | Every movement of an item | **`from_date`**, **`to_date`**, **`item_code`**, `warehouse`, `batch_no`, `serial_no`, `voucher_no`, `group_by` |
| Stock Ageing | How long stock has been held | **`to_date`**, `ageing_range`, **`ageing_based_on`** (`Average Rate`, `Incoming Rate`), `item_code`, `warehouse`, `item_group` |

- For today's quantity of one item, read `Bin` instead: it's one short row per warehouse.
- Valuation rates and stock values may be hidden from some users. Missing amounts don't mean zero.
