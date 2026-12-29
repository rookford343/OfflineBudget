"""Refund ASINs filled from Return Requests.csv. Invented rows."""
import io
import zipfile

from backend.services.amazon.parse import parse_export

ORDERS = (
    "Order ID,Order Date,Ship Date,ASIN,Product Name,Quantity,Total Owed\n"
    "111-0000000-0000001,2026-12-01,2026-12-02,B000000001,A,1,5.00\n"
)
REFUNDS = (
    "Order ID,Refund Amount,Refund Date,Reversal Status\n"
    "111-0000000-0000001,5.00,2026-12-10,Completed\n"
    "111-0000000-0000002,7.00,2026-12-11,Completed\n"
)


def _zip(returns: str | None, refunds: str = REFUNDS) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Your Orders/Order History.csv", ORDERS)
        zf.writestr("Your Orders/Refund Details.csv", refunds)
        if returns is not None:
            zf.writestr("Your Orders/Return Requests.csv", returns)
    return buf.getvalue()


def _returns(*rows: str) -> str:
    return "ASIN,Order ID,Product Name,Return Reason Code,Return Shipping Method\n" + "\n".join(rows) + "\n"


def _asins(content):
    _, refunds, _ = parse_export(content, "x.zip")
    return {r.order_id: r.asin for r in refunds}


def test_single_returned_asin_fills_refund():
    out = _asins(_zip(_returns("B0RETURN01,111-0000000-0000001,Thing,DEFECTIVE,UPS")))
    assert out["111-0000000-0000001"] == "B0RETURN01"
    assert out["111-0000000-0000002"] is None  # no return row for that order


def test_duplicate_rows_of_one_asin_still_fill():
    rows = ["B0RETURN01,111-0000000-0000001,Thing,X,UPS"] * 2
    assert _asins(_zip(_returns(*rows)))["111-0000000-0000001"] == "B0RETURN01"


def test_multiple_returned_asins_leave_blank():
    rows = ["B0RETURN01,111-0000000-0000001,T,X,UPS", "B0RETURN02,111-0000000-0000001,U,X,UPS"]
    assert _asins(_zip(_returns(*rows)))["111-0000000-0000001"] is None


def test_no_return_file_changes_nothing():
    assert _asins(_zip(None)) == {"111-0000000-0000001": None, "111-0000000-0000002": None}


def test_refund_with_its_own_asin_is_kept():
    refunds = (
        "Order ID,ASIN,Refund Amount,Refund Date,Reversal Status\n"
        "111-0000000-0000001,B0OWN00001,5.00,2026-12-10,Completed\n"
    )
    out = _asins(_zip(_returns("B0RETURN01,111-0000000-0000001,T,X,UPS"), refunds))
    assert out["111-0000000-0000001"] == "B0OWN00001"


def test_return_file_alone_is_not_an_order_file():
    import pytest
    from backend.services.amazon.parse import AmazonParseError
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Return Requests.csv", _returns("B0RETURN01,111-0000000-0000001,T,X,UPS"))
    with pytest.raises(AmazonParseError):
        parse_export(buf.getvalue(), "x.zip")


def _zip_with_returns_blob(blob: str) -> bytes:
    return _zip(blob)


def test_wrong_header_return_requests_does_not_abort_import():
    items, refunds, meta = parse_export(_zip_with_returns_blob("Foo,Bar\n1,2\n"), "x.zip")
    assert len(items) == 1 and [r.asin for r in refunds] == [None, None]


def test_empty_return_requests_does_not_abort_import():
    items, refunds, meta = parse_export(_zip_with_returns_blob(""), "x.zip")
    assert len(items) == 1 and [r.asin for r in refunds] == [None, None]


def test_return_request_rows_are_not_counted_as_read_or_skipped():
    _, _, base = parse_export(_zip(None), "x.zip")
    rows = ["B0RETURN01,111-0000000-0000001,T,X,UPS", ",,,,"]
    _, _, with_returns = parse_export(_zip(_returns(*rows)), "x.zip")
    assert (with_returns.rows_read, with_returns.rows_skipped) == (base.rows_read, base.rows_skipped)
