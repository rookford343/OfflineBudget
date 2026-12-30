"""Thin client for the SimpleFIN Bridge protocol (https://www.simplefin.org/protocol.html).

SimpleFIN's amount convention matches OfflineBudget's ParsedRow convention:
positive = credit/income, negative = debit/charge. No sign flip needed.
"""
from __future__ import annotations
import base64
import binascii
import logging
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import unquote, urlsplit, urlunsplit

import httpx

# httpx logs every request line (`HTTP Request: GET <full url>`) at INFO, and
# the access URL carries the credential as userinfo. Requests below pass the
# credential as `auth=` instead, so the URL httpx sees has none; these levels
# are belt-and-braces against any future call that forgets.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


# SimpleFIN Bridge refreshes from the bank while the request is open, so a
# normal response can take 20s+. Wait up to two minutes for the body, but fail
# fast when the Bridge can't even be reached.
_FETCH_TIMEOUT = httpx.Timeout(120.0, connect=15.0)


class SimpleFinError(Exception):
    """Raised on any SimpleFIN claim/fetch failure -- callers catch per-connection/per-account."""


# The only hosts this app ever talks to. A setup token is user-supplied base64
# that decodes to the URL we POST to, and the access URL comes back from that
# server, so both are checked here before any request: otherwise a crafted
# token could point the server at anything on the home network.
_SIMPLEFIN_HOSTS = ("beta-bridge.simplefin.org", "bridge.simplefin.org")


def _simplefin_url(url: str) -> str:
    """The same URL rebuilt on its allowlisted host, or SimpleFinError.

    Rebuilt rather than returned as-is, so the host in the request always
    comes from the constant above, never from the input."""
    parsed = urlsplit(url)
    host = next((h for h in _SIMPLEFIN_HOSTS if parsed.hostname == h), None)
    if parsed.scheme != "https" or host is None or parsed.port not in (None, 443):
        raise SimpleFinError("That isn't a SimpleFIN Bridge URL. Paste the setup token from SimpleFIN Bridge.")
    userinfo = parsed.netloc.rsplit("@", 1)[0] + "@" if "@" in parsed.netloc else ""
    return urlunsplit(("https", userinfo + host, parsed.path, parsed.query, ""))


def _split_credentials(url: str) -> tuple[str, tuple[str, str] | None]:
    """(`url` without userinfo, (user, password) or None) for httpx's `auth=`."""
    parsed = urlsplit(url)
    auth = None
    if parsed.username is not None:
        auth = (unquote(parsed.username), unquote(parsed.password or ""))
    clean = urlunsplit((parsed.scheme, parsed.netloc.rsplit("@", 1)[-1], parsed.path, parsed.query, ""))
    return clean, auth


@dataclass
class SimpleFinAccount:
    id: str
    name: str
    org_name: str
    balance: Decimal
    currency: str


@dataclass
class SimpleFinTransaction:
    id: str
    posted: datetime
    amount: Decimal
    description: str
    # The full, unmapped record SimpleFIN sent for this transaction --
    # everything above is a deliberately narrow projection of it. Always
    # populated by fetch_transactions (free, it's the dict already in hand);
    # whether it gets PERSISTED is a separate decision made by the caller
    # based on User.debug_capture_raw_bank_data. Defaulted to {} rather than
    # required so existing hand-built test fixtures that don't care about raw
    # capture keep constructing this the same way they always have.
    raw: dict = field(default_factory=dict)
    # True for a not-yet-posted transaction, which SimpleFIN only returns
    # when asked with pending=1. Callers must never import these as real
    # activity: the posted copy arrives later, often under a new id.
    pending: bool = False
    # When the purchase happened (SimpleFIN transacted_at), for a POSTED record
    # that carries one; None otherwise. `posted` stays the posting time.
    transacted: datetime | None = None


