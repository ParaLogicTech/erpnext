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

## Running a report

Call `frappe.desk.query_report.run`:

```json
{
  "report_name": "Accounts Receivable Summary",
  "filters": {"company": "<company>", "report_date": "2026-03-31", "ageing_based_on": "Due Date"}
}
```

- [REPORTS.md](REPORTS.md) lists the main reports, what they answer and their filters. Read it before choosing one.
- To find others, list `Report` with `{"disabled": 0, "module": "Accounts"}` (or `Selling`, `Buying`, `Stock`, `CRM`,
  `HR`). Don't guess a report's name.
- For the filters of a report that isn't in REPORTS.md, call `frappe.desk.query_report.get_script` with `report_name`
  and read the `filters` in its `script`.
- **A misspelled filter is ignored, not refused.** You'd get everything and might take it for the filtered answer.
  Check that the rows match what you asked for.
- Send every filter that has a default. The defaults are filled in by the screen, not by this call.
- Dates are `YYYY-MM-DD`. A fiscal year may not follow the calendar: look it up in `Fiscal Year`.

## Reading the result

- `columns` gives the names, labels and types. `result` holds the rows.
- With `add_total_row` set, the last row is the total: a plain list in the order of `columns`. Don't count it as a
  record.
- With a Group By filter, rows are nested: each group has `rows` and `totals`. The outermost `totals` is the overall
  total.
- If `prepared_report` is set, the report is made in the background and `result` may be empty or old. Say so rather
  than answering "none".
- An empty result can also mean a wrong filter or no permission. Check before saying there's nothing.

## Answering

- Say which report or list the figure came from, with the company, the dates and whether tax is included.
- Give the total and the few rows that matter, not the whole report.
- If the person needs every row, tell them which report to open and the filters to set. A file exported through
  `call_method` comes back to you as a name and size only, without its contents.
- Use only submitted documents, and say so if you included drafts.
