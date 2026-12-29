"""Amazon export parser: CSV and ZIP parsing with invented rows."""
import dataclasses
import io
import zipfile
from datetime import date
from decimal import Decimal

import pytest

from backend.services.amazon.parse import (
    AmazonParseError,
    ParsedItem,
    parse_export,
)

HEADER = (
    "Order ID,Order Date,Ship Date,ASIN,Product Name,Quantity,Total Owed,"
    "Payment Instrument Type,Order Status"
)


def _csv(*rows: str, header: str = HEADER) -> bytes:
    return ("\n".join([header, *rows]) + "\n").encode("utf-8")


def test_parses_order_history_csv():
    content = _csv(
        '111-0000001-0000001,2026-12-01T10:00:00Z,2026-12-02T08:00:00Z,B000000001,"Widget, large",1,"$12.34",Visa - 1234,Closed',
        "111-0000001-0000001,2026-12-01T10:00:00Z,2026-12-02T08:00:00Z,B000000002,Gadget,2,5.00,Visa - 1234,Closed",
    )
    items, refunds, meta = parse_export(content, "Retail.OrderHistory.1.csv")
    assert [i.line_no for i in items] == [0, 1]
    assert items[0].item_total == Decimal("12.34")
    assert items[1].item_total == Decimal("5.00")
    assert items[0].product_name == "Widget, large"
    assert items[1].quantity == 2
    assert items[0].payment_last4 == "1234"
    assert items[0].order_date == date(2026, 12, 1)
    assert items[0].ship_date == date(2026, 12, 2)
    assert refunds == []
    assert (meta.file_kind, meta.rows_read, meta.rows_skipped) == ("csv", 2, 0)


def test_ship_date_blank_or_not_available_is_none():
    content = _csv(
        "111-0000001-0000001,12/01/2026,,B000000001,A,1,1.00,Visa - 1234,Open",
        "111-0000001-0000002,12/01/2026,Not Available,B000000002,B,1,2.00,Visa - 1234,Open",
    )
    items, _, _ = parse_export(content, "x.csv")
    assert [i.ship_date for i in items] == [None, None]
    assert items[0].order_date == date(2026, 12, 1)


def test_cancelled_rows_dropped():
    content = _csv(
        "111-0000001-0000001,2026-12-01,2026-12-02,B000000001,A,1,1.00,Visa - 1234,Cancelled",
        "111-0000001-0000001,2026-12-01,2026-12-02,B000000002,B,1,2.00,Visa - 1234,Closed",
    )
    items, _, meta = parse_export(content, "x.csv")
    assert [i.product_name for i in items] == ["B"]
    assert meta.rows_skipped == 0


def test_unparseable_row_is_skipped_and_counted():
    content = _csv(
        "111-0000001-0000001,2026-12-01,2026-12-02,B000000001,A,1,oops,Visa - 1234,Closed",
        "111-0000001-0000001,2026-12-01,2026-12-02,B000000002,B,1,NaN,Visa - 1234,Closed",
        "111-0000001-0000001,2026-12-01,2026-12-02,B000000003,C,1,3.00,Visa - 1234,Closed",
    )
    items, _, meta = parse_export(content, "x.csv")
    assert [i.product_name for i in items] == ["C"]
    assert (meta.rows_read, meta.rows_skipped) == (3, 2)


def test_header_aliases_and_missing_column():
    header = "  quantity , PRODUCT  NAME,total   owed,ORDER DATE,order id"
    content = _csv("2,Thing,7.50,2026-12-03,111-0000009-0000009", header=header)
    items, _, _ = parse_export(content, "x.csv")
    assert len(items) == 1 and items[0].item_total == Decimal("7.50")
    assert items[0].asin is None and items[0].payment_last4 is None

    alias = "Order ID,Order Date,Product Name,Quantity,Item Total"
    items, _, _ = parse_export(_csv("1-1-1,2026-12-03,T,1,$4.00", header=alias), "x.csv")
    assert items[0].item_total == Decimal("4.00")

    sub = "Order ID,Order Date,Product Name,Quantity,Shipment Item Subtotal,Shipment Item Subtotal Tax"
    items, _, _ = parse_export(_csv("1-1-1,2026-12-03,T,1,$4.00,$0.28", header=sub), "x.csv")
    assert items[0].item_total == Decimal("4.28")

    with pytest.raises(AmazonParseError, match="Order ID"):
        parse_export(_csv("2026-12-03,T,1,1.00", header="Order Date,Product Name,Quantity,Total Owed"), "x.csv")


