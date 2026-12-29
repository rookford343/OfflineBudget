"""Parse an Amazon "Request Your Data" export (ZIP or bare CSV) in memory.

Pure parsing: no database, no filesystem. ZIP members are read from memory and
matched by basename only; their names are never used as paths. Tracking
numbers and serial numbers are never read into the result. The shipping address
is read only to decide, per file, whether a line shipped somewhere other than
the buyer's usual address; that yes/no is all that leaves this module.
"""
import csv
import dataclasses
import functools
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from decimal import Decimal, InvalidOperation

MAX_ZIP_MEMBERS = 5000  # real exports hold ~200 delivery photos; only two CSVs are ever opened
MAX_MEMBER_BYTES = 100 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100
MAX_CSV_ROWS = 200_000
MAX_PRODUCT_NAME = 512  # column widths: order id 32, ASIN 16 (real ones are 19 and 10)
MAX_ORDER_ID = 32
MAX_ASIN = 16
LOCAL_TZ_NAME = "America/Indiana/Indianapolis"

# Column aliases, normalized (lowercase, spaces collapsed). First match wins, so
# adding an alias for a new export layout is a one-line change here.
ORDER_ID = ("order id",)
ORDER_DATE = ("order date",)
PRODUCT_NAME = ("product name",)
QUANTITY = ("original quantity", "quantity")
ITEM_TOTAL = ("total amount", "total owed", "item total")
SUBTOTAL = ("shipment item subtotal",)
SUBTOTAL_TAX = ("shipment item subtotal tax",)
SHIP_DATE = ("ship date",)
ASIN = ("asin",)
PAYMENT = ("payment method type", "payment instrument type")
ORDER_STATUS = ("order status",)
REFUND_AMOUNT = ("refund amount", "amount refunded")
REFUND_DATES = ("refund date", "refund completion date", "creation date", "return creation date")
REFUND_STATUS = ("reversal status", "refund status")
DEPARTMENT = ("department",)
WEBSITE = ("website",)
SHIPPING_ADDRESS = ("shipping address",)
HOME_ADDRESS_SHARE = 10  # an address on >= 1/10 of a file's lines is a "home" address

# ZIP member basenames (lowercase) recognised as each file kind.
ORDER_MEMBER_NAMES = ("order history.csv",)
ORDER_MEMBER_PREFIXES = ("retail.orderhistory",)
REFUND_MEMBER_NAMES = ("refund details.csv",)
REFUND_MEMBER_PREFIXES = ("retail.customerreturns", "retail.ordersreturned")
RETURN_MEMBER_NAMES = ("return requests.csv",)

# Rows from these storefronts are not online Amazon orders and are dropped.
EXCLUDED_WEBSITES = ("wholefoods",)


class AmazonParseError(ValueError):
    """Message is safe to show the user; never echoes file paths."""


@dataclass(frozen=True)
class ParsedItem:
    order_id: str
    line_no: int
    order_date: date
    ship_date: date | None
    asin: str | None
    product_name: str
    quantity: int
    item_total: Decimal
    payment_last4: str | None
    cancelled: bool
    department: str | None = None
    shipped_elsewhere: bool = False


@dataclass(frozen=True)
class ParsedRefund:
    order_id: str
    # Position among ALL of this order's refund rows in file order (pending,
    # other-site and unreadable ones included), so a row that changes status
    # between exports never renumbers the others. Part of the dedupe key.
    line_no: int
    asin: str | None
    amount: Decimal
    refund_date: date


@dataclass(frozen=True)
class ParseMeta:
    file_kind: str
    rows_read: int
    rows_skipped: int


@functools.cache
def _local_tz() -> ZoneInfo:
    """Looked up lazily so a machine without tz data cannot break app startup."""
    try:
        return ZoneInfo(LOCAL_TZ_NAME)
    except ZoneInfoNotFoundError:
        raise AmazonParseError(
            "Time zone data is unavailable on this machine, so Amazon dates can't be read."
        ) from None