def _describe_http_error(exc: httpx.HTTPError) -> str:
    """Human label for an httpx failure that never includes the exception text.

    httpx embeds the full request URL in its messages, and a SimpleFIN access
    or claim URL carries its credential as userinfo -- so only the status code
    or the exception class name may leave this module.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code >= 500:
            return f"SimpleFIN server error, will retry next sync (HTTP {code})"
        if code in (401, 402, 403):
            return f"access was refused, reconnect may be needed (HTTP {code})"
        return f"unexpected response (HTTP {code})"
    return type(exc).__name__


def claim_setup_token(setup_token: str, timeout: float = 15.0) -> str:
    """Exchange a one-time SimpleFIN setup token for a permanent access URL.

    The setup token is base64 of a claim URL. POSTing to that URL (empty body)
    returns the access URL as the response body -- this exchange only works once.
    """
    try:
        claim_url = base64.b64decode(setup_token, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError) as exc:
        raise SimpleFinError(f"Invalid setup token: {exc}") from exc

    claim_url, auth = _split_credentials(_simplefin_url(claim_url))
    try:
        resp = httpx.post(claim_url, timeout=timeout, **({"auth": auth} if auth else {}))
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise SimpleFinError(f"Failed to claim setup token: {_describe_http_error(exc)}") from exc

    access_url = resp.text.strip()
    if not access_url.startswith("http"):
        raise SimpleFinError("Claim response did not return a valid access URL")
    return _simplefin_url(access_url)


def fetch_accounts(access_url: str, timeout: httpx.Timeout | float = _FETCH_TIMEOUT) -> list[SimpleFinAccount]:
    """Fetch account metadata + balances only (no transactions) -- used for the
    initial link-mapping step in Settings."""
    data = _get(access_url, params={"balances-only": "1"}, timeout=timeout)
    accounts = []
    for a in data.get("accounts", []):
        try:
            accounts.append(SimpleFinAccount(
                id=a["id"],
                name=a.get("name", "Unknown"),
                org_name=(a.get("org") or {}).get("name", ""),
                balance=Decimal(str(a["balance"])),
                currency=a.get("currency", "USD"),
            ))
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise SimpleFinError(f"SimpleFIN returned a malformed account record: {exc}") from exc
    return accounts


def fetch_transactions(
    access_url: str, account_id: str, since: datetime, timeout: httpx.Timeout | float = _FETCH_TIMEOUT,
    *, include_pending: bool = False,
) -> tuple[list[SimpleFinTransaction], Decimal, datetime | None]:
    """Fetch transactions for one account posted after `since`. Returns
    (transactions, current_balance, balance_date) -- SimpleFIN returns the
    account's live balance alongside its transactions in the same response.

    balance_date is SimpleFIN's own "balance-date" field: when the returned
    balance was actually true at the institution, which can lag real-world
    posting by days (a payment leaves checking immediately but a card
    issuer's own balance can take days to reflect it). None when the
    aggregator/institution doesn't supply it -- callers fall back to
    trusting the balance unconditionally, the pre-existing behavior.

    include_pending asks SimpleFIN for not-yet-posted transactions too; they
    come back flagged `pending=True`. Not every institution supplies them."""
    params = {"account": account_id, "start-date": int(since.timestamp())}
    if include_pending:
        params["pending"] = 1
    data = _get(access_url, params=params, timeout=timeout)
    accounts = data.get("accounts", [])
    if not accounts:
        raise SimpleFinError(f"SimpleFIN returned no data for account {account_id}")
    account = accounts[0]
    try:
        balance = Decimal(str(account["balance"]))
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise SimpleFinError(f"SimpleFIN returned a malformed account record: {exc}") from exc

    balance_date: datetime | None = None
    raw_balance_date = account.get("balance-date")
    if raw_balance_date is not None:
        try:
            balance_date = datetime.fromtimestamp(raw_balance_date)
        except (TypeError, ValueError, OSError):
            balance_date = None  # malformed balance-date shouldn't fail the whole sync

    txns = []
    for t in account.get("transactions", []):
        try:
            is_pending = bool(t.get("pending"))
            # A pending record may carry posted=0 or no posted at all; it is
            # never imported, so fall back to when it was transacted.
            posted_ts = (t.get("posted") or t.get("transacted_at") or 0) if is_pending else t["posted"]
            txns.append(SimpleFinTransaction(
                id=t["id"],
                posted=datetime.fromtimestamp(posted_ts),
                amount=Decimal(str(t["amount"])),
                description=t.get("description") or t.get("payee") or "Unknown",
                raw=t,
                pending=is_pending,
                transacted=_transacted(t, is_pending),
            ))
        except (KeyError, TypeError, ValueError, InvalidOperation, OSError) as exc:
            raise SimpleFinError(f"SimpleFIN returned a malformed transaction record: {exc}") from exc
    return txns, balance, balance_date


def _transacted(t: dict, is_pending: bool) -> datetime | None:
    ts = t.get("transacted_at")
    if is_pending or not ts:
        return None
    try:
        return datetime.fromtimestamp(ts)
    except (TypeError, ValueError, OSError):
        return None  # a bad optional field never fails the sync


def _get(access_url: str, params: dict, timeout: httpx.Timeout | float) -> dict:
    # One retry, timeouts only: SimpleFIN allows ~24 requests/day, and a 4xx/5xx
    # (401/403 especially) will not get better by asking again.
    resp = None
    for attempt in (1, 2):
        try:
            base_url, auth = _split_credentials(_simplefin_url(access_url))
            resp = httpx.get(f"{base_url}/accounts", params=params, timeout=timeout, **({"auth": auth} if auth else {}))
            resp.raise_for_status()
            break
        except httpx.TimeoutException as exc:
            if attempt == 2:
                raise SimpleFinError(f"SimpleFIN request failed: {_describe_http_error(exc)}") from exc
        except httpx.HTTPError as exc:
            raise SimpleFinError(f"SimpleFIN request failed: {_describe_http_error(exc)}") from exc
    try:
        return resp.json()
    except ValueError as exc:
        raise SimpleFinError(f"SimpleFIN returned invalid JSON: {exc}") from exc