def test_zip_finds_order_and_returns_members():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "Retail.OrderHistory.1/Retail.OrderHistory.1.csv",
            _csv("111-0000001-0000001,2026-12-01,2026-12-02,B000000001,A,1,9.99,Visa - 1234,Closed"),
        )
        zf.writestr(
            "Retail.CustomerReturns.1.1/Retail.CustomerReturns.1.1.csv",
            "Order ID,ASIN,Refund Amount,Refund Date\n111-0000001-0000001,B000000001,$9.99,2026-12-10\n"
            "111-0000001-0000001,,$1.00,2026-12-11\n",
        )
        zf.writestr("Other/readme.txt", "ignore me")
    items, refunds, meta = parse_export(buf.getvalue(), "export.zip")
    assert len(items) == 1
    assert [(r.asin, r.amount, r.refund_date) for r in refunds] == [
        ("B000000001", Decimal("9.99"), date(2026, 12, 10)),
        (None, Decimal("1.00"), date(2026, 12, 11)),
    ]
    assert meta.file_kind == "zip"


def test_returns_csv_alone_and_aliases():
    content = b"Order ID,ASIN,Amount Refunded,Creation Date\n1-1-1,B1,2.50,12/05/2026\n"
    items, refunds, meta = parse_export(content, "Retail.OrdersReturned.csv")
    assert items == [] and refunds[0].amount == Decimal("2.50")
    assert refunds[0].refund_date == date(2026, 12, 5)
    assert meta.file_kind == "csv"


def test_addresses_not_retained():
    names = {f.name for f in dataclasses.fields(ParsedItem)}
    assert names == {
        "order_id", "line_no", "order_date", "ship_date", "asin", "product_name",
        "quantity", "item_total", "payment_last4", "cancelled", "department",
        "shipped_elsewhere",
    }
    assert not any(w in n for n in names for w in ("address", "gift", "tracking", "serial"))


def test_garbage_and_empty_refused():
    for blob in (b"", b"\xff\xfe\x00bad"):
        with pytest.raises(AmazonParseError):
            parse_export(blob, "x.csv")


def test_zip_with_current_export_filenames_and_ignored_files():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "Order History.csv",
            _csv("111-0000001-0000001,2026-12-01,2026-12-02,B000000001,A,1,9.99,Visa - 1234,closed"),
        )
        zf.writestr(
            "Refund Details.csv",
            "Order ID,Return Order ID,Return Creation Date,Quantity Returned,Refund Completion Date,"
            "Amount Refunded,Refund Status\n"
            "111-0000001-0000001,R1,2026-12-05,1,2026-12-09,$9.99,Completed\n"
            "111-0000001-0000001,R2,2026-12-06,1,,$3.00,Pending\n"
            "111-0000001-0000001,R3,2026-12-07,1,2026-12-08,$4.00,Cancelled\n"
            "111-0000001-0000001,R4,2026-12-07,1,,$2.00,Completed\n",
        )
        zf.writestr("Digital Content Orders.csv", "Order ID,Whatever\n1,2\n")
        zf.writestr("Cart History.csv", "junk")
        zf.writestr("Retail.TransactionalInvoicing.pdf", b"%PDF")
    items, refunds, meta = parse_export(buf.getvalue(), "export.zip")
    assert len(items) == 1
    assert [(r.asin, r.amount, r.refund_date) for r in refunds] == [
        (None, Decimal("9.99"), date(2026, 12, 9)),
        (None, Decimal("2.00"), date(2026, 12, 7)),  # falls back to return creation date
    ]
    assert meta.rows_read == 5 and meta.rows_skipped == 0


def test_bare_order_history_csv_with_current_headers():
    header = "Website,Order ID,Order Date,ASIN,Product Name,Quantity,Total Amount,Payment Method Type,Order Status,Ship Date"
    content = _csv(
        "Amazon.com,111-0000001-0000001,2026-12-01,B000000001,A,1,$3.00,Visa - 4321,authorized,2026-12-02",
        header=header,
    )
    items, _, _ = parse_export(content, "Order History.csv")
    assert items[0].payment_last4 == "4321" and items[0].item_total == Decimal("3.00")


REAL_ORDER_HEADER = (
    "ASIN,Billing Address,Carrier Name & Tracking Number,Currency,Department,Gift Message,"
    "Gift Recipient Contact,Gift Sender Name,Item Serial Number,Order Date,Order ID,Order Status,"
    "Original Quantity,Payment Method Type,Product Condition,Product Name,Purchase Order Number,"
    "Ship Date,Shipment Item Subtotal,Shipment Item Subtotal Tax,Shipment Status,Shipping Address,"
    "Shipping Charge,Total Amount,Total Discounts,Unit Price,Unit Price Tax,Website"
)


def _real_row(order_id, asin, name, qty, total, *, order_date, ship, status="Closed", pay="Visa - 1234",
              dept="Home", site="Amazon.com"):
    return (
        f"{asin},1 Fake St,TRACK123,USD,{dept},,,,SN1,{order_date},{order_id},{status},{qty},{pay},New,"
        f'"{name}",PO1,{ship},1.00,0.07,Shipped,2 Fake Ave,0,{total},0,1.00,0.07,{site}'
    )