class _Counter:
    """Shared across all CSVs of one upload: row cap and per-order line numbers."""

    def __init__(self) -> None:
        self.rows_read = 0
        self.raw_rows = 0
        self.rows_skipped = 0
        self.lines: dict[str, int] = {}
        self.refund_lines: dict[str, int] = {}
        # Normalized shipping address per kept item, parallel to the items list.
        # Internal only: consumed by _flag_shipped_elsewhere, never exposed.
        self.item_addresses: list[str] = []
        self.returned_asins: dict[str, set[str]] = {}

    def tick(self) -> None:
        """Count every raw CSV line (blank ones too) toward the row cap."""
        self.raw_rows += 1
        if self.raw_rows > MAX_CSV_ROWS:
            raise AmazonParseError(f"This file has more than {MAX_CSV_ROWS:,} rows, which is over the limit.")

    def read_row(self) -> None:
        self.rows_read += 1


def _norm(header: str) -> str:
    return " ".join(header.split()).lower()


def _find(index: dict[str, int], aliases: tuple[str, ...]) -> int | None:
    for alias in aliases:
        if alias in index:
            return index[alias]
    return None


def _cell(row: list[str], col: int | None) -> str:
    if col is None or col >= len(row):
        return ""
    return row[col].strip()


def _parse_date(text: str) -> date | None:
    """Date-only values are kept as written; UTC timestamps become the local
    (Indianapolis) calendar date. "<iso> and <iso>" takes the first value."""
    text = text.split(" and ")[0].strip()
    if not text or text.lower() in ("not available", "n/a", "not applicable"):
        return None
    for fmt in ("%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    if "T" in text:
        try:
            stamp = datetime.fromisoformat(text)
        except ValueError:
            stamp = None
        if stamp is not None:
            if stamp.tzinfo is not None:
                stamp = stamp.astimezone(_local_tz())
            return stamp.date()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_money(text: str) -> Decimal | None:
    cleaned = text.replace("$", "").replace(",", "").strip().strip("'\"")
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _clean_text(text: str) -> str | None:
    text = text.strip()
    return None if not text or text.lower() in ("not available", "n/a") else text


def _clean_asin(text: str) -> str | None:
    asin = _clean_text(text)
    return asin if asin is None or len(asin) <= MAX_ASIN else None


def _norm_address(text: str) -> str:
    """Lowercase, punctuation to spaces, whitespace collapsed; "" when absent."""
    cleaned = " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())
    return "" if cleaned in ("", "not available", "n a", "not applicable") else cleaned


def _excluded_site(text: str) -> bool:
    return any(word in text.lower() for word in EXCLUDED_WEBSITES)


def _last4(text: str) -> str | None:
    match = re.search(r"(\d{4})\s*$", text)
    return match.group(1) if match else None


def _decode(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise AmazonParseError("This file is not a readable CSV (expected UTF-8 text).") from None


def _read_table(content: bytes) -> tuple[dict[str, int], csv.reader]:
    reader = csv.reader(io.StringIO(_decode(content)))
    try:
        header = next(reader)
    except StopIteration:
        raise AmazonParseError("This file is empty.") from None
    except csv.Error:
        raise AmazonParseError("This file is not a readable CSV.") from None
    index: dict[str, int] = {}
    for i, name in enumerate(header):
        index.setdefault(_norm(name), i)
    return index, reader


def _rows(reader: csv.reader, counter: _Counter):
    try:
        for row in reader:
            counter.tick()
            if any(cell.strip() for cell in row):
                yield row
    except csv.Error:
        raise AmazonParseError("This file is not a readable CSV.") from None


def _require(index: dict[str, int], aliases: tuple[str, ...], label: str) -> int:
    col = _find(index, aliases)
    if col is None:
        raise AmazonParseError(f"Missing required column: {label}")
    return col


def _is_order_table(index: dict[str, int]) -> bool:
    return _find(index, ORDER_DATE) is not None or _find(index, REFUND_AMOUNT) is None


def _parse_orders(index, reader, counter: _Counter, items: list[ParsedItem]) -> None:
    c_order = _require(index, ORDER_ID, "Order ID")
    c_date = _require(index, ORDER_DATE, "Order Date")
    c_name = _require(index, PRODUCT_NAME, "Product Name")
    c_qty = _require(index, QUANTITY, "Quantity")
    c_total = _find(index, ITEM_TOTAL)
    c_sub = _find(index, SUBTOTAL)
    if c_total is None and c_sub is None:
        raise AmazonParseError("Missing required column: Total Owed")
    c_sub_tax = _find(index, SUBTOTAL_TAX)
    c_ship = _find(index, SHIP_DATE)
    c_asin = _find(index, ASIN)
    c_pay = _find(index, PAYMENT)
    c_status = _find(index, ORDER_STATUS)
    c_dept = _find(index, DEPARTMENT)
    c_site = _find(index, WEBSITE)
    c_addr = _find(index, SHIPPING_ADDRESS)

    for row in _rows(reader, counter):
        counter.read_row()
        order_id = _cell(row, c_order)
        if not order_id or len(order_id) > MAX_ORDER_ID:
            counter.rows_skipped += 1
            continue
        line_no = counter.lines.get(order_id, 0)
        counter.lines[order_id] = line_no + 1

        if _excluded_site(_cell(row, c_site)):
            counter.rows_skipped += 1
            continue
        order_date = _parse_date(_cell(row, c_date))
        if c_total is not None:
            total = _parse_money(_cell(row, c_total))
        else:
            sub = _parse_money(_cell(row, c_sub))
            tax = _parse_money(_cell(row, c_sub_tax)) if c_sub_tax is not None else Decimal(0)
            total = None if sub is None else sub + (tax or Decimal(0))
        try:
            quantity = int(_cell(row, c_qty))
        except ValueError:
            quantity = None
        if order_date is None or total is None or quantity is None:
            counter.rows_skipped += 1
            continue
        if "cancel" in _cell(row, c_status).lower():
            continue
        items.append(
            ParsedItem(
                order_id=order_id,
                line_no=line_no,
                order_date=order_date,
                ship_date=_parse_date(_cell(row, c_ship)),
                asin=_clean_asin(_cell(row, c_asin)),
                product_name=_cell(row, c_name)[:MAX_PRODUCT_NAME],
                quantity=quantity,
                item_total=total,
                payment_last4=_last4(_cell(row, c_pay)),
                cancelled=False,
                department=_clean_text(_cell(row, c_dept)),
            )
        )
        counter.item_addresses.append(_norm_address(_cell(row, c_addr)))


def _refund_completed(status: str) -> bool:
    return status.strip().lower() == "completed"


def _parse_refunds(index, reader, counter: _Counter, refunds: list[ParsedRefund]) -> None:
    c_order = _require(index, ORDER_ID, "Order ID")
    c_amount = _require(index, REFUND_AMOUNT, "Refund Amount")
    date_cols = [index[a] for a in REFUND_DATES if a in index]
    if not date_cols:
        raise AmazonParseError("Missing required column: Refund Date")
    c_asin = _find(index, ASIN)
    c_status = _find(index, REFUND_STATUS)
    c_site = _find(index, WEBSITE)

    for row in _rows(reader, counter):
        counter.read_row()
        order_id = _cell(row, c_order)
        if not order_id or len(order_id) > MAX_ORDER_ID:
            counter.rows_skipped += 1
            continue
        # Numbered before any filtering, like order lines.
        line_no = counter.refund_lines.get(order_id, 0)
        counter.refund_lines[order_id] = line_no + 1
        if c_status is not None and not _refund_completed(_cell(row, c_status)):
            continue
        if _excluded_site(_cell(row, c_site)):
            counter.rows_skipped += 1
            continue
        amount = _parse_money(_cell(row, c_amount))
        refund_date = next((d for d in (_parse_date(_cell(row, c)) for c in date_cols) if d), None)
        if amount is None or refund_date is None:
            counter.rows_skipped += 1
            continue
        refunds.append(ParsedRefund(order_id, line_no, _clean_asin(_cell(row, c_asin)), amount, refund_date))


def _parse_returns(index, reader, counter: _Counter) -> None:
    """Return Requests.csv: which ASINs came back per order. Used only to fill
    in refund rows that carry no ASIN of their own. Optional enrichment: its rows
    are not counted as read or skipped."""
    c_order = _require(index, ORDER_ID, "Order ID")
    c_asin = _require(index, ASIN, "ASIN")
    for row in _rows(reader, counter):
        order_id = _cell(row, c_order)
        asin = _clean_asin(_cell(row, c_asin))
        if order_id and len(order_id) <= MAX_ORDER_ID and asin is not None:
            counter.returned_asins.setdefault(order_id, set()).add(asin)


def _fill_refund_asins(refunds: list[ParsedRefund], returned: dict[str, set[str]]) -> list[ParsedRefund]:
    out = []
    for r in refunds:
        asins = returned.get(r.order_id, ())
        if r.asin is None and len(asins) == 1:
            r = dataclasses.replace(r, asin=next(iter(asins)))
        out.append(r)
    return out


def _parse_csv(content: bytes, counter: _Counter, items: list, refunds: list) -> None:
    index, reader = _read_table(content)
    if _is_order_table(index):
        _parse_orders(index, reader, counter, items)
    else:
        _parse_refunds(index, reader, counter, refunds)


def _basename(name: str) -> str:
    return name.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _member_kind(name: str) -> str | None:
    base = _basename(name)
    if not base.endswith(".csv"):
        return None
    if base in ORDER_MEMBER_NAMES or base.startswith(ORDER_MEMBER_PREFIXES):
        return "orders"
    if base in REFUND_MEMBER_NAMES or base.startswith(REFUND_MEMBER_PREFIXES):
        return "refunds"
    if base in RETURN_MEMBER_NAMES:
        return "returns"
    return None


def _parse_zip(content: bytes, counter: _Counter, items: list, refunds: list) -> None:
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise AmazonParseError("This file is not a valid ZIP archive.") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_MEMBERS:
            raise AmazonParseError(f"This ZIP has more than {MAX_ZIP_MEMBERS} files, which is over the limit.")
        # Orders before refunds so refunds are always read after the order rows.
        wanted = sorted(
            ((kind, info) for info in infos if not info.is_dir() and (kind := _member_kind(info.filename))),
            key=lambda pair: pair[0] != "orders",
        )
        if not any(kind != "returns" for kind, _ in wanted):
            raise AmazonParseError("No order history file was found in this ZIP.")
        for kind, info in wanted:
            if info.file_size > MAX_MEMBER_BYTES:
                raise AmazonParseError("A file inside this ZIP is too large.")
            if info.file_size / max(info.compress_size, 1) > MAX_COMPRESSION_RATIO:
                raise AmazonParseError("A file inside this ZIP compresses suspiciously well and was refused.")
            try:
                with zf.open(info) as handle:
                    data = handle.read(MAX_MEMBER_BYTES + 1)
            except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError):
                raise AmazonParseError("A file inside this ZIP could not be read.") from None
            if len(data) > MAX_MEMBER_BYTES:
                raise AmazonParseError("A file inside this ZIP is too large.")
            if kind == "returns":
                try:  # optional enrichment: a bad file must not abort the import
                    index, reader = _read_table(data)
                    _parse_returns(index, reader, counter)
                except AmazonParseError:
                    pass
            else:
                _parse_csv(data, counter, items, refunds)


def _flag_shipped_elsewhere(items: list[ParsedItem], addresses: list[str]) -> list[ParsedItem]:
    """Home addresses are those on >= 10% of the file's kept lines (two after a
    move). A line with a known address that isn't one of them shipped elsewhere."""
    if not items or len(addresses) != len(items):
        return items
    counts: dict[str, int] = {}
    for addr in addresses:
        if addr:
            counts[addr] = counts.get(addr, 0) + 1
    home = {a for a, n in counts.items() if n * HOME_ADDRESS_SHARE >= len(items)}
    return [
        dataclasses.replace(item, shipped_elsewhere=True) if addr and addr not in home else item
        for item, addr in zip(items, addresses)
    ]


def parse_export(content: bytes, filename: str) -> tuple[list[ParsedItem], list[ParsedRefund], ParseMeta]:
    """Parse an uploaded export. Cancelled items are dropped. `filename` is
    only advisory (the kind is detected from the bytes) and is never opened."""
    if not content:
        raise AmazonParseError("This file is empty.")
    items: list[ParsedItem] = []
    refunds: list[ParsedRefund] = []
    counter = _Counter()
    if content[:4] == b"PK\x03\x04":
        _parse_zip(content, counter, items, refunds)
        kind = "zip"
    else:
        _parse_csv(content, counter, items, refunds)
        kind = "csv"
    items = _flag_shipped_elsewhere(items, counter.item_addresses)
    refunds = _fill_refund_asins(refunds, counter.returned_asins)
    return items, refunds, ParseMeta(kind, counter.rows_read, counter.rows_skipped)
