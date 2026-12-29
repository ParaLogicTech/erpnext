# Main reports and their filters

`company` applies to every report here except Bank Reconciliation Statement: always send it. Filters in **bold** are
needed for a sensible answer. Link filters take the record's ID, not its display name.

## Contents

- [Who owes what](#who-owes-what)
- [Sales and purchases](#sales-and-purchases)
- [Orders still open](#orders-still-open)
- [Accounts](#accounts)
- [Stock](#stock)

## Who owes what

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
  totals in [SKILL.md](SKILL.md#what-a-customer-owes).
- The ageing columns are `range1`, `range2`, …: their labels are in `columns`.
- `Due Date` ageing shows what is overdue. `Posting Date` ageing shows how old the invoices are.

## Sales and purchases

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

## Orders still open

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

## Accounts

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

## Stock

| Report | Answers | Filters |
| --- | --- | --- |
| Stock Balance | Opening, in, out, closing and value for a period | **`from_date`**, **`to_date`**, `item_code`, `warehouse`, `item_group`, `brand`, `consolidate_warehouse`, `show_amounts`, `show_projected_qty` |
| Stock Projected Qty | In stock, ordered and reserved now, and free to promise (`available_qty`) | `item_code`, `warehouse`, `item_group`, `brand`, `for_customer`, `group_by_1` |
| Stock Ledger | Every movement of an item | **`from_date`**, **`to_date`**, **`item_code`**, `warehouse`, `batch_no`, `serial_no`, `voucher_no`, `group_by` |
| Stock Ageing | How long stock has been held | **`to_date`**, `ageing_range`, **`ageing_based_on`** (`Average Rate`, `Incoming Rate`), `item_code`, `warehouse`, `item_group` |

- For today's quantity of one item, read `Bin` instead: it's one short row per warehouse.
- Valuation rates and stock values may be hidden from some users. Missing amounts don't mean zero.