def test_real_export_shapes():
    order = _csv(
        _real_row("111-0000001-0000001", "B000000001", "Mug", 2, "$20.00",
                  order_date="2026-03-10T02:12:55.123Z", ship="2026-03-11T04:00:00Z and 2026-03-12T04:00:00Z"),
        _real_row("111-0000001-0000001", "B000000002", "Pen", 1, "3.00",
                  order_date="2026-03-10T02:12:55Z", ship="Not Available", status="Authorized",
                  pay="Gift Certificate/Card and Visa - 4321", dept="Not Available"),
        _real_row("111-0000001-0000001", "B000000003", "Gone", 1, "1.00",
                  order_date="2026-03-10T02:12:55Z", ship="Not Available", status="Cancelled"),
        _real_row("222-0000001-0000001", "B000000004", "Apple", 1, "1.00",
                  order_date="2026-03-10T02:12:55Z", ship="Not Available", site="wholefoods.com", pay="Not Available"),
        header=REAL_ORDER_HEADER,
    )
    refund = (
        "Creation Date,Currency,Direct Debit Refund Amount,Disbursement Type,Order ID,Payment Status,"
        "Quantity,Refund Amount,Refund Date,Reversal Amount State,Reversal Reason,Reversal Status,Website\n"
        "2026-03-15T15:00:00Z,USD,0,Original,111-0000001-0000001,Done,1,$5.00,2026-03-16T01:30:00Z,x,y,Completed,Amazon.com\n"
        "2026-03-15T15:00:00Z,USD,0,Original,111-0000001-0000001,Done,1,$6.00,2026-03-16T01:30:00Z,x,y,Pending,Amazon.com\n"
        "2026-03-15T15:00:00Z,USD,0,Original,222-0000001-0000001,Done,1,$7.00,Not Available,x,y,completed,wholefoods.com\n"
        "2026-03-15T15:00:00Z,USD,0,Original,111-0000001-0000001,Done,1,$8.00,Not Available,x,y,completed,Amazon.com\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("Your Amazon Orders/Order History.csv", order)
        zf.writestr("Your Returns & Refunds/Refund Details.csv", refund)
        for i in range(300):
            zf.writestr(f"Your Amazon Orders/Media/photo{i}.jpg", b"\xff\xd8")
    items, refunds, meta = parse_export(buf.getvalue(), "export.zip")
    assert [(i.product_name, i.line_no, i.quantity, i.item_total) for i in items] == [
        ("Mug", 0, 2, Decimal("20.00")),
        ("Pen", 1, 1, Decimal("3.00")),
    ]
    # 02:12Z on Mar 10 is Mar 9 evening in Indianapolis (EDT starts Mar 8, 2026: UTC-4).
    assert items[0].order_date == date(2026, 3, 9)
    assert items[0].ship_date == date(2026, 3, 11)
    assert items[1].ship_date is None
    assert (items[0].department, items[1].department) == ("Home", None)
    assert (items[0].payment_last4, items[1].payment_last4) == ("1234", "4321")
    assert [(r.asin, r.amount, r.refund_date) for r in refunds] == [
        (None, Decimal("5.00"), date(2026, 3, 15)),  # 01:30Z Mar 16 is Mar 15 local
        (None, Decimal("8.00"), date(2026, 3, 15)),  # falls back to Creation Date
    ]
    assert meta.rows_skipped == 2  # the two wholefoods rows


def test_overlong_fields_fit_the_columns():
    from backend.services.amazon.parse import parse_export

    csv = (
        "Order ID,Order Date,Product Name,Quantity,Total Owed,ASIN\n"
        f"111-0000000-0000001,2026-12-01,{'N' * 600},1,1.00,{'A' * 40}\n"
        f"{'9' * 40},2026-12-01,Skipped,1,1.00,B000TEST01\n"
    ).encode()
    items, _refunds, meta = parse_export(csv, "o.csv")
    assert len(items) == 1
    assert len(items[0].product_name) == 512
    assert items[0].asin is None
    assert meta.rows_skipped == 1


def test_refund_line_no_counts_every_row_of_its_order():
    """A refund's number within its order is its position among ALL that
    order's rows, so a pending refund that later completes never shifts the
    numbers of the refunds after it."""
    header = "Order ID,Refund Amount,Refund Date,Reversal Status\n"
    pending_then = header + (
        "111-1,$5.00,2026-03-16,Pending\n"
        "222-2,$1.00,2026-03-16,Completed\n"
        "111-1,$6.00,2026-03-17,Completed\n"
    )
    _, refunds, _ = parse_export(pending_then.encode(), "refunds.csv")
    assert [(r.order_id, r.line_no, r.amount) for r in refunds] == [
        ("222-2", 0, Decimal("1.00")), ("111-1", 1, Decimal("6.00"))]
    completed_now = pending_then.replace("Pending", "Completed")
    _, refunds, _ = parse_export(completed_now.encode(), "refunds.csv")
    assert [(r.order_id, r.line_no, r.amount) for r in refunds] == [
        ("111-1", 0, Decimal("5.00")), ("222-2", 0, Decimal("1.00")), ("111-1", 1, Decimal("6.00"))]
