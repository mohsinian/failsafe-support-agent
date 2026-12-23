# Orders cleaning report

Source: the client's `orders.csv`. This file is generated: run `python -m app.orders_report` to rebuild it.

**Rule used.** If we cannot tell whose order a row is, we reject it. If we cannot trust a detail, we keep the order, leave that detail empty and flag it.

## Summary

| | Count |
|---|---|
| Rows in the file | 185 |
| Orders kept | 184 |
| Rows rejected | 1 |
| Values repaired (beyond formatting) | 1 |
| Orders with something we could not decide | 27 |

## Fixed

- **Phone numbers:** 134 rewritten as `+8801XXXXXXXXX`.
- **Dates:** 107 converted to `YYYY-MM-DD` (61 were `DD/MM/YYYY`, 46 were `D Mon YYYY`).
- **Day or month first:** 26 of the 61 slashed dates start with a number above 12, so they are day first. We assume the other 35 are too.
- **aurora ORD-1005** (line 7): total -13600 changed to 13600: 2 x Jamdani saree at the usual 6800 each.

## Rejected

| Line | Brand | Order | Why |
|---|---|---|---|
| 182 | aurora | ORD-1010 | duplicate of line 12 |

## Could not decide

### No status (26)

- aurora: ORD-1010, ORD-1012, ORD-1023, ORD-1032, ORD-1034, ORD-1045, ORD-1046, ORD-1048, ORD-1056
- bytekart: ORD-1014, ORD-1015, ORD-1020, ORD-1021, ORD-1032, ORD-1034, ORD-1036, ORD-1047, ORD-1049
- greenleaf: ORD-1008, ORD-1015, ORD-1016, ORD-1030, ORD-1040, ORD-1042, ORD-1044, ORD-1052

### Order date '31/11/2026' is not a real date (1)

- bytekart: ORD-1010

## What the export does not contain

- **Delivery date.** Return windows run from delivery, and only the order date is recorded.
- **Delivery address.** There is no current address to confirm or compare when a customer changes it.
- **Refund history.** 15 cancelled orders were paid by bKash or card. The file does not say whether that money was returned.

## Identity

- 61 of 63 order numbers are used by more than one brand, so an order is identified by brand and order number together.
- 35 phone numbers have orders with more than one brand, so a phone number alone does not say which orders a customer may see.
