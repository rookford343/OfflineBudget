"""Security regression tests: one per fixed Bandit (ruff S-rule) finding or
security defect. Each feeds the previously-unsafe input and asserts the code
now refuses or neutralizes it.

  - S105 JWT_SECRET: a missing secret, or the one published in this public
    repo, must never sign tokens; the app generates a random one instead.
  - S110 audit middleware: a failing audit write is logged, never silently
    swallowed, and never breaks the request it was auditing.
  - bonus plans: another user's plan or item is 404, never readable or editable.
  - bonus allocation: another user's account in the allocation steps is 404, and nothing is saved.
  - bonus allocation keep step: another user's account is 404 (save and preview), a non-checking account is 422.
  - checking level: another user's account (read, topped up, topped up from,
    or swept to) is 404, and no rule is saved.
  - plaid token in responses: the Plaid access token never appears in any
    /bank-sync response body across a link/sync/disconnect flow.
  - plaid token logging: the access token and PLAID_SECRET never appear in a
    log line across the exchange, sync and error paths.
  - plaid auth: /plaid/link-token, /plaid/exchange and /plaid/first-import
    are 401 anonymous and 403 for a View Only member.
  - plaid error detail: a failed /plaid/exchange's error detail never echoes
    the request body (the public token).
  - plaid link-token ownership: an update-mode link token for another user's
    connection is 404, never revealing that the connection exists.
  - bank-sync credential audit: /bank-sync/connect and /bank-sync/plaid/exchange
    request bodies (SimpleFIN setup_token, Plaid public_token) are never
    captured into audit_logs.body_summary, even when body capture works.
  - daily email since-lines: a pending merchant named like markup is HTML-escaped
    in the email body, never emitted as a tag.
  - delete account with change history: DELETE /auth/me for a user who has
    stored snapshots and readings succeeds and leaves none of them behind.
  - delete account with rows in every owned table: DELETE /auth/me succeeds for
    a user with a bank connection and link, card pending charge and import,
    rule, scenario with override and proposed item, trip with item, wish item
    with a wish option cycle, planned transfer and history; none of their rows
    remain, and a second user's rows are untouched.
  - delete account with a linked login: the linked user survives, unlinked.
  - table ownership guard: every table is user-owned (directly or through a
    foreign key) or on the explicit global allowlist, so a new unowned table
    fails loudly instead of re-breaking account deletion.
  - planned expense ownership: preview, create and patch with another user's
    card_id, account_id, funding_account_id or category_id (and the preview's
    account_id query param) are 404 and write nothing.
  - recurring item owner_id ownership: create and patch with another user's
    household member as owner_id are 404 and write nothing -- mirrors the
    category_id/account_id ownership checks above, applied to the owner-tag
    feature's own FK.
  - spa static traversal: encoded and raw ../ paths never read files outside the
    frontend dist directory (.env, the database, source, pyproject), nor
    through a symlink inside it that points outside.
  - category history foreign category: /spending/category-history for another user's
    category is 404 and never echoes its name; the caller's own category reads.
  - cors foreign origin: a preflight from an origin not in ALLOWED_ORIGINS gets no
    Access-Control-Allow-Origin header.
  - scheduler gate: with SCHEDULER_ENABLED off (the default) the app never starts the
    in-process scheduler, so only the production instance runs bank sync and emails.
  - api docs off: /api/docs, /api/redoc and the OpenAPI schema (and the old /docs paths)
    are 404 unless API_DOCS_ENABLED is set.
  - api routes with the SPA mounted: no API route path ends in "/" (a trailing-slash route
    only worked through a redirect the SPA catch-all swallows), and GET /api/goals is
    200 JSON, never the SPA, with the frontend mounted.
  - preview leaves no trace: POST /api/planned-expenses/preview writes no audit_logs row
    (a draft's name and amount never persist), while a real create is still audited.
  - one-off outflow amount: a planned-expense preview or create with an amount of zero or
    less for an outflow is 422 and writes nothing.
  - home CA name constraints: the private CA is pathlen:0 and name-constrained to the
    app's hostnames, so a certificate for any other domain signed by it fails
    openssl verify (tests in test_run_scripts.py).
  - simplefin credentials in errors: an httpx failure (HTTP 500, 403, connect error)
    on a fetch or on the setup-token claim raises a SimpleFinError whose text carries
    no URL userinfo, and sync_connection stores/logs none of it in last_error; the
    daily email and the connections API redact a credentialed URL already in a legacy
    last_error row; redact_secrets strips credentialed/SimpleFIN URLs and long tokens.
  - simplefin credential in httpx logs: a fetch with a credentialed access URL sends
    the credential as a Basic auth header on a userinfo-free URL, and no log record
    (httpx logs the request URL at INFO) contains it; httpx/httpcore loggers stay at WARNING.
  - redact_secrets ReDoS: a 1 MB run of scheme characters redacts in well under a second.
  - legacy last_error with a credentialed URL: the Plaid sweep warning log and the
    /bank-sync/sync-now errors list redact it.
  - last_error in the daily email HTML: markup in a stored error (or an account name) is
    HTML-escaped, never emitted as a tag.
  - cross-references in test_run_scripts.py: production serves HTTPS only
    (test_production__*), production binds loopback only by default
    (test_production__default__binds_loopback_only), dev binds loopback with the scheduler off
    (test_dev__check__loopback_and_scheduler_off), and dev refuses the live database
    by path, symlink, hard link and case (test_dev__*live_db__refuses).
"""
import logging
from decimal import Decimal
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.config import Settings, _PUBLISHED_DEFAULT_SECRET
from backend.middleware import AuditMiddleware


@pytest.mark.parametrize("configured", [None, "", _PUBLISHED_DEFAULT_SECRET])
def test_jwt_secret__missing_or_published_default__is_replaced_by_a_random_one(monkeypatch, configured):
    if configured is None:
        monkeypatch.delenv("JWT_SECRET", raising=False)
    else:
        monkeypatch.setenv("JWT_SECRET", configured)
    first = Settings(_env_file=None)
    second = Settings(_env_file=None)
    assert first.JWT_SECRET not in ("", _PUBLISHED_DEFAULT_SECRET)
    assert len(first.JWT_SECRET) >= 32
    assert first.JWT_SECRET != second.JWT_SECRET


def test_jwt_secret__configured_value__is_kept(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "a-real-operator-chosen-secret-value-1234567890")
    assert Settings(_env_file=None).JWT_SECRET == "a-real-operator-chosen-secret-value-1234567890"


def _audited_app():
    app = FastAPI()
    app.add_middleware(AuditMiddleware)

    @app.post("/thing")
    def thing():
        return {"ok": True}

    return app


@pytest.mark.parametrize("failure_point", ["open", "commit"])
def test_audit_middleware__audit_write_fails__request_succeeds_and_failure_is_logged(caplog, failure_point):
    class _BrokenSession:
        def add(self, _):
            pass

        def commit(self):
            raise RuntimeError("disk full")

        def close(self):
            pass

    def _session():
        if failure_point == "open":
            raise RuntimeError("database locked")
        return _BrokenSession()

    with patch("backend.middleware.SessionLocal", side_effect=_session), caplog.at_level(logging.WARNING):
        resp = TestClient(_audited_app()).post("/thing", json={})
    assert resp.status_code == 200
    assert any("Audit log write failed" in r.getMessage() for r in caplog.records)


# --- JWT handling (python-jose replaced by PyJWT: jose's algorithm-confusion
# CVE-2026-85394 and its unmaintained ecdsa/rsa dependencies). Tokens are
# built by hand so these hold whatever library sits underneath. ---
import base64
import hashlib
import hmac
import json
import time

from backend.auth import create_access_token, decode_token
from backend.config import settings


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _token(header: dict, payload: dict, secret: str | None = None, alg: str = "sha256") -> str:
    signing_input = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(payload).encode())}"
    if secret is None:
        return signing_input + "."
    sig = hmac.new(secret.encode(), signing_input.encode(), getattr(hashlib, alg)).digest()
    return f"{signing_input}.{_b64(sig)}"


def _claims(**extra):
    return {"sub": "1", "username": "u", "exp": int(time.time()) + 3600, **extra}


def test_jwt__a_token_we_issued__round_trips():
    assert decode_token(create_access_token(7, "alice"))["sub"] == "7"


@pytest.mark.parametrize("token", [
    pytest.param(lambda: _token({"alg": "none", "typ": "JWT"}, _claims()), id="alg_none_unsigned"),
    pytest.param(lambda: _token({"alg": "HS256", "typ": "JWT"}, _claims(), secret="someone-elses-secret"), id="wrong_secret"),
    pytest.param(lambda: _token({"alg": "HS512", "typ": "JWT"}, _claims(), secret=settings.JWT_SECRET, alg="sha512"),
                 id="unexpected_algorithm"),
    pytest.param(lambda: _token({"alg": "HS256", "typ": "JWT"}, _claims(exp=int(time.time()) - 10),
                                secret=settings.JWT_SECRET), id="expired"),
    pytest.param(lambda: "not.a.jwt", id="garbage"),
])
def test_jwt__forged_or_stale_tokens__decode_to_nothing(token):
    assert decode_token(token()) == {}


# --- CodeQL alerts (2026-10-12) ---
# py/full-ssrf: a pasted SimpleFIN setup token decodes to the URL the server
# POSTs to, so a crafted token could aim the server at the home network.
# py/stack-trace-exposure: raw exception text reached the Wish List response.
# py/regex-injection: a user-supplied regex ran unbounded (catastrophic
# backtracking hangs a worker); rules now use escaped wildcards.
from datetime import date
from unittest.mock import MagicMock

from backend.services import simplefin_client
from backend.services.rules_engine import test_rule as rule_matches
from backend.services.simplefin_client import SimpleFinError, claim_setup_token


def _setup_token(url: str) -> str:
    return base64.b64encode(url.encode()).decode()


@pytest.mark.parametrize("claim_url", [
    "http://192.168.1.1/admin",
    "https://192.168.1.1/simplefin/claim/x",
    "https://evil.example/simplefin/claim/x",
    "https://beta-bridge.simplefin.org.evil.example/claim",
    "http://beta-bridge.simplefin.org/simplefin/claim/x",
    "file:///etc/passwd",
])
def test_claim_setup_token__url_off_simplefin__refused_before_any_request(claim_url):
    with patch.object(simplefin_client.httpx, "post") as post:
        with pytest.raises(SimpleFinError):
            claim_setup_token(_setup_token(claim_url))
    post.assert_not_called()


def test_claim_setup_token__simplefin_url__posts_there_and_checks_the_access_url():
    resp = MagicMock(text="https://user:pw@beta-bridge.simplefin.org/simplefin", raise_for_status=lambda: None)
    with patch.object(simplefin_client.httpx, "post", return_value=resp) as post:
        assert claim_setup_token(_setup_token("https://beta-bridge.simplefin.org/simplefin/claim/abc")) \
            == "https://user:pw@beta-bridge.simplefin.org/simplefin"
    assert post.call_args.args[0] == "https://beta-bridge.simplefin.org/simplefin/claim/abc"


def test_claim_setup_token__returned_access_url_off_simplefin__refused():
    resp = MagicMock(text="https://user:pw@10.0.0.5/simplefin", raise_for_status=lambda: None)
    with patch.object(simplefin_client.httpx, "post", return_value=resp):
        with pytest.raises(SimpleFinError):
            claim_setup_token(_setup_token("https://beta-bridge.simplefin.org/simplefin/claim/abc"))


def test_fetch__stored_access_url_off_simplefin__refused_before_any_request():
    with patch.object(simplefin_client.httpx, "get") as get:
        with pytest.raises(SimpleFinError):
            simplefin_client.fetch_accounts("https://user:pw@127.0.0.1:8000/simplefin")
    get.assert_not_called()


def test_wish_plan__unexpected_error__reaches_the_client_as_a_generic_message(db_session):
    from backend.tests.test_wish_plan import _seed, _wish
    from backend.services import wish_plan
    from backend.services.wish_plan import build_plan
    u, acct = _seed(db_session)
    _wish(db_session, u, "Laptop", 0, "1000.00")
    db_session.commit()
    with patch.object(wish_plan, "monthly_payment", side_effect=ValueError("/srv/app/secret internals")):
        plan = build_plan(db_session, u, acct.id, date.today())
    error = plan["items"][0]["options"][0]["error"]
    assert error and "secret internals" not in error and "/srv" not in error


@pytest.mark.parametrize("pattern,description,expected", [
    pytest.param("SPOT*FY", "SPOTIFY USA 1234", True, id="star_matches_anything"),
    pytest.param("spotify", "SPOTIFY USA", True, id="case_insensitive"),
    pytest.param("SPOTIFY|NETFLIX", "NETFLIX.COM", False, id="pipe_is_literal_not_alternation"),
    pytest.param("A.B", "AXB", False, id="dot_is_literal"),
])
def test_rule_wildcard__matches_literally_except_star(pattern, description, expected):
    assert rule_matches(pattern, "regex", description) is expected


def test_rule_wildcard__catastrophic_regex__is_literal_and_fast():
    started = time.monotonic()
    assert rule_matches("(a+)+$", "regex", "a" * 40 + "!") is False
    assert time.monotonic() - started < 1


def test_bonus_plans_are_user_scoped(db_session):
    from datetime import date
    from decimal import Decimal
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend import models
    from backend.dependencies import get_current_user
    from backend.routers import bonus_plans as bonus_router

    def client(user):
        app = FastAPI()
        app.include_router(bonus_router.router)
        app.dependency_overrides[bonus_router.get_db] = lambda: db_session
        app.dependency_overrides[get_current_user] = lambda: user
        return TestClient(app)

    owner = models.User(username="bp-owner", hashed_password="x", display_name="O")
    other = models.User(username="bp-other", hashed_password="x", display_name="X")
    db_session.add_all([owner, other])
    db_session.flush()
    acct = models.Account(user_id=owner.id, name="C", type=models.AccountType.checking, current_balance=Decimal("1"))
    db_session.add(acct)
    db_session.flush()
    item = models.RecurringItem(user_id=owner.id, account_id=acct.id, name="Bonus", amount=Decimal("1"),
                                type=models.RecurringType.income, frequency=models.RecurringFrequency.yearly,
                                month_of_year=4, day_of_month=15, start_date=date(2026, 1, 1))
    db_session.add(item)
    db_session.commit()
    body = {"recurring_item_id": item.id, "target_pct": "20", "salary_lag_years": 1, "withholding_pct": "30", "years": []}
    assert client(other).post("/bonus-plans", json=body).status_code == 404
    plan_id = client(owner).post("/bonus-plans", json=body).json()["id"]
    assert client(other).put(f"/bonus-plans/{plan_id}", json=body).status_code == 404
    assert client(other).delete(f"/bonus-plans/{plan_id}").status_code == 404
    assert client(other).get("/bonus-plans").json() == []


def test_bonus_allocation_is_user_scoped(db_session):
    """Another user's account named in a bonus allocation step (or as the
    shortfall account) is 404, never silently saved against the caller's
    own allocation."""
    from decimal import Decimal
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend import models
    from backend.dependencies import get_current_user
    from backend.routers import bonus_plans as bonus_router

    def client(user):
        app = FastAPI()
        app.include_router(bonus_router.router)
        app.dependency_overrides[bonus_router.get_db] = lambda: db_session
        app.dependency_overrides[get_current_user] = lambda: user
        return TestClient(app)

    owner = models.User(username="ba-owner", hashed_password="x", display_name="O")
    other = models.User(username="ba-other", hashed_password="x", display_name="X")
    db_session.add_all([owner, other])
    db_session.flush()
    other_acct = models.Account(user_id=other.id, name="Other's Savings", type=models.AccountType.savings,
                                current_balance=Decimal("1"))
    db_session.add(other_acct)
    db_session.commit()

    body = {
        "steps": [{"account_id": other_acct.id, "kind": "fixed", "value": "1000"}],
        "shortfall_account_id": None, "shortfall_round_to": None,
    }
    assert client(owner).put("/bonus-plans/allocation", json=body).status_code == 404
    assert client(owner).get("/bonus-plans/allocation").json()["steps"] == []

    shortfall_body = {
        "steps": [], "shortfall_account_id": other_acct.id, "shortfall_round_to": None,
    }
    assert client(owner).put("/bonus-plans/allocation", json=shortfall_body).status_code == 404
    assert client(owner).get("/bonus-plans/allocation").json()["shortfall_account_id"] is None


def test_bonus_keep_step_refuses_foreign_and_non_checking_accounts(db_session):
    """A keep step on another user's account is 404 on both save and preview
    (nothing saved), and on the caller's own non-checking account it is 422:
    the money a keep step holds stays in the bonus's checking account."""
    from decimal import Decimal
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend import models
    from backend.dependencies import get_current_user
    from backend.routers import bonus_plans as bonus_router

    def client(user):
        app = FastAPI()
        app.include_router(bonus_router.router)
        app.dependency_overrides[bonus_router.get_db] = lambda: db_session
        app.dependency_overrides[get_current_user] = lambda: user
        return TestClient(app)

    owner = models.User(username="bk-owner", hashed_password="x", display_name="O")
    other = models.User(username="bk-other", hashed_password="x", display_name="X")
    db_session.add_all([owner, other])
    db_session.flush()
    foreign = models.Account(user_id=other.id, name="Other's Checking", type=models.AccountType.checking,
                             current_balance=Decimal("1"))
    savings = models.Account(user_id=owner.id, name="Savings", type=models.AccountType.savings,
                             current_balance=Decimal("1"))
    db_session.add_all([foreign, savings])
    db_session.commit()

    foreign_body = {"steps": [{"account_id": foreign.id, "kind": "keep"}]}
    assert client(owner).put("/bonus-plans/allocation", json=foreign_body).status_code == 404
    assert client(owner).post("/bonus-plans/allocation/preview", json=foreign_body).status_code == 404
    savings_body = {"steps": [{"account_id": savings.id, "kind": "keep"}]}
    assert client(owner).put("/bonus-plans/allocation", json=savings_body).status_code == 422
    assert client(owner).post("/bonus-plans/allocation/preview", json=savings_body).status_code == 422
    assert client(owner).get("/bonus-plans/allocation").json()["steps"] == []


def test_checking_level_is_user_scoped(db_session):
    """Another user's account named anywhere in /forecast/checking-level is
    404 -- never readable, and never saved into the caller's rule."""
    from decimal import Decimal
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend import models
    from backend.dependencies import get_current_user, get_db
    from backend.routers import forecast as forecast_router

    def client(user):
        app = FastAPI()
        app.include_router(forecast_router.router)
        app.dependency_overrides[get_db] = lambda: db_session
        app.dependency_overrides[get_current_user] = lambda: user
        return TestClient(app)

    owner = models.User(username="cl-owner", hashed_password="x", display_name="O")
    other = models.User(username="cl-other", hashed_password="x", display_name="X")
    db_session.add_all([owner, other])
    db_session.flush()
    mine = models.Account(user_id=owner.id, name="C", type=models.AccountType.checking, current_balance=Decimal("1"))
    my_savings = models.Account(user_id=owner.id, name="S", type=models.AccountType.savings, current_balance=Decimal("1"))
    theirs = models.Account(user_id=other.id, name="Other's Savings", type=models.AccountType.savings,
                            current_balance=Decimal("1"))
    db_session.add_all([mine, my_savings, theirs])
    db_session.commit()

    def body(**over):
        b = {"from_account_id": my_savings.id, "to_account_id": mine.id, "action_threshold": "500",
             "target_floor": "1000", "increment": "1000", "check_day": 1, "is_active": True,
             "sweep_ceiling": None, "sweep_to_account_id": None}
        b.update(over)
        return b

    assert client(owner).get(f"/forecast/checking-level?account_id={theirs.id}").status_code == 404
    assert client(owner).put("/forecast/checking-level", json=body(from_account_id=theirs.id)).status_code == 404
    assert client(owner).put("/forecast/checking-level", json=body(to_account_id=theirs.id)).status_code == 404
    assert client(owner).put("/forecast/checking-level",
                             json=body(sweep_ceiling="3000", sweep_to_account_id=theirs.id)).status_code == 404
    assert db_session.query(models.BufferTransferRule).count() == 0


# --- Plaid (2026-10-25): link, exchange, first import -----------------------
from backend import models
from backend.dependencies import get_current_user, get_db
from backend.routers import bank_sync as bank_sync_router_module
from backend.services import crypto
from backend.services.plaid_client import PlaidAccount, PlaidError
from backend.services.plaid_sync_service import PlaidSyncReport, sync_plaid_connection


def _plaid_app(db_session, user=None):
    app = FastAPI()
    app.include_router(bank_sync_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def _plaid_user(db_session, username="dan-plaid"):
    user = models.User(username=username, hashed_password="x", display_name="D")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def test_plaid_token_never_in_responses(db_session, monkeypatch):
    """The Plaid access token is absent from every /bank-sync response body
    across a full exchange -> link-token -> accounts -> status -> first-import
    -> disconnect flow."""
    monkeypatch.setattr(crypto.settings, "BANK_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    user = _plaid_user(db_session)
    test_client = _plaid_app(db_session, user)

    secret_token = "secret-plaid-access-token-should-never-appear-in-any-response"
    plaid_accounts = [
        PlaidAccount(id="acc-1", name="Checking", mask="1111", type="depository", subtype="checking",
                     current=Decimal("10.00"), available=Decimal("10.00"), limit=None),
    ]
    responses = []

    with patch("backend.routers.bank_sync.exchange_public_token", return_value=(secret_token, "item-flow")), \
         patch("backend.routers.bank_sync.get_plaid_accounts", return_value=plaid_accounts):
        resp = test_client.post("/bank-sync/plaid/exchange", json={"public_token": "pub-flow"})
    responses.append(resp)
    connection_id = resp.json()["connection_id"]

    with patch("backend.routers.bank_sync.create_link_token", return_value="link-tok"):
        responses.append(test_client.post("/bank-sync/plaid/link-token", json={"connection_id": connection_id}))

    with patch("backend.routers.bank_sync.get_plaid_accounts", return_value=plaid_accounts):
        responses.append(test_client.get(f"/bank-sync/{connection_id}/accounts"))

    responses.append(test_client.get("/bank-sync/status"))

    report = PlaidSyncReport(imported=0, matched=0, ignored=0, rows=[])
    with patch("backend.routers.bank_sync.sync_plaid_connection", return_value=report):
        responses.append(test_client.post(f"/bank-sync/{connection_id}/plaid/first-import?confirm=false"))

    with patch("backend.routers.bank_sync.remove_item"):
        responses.append(test_client.delete(f"/bank-sync/{connection_id}"))

    for resp in responses:
        assert secret_token not in resp.text


def test_plaid_token_never_logged(caplog, db_session, monkeypatch):
    """Neither the Plaid access token nor PLAID_SECRET appears in a log line
    across the exchange (router), a real sync (plaid_sync_service, with only
    the network edge mocked), and an error path (a failing sync)."""
    monkeypatch.setattr(crypto.settings, "BANK_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "PLAID_SECRET", "plaid-secret-should-never-leak-9f8e7d")
    user = _plaid_user(db_session)
    test_client = _plaid_app(db_session, user)

    secret_token = "secret-plaid-access-token-should-never-be-logged-a1b2c3"

    with caplog.at_level(logging.DEBUG):
        with patch("backend.routers.bank_sync.exchange_public_token", return_value=(secret_token, "item-log")), \
             patch("backend.routers.bank_sync.get_plaid_accounts", return_value=[]):
            resp = test_client.post("/bank-sync/plaid/exchange", json={"public_token": "pub-log"})
        connection = db_session.get(models.BankConnection, resp.json()["connection_id"])

        import backend.services.plaid_client as plaid_client_module

        with patch.object(plaid_client_module, "sync_page",
                          return_value=plaid_client_module.PlaidSyncPage(
                              added=[], modified=[], removed=[], next_cursor="cursor-1", has_more=False,
                              transactions_update_status="HISTORICAL_UPDATE_COMPLETE")), \
             patch.object(plaid_client_module, "get_accounts", return_value=[]), \
             patch.object(plaid_client_module, "get_last_successful_update", return_value=None), \
             patch.object(plaid_client_module, "get_card_statements", return_value=[]), \
             patch.object(plaid_client_module, "refresh_transactions", return_value=None):
            sync_plaid_connection(db_session, connection, first_import=True)

        with patch.object(plaid_client_module, "sync_page",
                          side_effect=PlaidError("ITEM_LOGIN_REQUIRED", "reconnect needed")):
            with pytest.raises(PlaidError):
                sync_plaid_connection(db_session, connection)

    log_text = "\n".join(r.getMessage() for r in caplog.records)
    assert secret_token not in log_text
    assert "plaid-secret-should-never-leak-9f8e7d" not in log_text


def test_plaid_endpoints_refuse_viewer_and_anonymous(db_session, monkeypatch):
    """/plaid/link-token, /plaid/exchange and /plaid/first-import are 401 with
    no token and 403 for a View Only member -- the same gate every other
    /bank-sync write already enforces via get_current_user."""
    monkeypatch.setattr(crypto.settings, "BANK_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    owner = _plaid_user(db_session, "owner-plaid-auth")
    viewer = models.User(username="viewer-plaid-auth", hashed_password="x", display_name="V",
                         role=models.UserRole.viewer, linked_to_user_id=owner.id)
    db_session.add(viewer)
    db_session.commit()
    db_session.refresh(viewer)

    connection = models.BankConnection(
        user_id=owner.id, provider="plaid", access_url_encrypted=crypto.encrypt("plaid-token"),
    )
    db_session.add(connection)
    db_session.commit()
    db_session.refresh(connection)

    test_client = _plaid_app(db_session)  # no get_current_user override: real auth runs

    def auth(user):
        return {"Authorization": f"Bearer {create_access_token(user.id, user.username)}"}

    calls = [
        ("post", "/bank-sync/plaid/link-token", {"connection_id": None}),
        ("post", "/bank-sync/plaid/exchange", {"public_token": "pub-1"}),
        ("post", f"/bank-sync/{connection.id}/plaid/first-import?confirm=false", None),
    ]
    for method, path, body in calls:
        kwargs = {"json": body} if body is not None else {}
        anon_resp = getattr(test_client, method)(path, **kwargs)
        assert anon_resp.status_code == 401, f"{path} should 401 anonymous, got {anon_resp.status_code}"

        viewer_resp = getattr(test_client, method)(path, headers=auth(viewer), **kwargs)
        assert viewer_resp.status_code == 403, f"{path} should 403 a viewer, got {viewer_resp.status_code}"


def test_plaid_error_detail_has_no_request_body(db_session, monkeypatch):
    """A mocked /plaid/exchange failure's error detail never echoes the
    request body (the public token) -- PlaidError's text comes only from
    Plaid's own error_code/error_message, never the request."""
    monkeypatch.setattr(crypto.settings, "BANK_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    user = _plaid_user(db_session, "dan-plaid-detail")
    test_client = _plaid_app(db_session, user)

    secret_public_token = "public-token-should-not-leak-into-the-error-abc123"
    with patch("backend.routers.bank_sync.exchange_public_token",
               side_effect=PlaidError("INVALID_PUBLIC_TOKEN", "the public token provided was invalid")):
        resp = test_client.post("/bank-sync/plaid/exchange", json={"public_token": secret_public_token})

    assert resp.status_code == 422
    assert secret_public_token not in resp.json()["detail"]


def test_plaid_link_token_other_users_connection_404(db_session, monkeypatch):
    """Requesting an update-mode link token for another user's connection is
    404 -- the ownership check never reveals that the connection exists."""
    monkeypatch.setattr(crypto.settings, "BANK_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    owner = _plaid_user(db_session, "owner-plaid-lt")
    other = _plaid_user(db_session, "other-plaid-lt")
    connection = models.BankConnection(
        user_id=owner.id, provider="plaid", access_url_encrypted=crypto.encrypt("plaid-token"),
    )
    db_session.add(connection)
    db_session.commit()
    db_session.refresh(connection)

    test_client = _plaid_app(db_session, other)

    with patch("backend.routers.bank_sync.create_link_token") as mock_create:
        resp = test_client.post("/bank-sync/plaid/link-token", json={"connection_id": connection.id})

    assert resp.status_code == 404
    mock_create.assert_not_called()


# --- Bank-sync credential bodies kept out of the audit log (2026-10-25) -----
import asyncio

from starlette.requests import Request as _StarletteRequest
from starlette.responses import Response as _StarletteResponse


def _unread_body_request(path: str, body: bytes) -> _StarletteRequest:
    """A Starlette Request whose ASGI body is still sitting unread in the
    receive channel -- i.e. what AuditMiddleware.dispatch sees whenever the
    downstream handler (unlike the stub below) hasn't consumed it first."""
    consumed = False

    async def receive():
        nonlocal consumed
        if consumed:
            return {"type": "http.disconnect"}
        consumed = True
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [],
        "query_string": b"",
    }
    return _StarletteRequest(scope, receive=receive)


async def _call_next_leaves_body_unread(request: _StarletteRequest) -> _StarletteResponse:
    """Stands in for the real downstream app, except it never reads the
    request body -- isolating this test from the real consumed-stream bug
    so body capture succeeds and the skip list can be proven on its own
    terms, independent of whether that bug is ever fixed."""
    return _StarletteResponse(status_code=200)


@pytest.mark.parametrize("path,field,token", [
    pytest.param("/api/bank-sync/connect", "setup_token",
                 "simplefin-setup-token-should-never-be-logged-a1b2c3", id="simplefin_connect"),
    pytest.param("/api/bank-sync/plaid/exchange", "public_token",
                 "plaid-public-token-should-never-be-logged-d4e5f6", id="plaid_exchange"),
])
def test_audit_middleware__bank_sync_credential_body__never_captured(db_session, path, field, token):
    """Even when body capture works (the stub call_next above leaves the
    body unread, unlike the real app), /bank-sync/connect and
    /bank-sync/plaid/exchange are in _SKIP_BODY_PATHS so their credential
    body never reaches audit_logs.body_summary. A non-skipped control path
    exercised in the same setup DOES get a body_summary, proving capture
    works in this harness -- so the None asserted below is the skip list at
    work, not a harness artifact that would pass regardless."""
    middleware = AuditMiddleware(app=None)

    with patch("backend.middleware.SessionLocal", return_value=db_session):
        asyncio.run(middleware.dispatch(
            _unread_body_request(path, json.dumps({field: token}).encode()),
            _call_next_leaves_body_unread,
        ))

        control_path = "/some/other/mutating-endpoint"
        asyncio.run(middleware.dispatch(
            _unread_body_request(control_path, b'{"note": "ordinary body"}'),
            _call_next_leaves_body_unread,
        ))

    skipped_row = db_session.query(models.AuditLog).filter_by(path=path).one()
    assert skipped_row.body_summary is None

    control_row = db_session.query(models.AuditLog).filter_by(path=control_path).one()
    assert control_row.body_summary == '{"note": "ordinary body"}'

    for row in db_session.query(models.AuditLog).all():
        assert token not in (row.body_summary or "")
        assert token not in (row.username or "")


# ── Change history: per-user scoping ─────────────────────────────────────────

def _history_user(db, name):
    user = models.User(username=name, hashed_password="x", display_name=name)
    db.add(user)
    db.commit()
    return user


def _history_snapshot(db, user, key, value, sources, hour):
    import json as _json
    from datetime import datetime
    from backend import schemas
    row = schemas.ExplainRow(op="start", label="Base", amount=Decimal(value), children=[], informational_children=[])
    explain = schemas.Explanation(title="T", result=Decimal(value), rows=[row]).model_dump_json()
    snap = models.MetricSnapshot(
        user_id=user.id, taken_at=datetime(2026, 11, 2, hour, 0), trigger="sync", calc_version=12,
        as_of=date(2026, 11, 2), sources_json=_json.dumps(sources, sort_keys=True),
    )
    snap.readings = [models.MetricReading(metric_key=key, label=key, value=Decimal(value), explain_json=explain)]
    db.add(snap)
    db.commit()
    return snap


def test_history_is_scoped_to_the_caller(db_session):
    """Another user's card key is 404 (never revealing it exists), and their
    DELETE /history removes only their own snapshots."""
    from backend.dependencies import get_current_user, get_db
    from backend.routers import history as history_router

    def client(user):
        app = FastAPI()
        app.include_router(history_router.router)
        app.dependency_overrides[get_db] = lambda: db_session
        app.dependency_overrides[get_current_user] = lambda: user
        return TestClient(app)

    owner, other = _history_user(db_session, "hist-owner"), _history_user(db_session, "hist-other")
    card = models.CreditCard(user_id=owner.id, name="Visa", credit_limit=Decimal("5000"), statement_day=20,
                             due_day=10, is_active=True, current_balance=Decimal("0"), balance_due=Decimal("0"))
    db_session.add(card)
    db_session.commit()
    key = f"card_payment:{card.id}"
    src = {"card_pending": [], "checking_pending": [], "max_txn_id": 0, "max_card_txn_id": 0}
    _history_snapshot(db_session, owner, key, "100.00", src, 12)
    _history_snapshot(db_session, owner, key, "130.00", src, 18)
    assert client(owner).get(f"/history/{key}").status_code == 200
    assert client(other).get(f"/history/{key}").status_code == 404
    assert client(other).delete("/history").json() == {"deleted": 0}
    assert db_session.query(models.MetricSnapshot).filter_by(user_id=owner.id).count() == 2
    assert client(owner).get(f"/history/{key}").status_code == 200


def test_history_causes_never_name_another_users_rows(db_session):
    """A second user's card transactions, checking transactions and pending rows
    (created between the first user's two snapshots) never appear in the first
    user's causes."""
    from datetime import datetime
    from backend.services.metric_diff import changes_for

    owner, other = _history_user(db_session, "cause-owner"), _history_user(db_session, "cause-other")
    owner_checking = models.Account(user_id=owner.id, name="Owner Checking", type=models.AccountType.checking,
                                    current_balance=Decimal("1000"))
    other_checking = models.Account(user_id=other.id, name="Other Checking", type=models.AccountType.checking,
                                    current_balance=Decimal("1000"))
    db_session.add_all([owner_checking, other_checking])
    other_card = models.CreditCard(user_id=other.id, name="Other Card", credit_limit=Decimal("5000"),
                                   statement_day=20, due_day=10, is_active=True,
                                   current_balance=Decimal("0"), balance_due=Decimal("0"))
    db_session.add(other_card)
    db_session.commit()
    secret = "OtherUserSecretMerchant"
    db_session.add_all([
        models.CreditCardTransaction(card_id=other_card.id, user_id=other.id, date=date(2026, 11, 2),
                                     amount=Decimal("77.00"), merchant=secret, created_at=datetime(2026, 11, 2, 15, 0)),
        models.Transaction(user_id=other.id, account_id=other_checking.id, date=date(2026, 11, 2),
                           amount=Decimal("-88.00"), description=secret, is_actual=True,
                           created_at=datetime(2026, 11, 2, 15, 0)),
        # Even a row of theirs pointing at the owner's account must stay out.
        models.Transaction(user_id=other.id, account_id=owner_checking.id, date=date(2026, 11, 2),
                           amount=Decimal("-99.00"), description=secret, is_actual=True,
                           created_at=datetime(2026, 11, 2, 15, 0)),
        models.CardPendingTransaction(user_id=other.id, card_id=other_card.id, external_id="x1", date=date(2026, 11, 2),
                                      synced_at=datetime(2026, 11, 2, 12, 0),
                                      merchant=secret, amount=Decimal("55.00")),
    ])
    db_session.commit()
    base = {"card_pending": [], "checking_pending": [], "max_txn_id": 0, "max_card_txn_id": 0}
    later = {
        "card_pending": [], "checking_pending": [],
        "max_txn_id": db_session.query(models.Transaction).count() + 100,
        "max_card_txn_id": db_session.query(models.CreditCardTransaction).count() + 100,
    }
    _history_snapshot(db_session, owner, "available_to_spend", "1000.00", base, 12)
    _history_snapshot(db_session, owner, "available_to_spend", "900.00", later, 18)
    changes = changes_for(db_session, owner.id, "available_to_spend", 30)
    assert len(changes) == 1
    assert secret not in changes[0].summary
    assert all(secret not in c.text for c in changes[0].causes)
    assert [c.text for c in changes[0].causes] == ["Base −$100.00"]  # the receipt line only


def test_since_line_carries_no_merchant_name(db_session, monkeypatch):
    """A bank-supplied merchant name must not reach the email through the
    since line: it is the signed amount only, so markup in a name cannot land."""
    from datetime import datetime
    from backend import models
    from backend.services.metric_diff import since_last_email
    from backend.services.metric_history import collect_headline_metrics
    from backend.services.summary_generator import generate_daily_summary
    from backend.tests.test_email_since_lines import _set_previous, _world, TODAY

    user, _ = _world(db_session, monkeypatch)
    visa = db_session.query(models.CreditCard).filter_by(name="Test Visa").one()
    db_session.add(models.CardPendingTransaction(
        user_id=user.id, card_id=visa.id, external_id="x-1", date=TODAY, amount=Decimal("10.00"),
        merchant="<b>&Co", synced_at=datetime(2026, 11, 2, 8, 0),
    ))
    db_session.commit()
    _set_previous(db_session, user, "safety_margin", Decimal("-400.00"))
    since = since_last_email(db_session, user, collect_headline_metrics(db_session, user, TODAY))
    assert since["safety_margin"] == "−$400.00 since last email"
    html, text = generate_daily_summary(db_session, user, since_lines=since)
    assert "<b>&Co" not in html and "&Co" not in html and "&Co" not in text


def test_delete_account_removes_the_users_change_history(db_session):
    """DELETE /auth/me must not trip the metric_snapshots foreign key: the
    user's snapshots and readings go with the account."""
    from backend.auth import hash_password
    from backend.dependencies import get_db, get_requester
    from backend.routers import auth as auth_router

    user = _history_user(db_session, "doomed")
    user.hashed_password = hash_password("correct-password")
    db_session.commit()
    src = {"card_pending": [], "checking_pending": [], "max_txn_id": 0, "max_card_txn_id": 0}
    _history_snapshot(db_session, user, "leftover", "100.00", src, 12)
    _history_snapshot(db_session, user, "leftover", "130.00", src, 18)
    keeper = _history_user(db_session, "keeper")
    _history_snapshot(db_session, keeper, "leftover", "5.00", src, 12)
    assert db_session.query(models.MetricReading).count() == 3

    app = FastAPI()
    app.include_router(auth_router.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_requester] = lambda: user
    resp = TestClient(app).request("DELETE", "/auth/me", json={"password": "correct-password"})

    assert 200 <= resp.status_code < 300
    assert db_session.query(models.MetricSnapshot).filter_by(user_id=user.id).count() == 0
    assert db_session.query(models.MetricSnapshot).count() == 1  # the other user's is untouched
    assert db_session.query(models.MetricReading).count() == 1


def _populate_owned_rows(db, user):
    """One row (or chain) in each of the awkward uncascaded tables."""
    from datetime import datetime
    acct = models.Account(user_id=user.id, name="Checking", type="checking")
    card = models.CreditCard(user_id=user.id, name="Card", credit_limit=Decimal("1000"), statement_day=1, due_day=20)
    db.add_all([acct, card])
    db.commit()
    conn = models.BankConnection(user_id=user.id, access_url_encrypted="x")
    db.add(conn)
    db.commit()
    item = models.RecurringItem(
        user_id=user.id, account_id=acct.id, name="Rent", amount=Decimal("10"), type="expense",
        day_of_month=1, start_date=date(2026, 1, 1),
    )
    scen = models.ForecastScenario(user_id=user.id, name="What if")
    trip = models.Trip(user_id=user.id, name="Trip", start_date=date(2026, 6, 1), end_date=date(2026, 6, 5))
    db.add_all([item, scen, trip])
    db.commit()
    db.add_all([
        models.BankConnectionAccountLink(
            connection_id=conn.id, simplefin_account_id="s1", simplefin_account_name="n", local_account_id=acct.id,
        ),
        models.CardPendingTransaction(
            user_id=user.id, card_id=card.id, external_id="p1", date=date(2026, 1, 2),
            amount=Decimal("5"), merchant="Shop", synced_at=datetime(2026, 1, 2),
        ),
        models.CreditCardImport(card_id=card.id, filename="f.csv"),
        models.TransactionRule(
            user_id=user.id, name="r", field="merchant", pattern_type="contains", pattern="x", action="skip",
        ),
        models.ScenarioOverride(scenario_id=scen.id, recurring_item_id=item.id, amount_delta=Decimal("1")),
        models.ScenarioProposedItem(
            scenario_id=scen.id, name="p", amount=Decimal("2"), type="expense",
            start_date=date(2026, 2, 1), account_id=acct.id,
        ),
        models.TripItem(trip_id=trip.id, user_id=user.id, category="food", name="Meals"),
        models.PlannedTransfer(
            user_id=user.id, to_account_id=acct.id, amount=Decimal("3"), target_date=date(2026, 3, 1),
        ),
    ])
    wish = models.WishItem(user_id=user.id, scenario_id=scen.id)
    db.add(wish)
    db.commit()
    opt = models.WishOption(user_id=user.id, wish_item_id=wish.id, label="Pay in full", method=models.WishMethod.full_checking)
    db.add(opt)
    db.commit()
    wish.plan_option_id = opt.id
    db.commit()
    _history_snapshot(db, user, "leftover", "1.00", {"card_pending": [], "checking_pending": [], "max_txn_id": 0, "max_card_txn_id": 0}, 12)


def _row_counts(db):
    from backend.database import Base
    from sqlalchemy import func, select
    return {t.name: db.execute(select(func.count()).select_from(t)).scalar() for t in Base.metadata.sorted_tables}


def _delete_me(db, user, password="correct-password"):
    from backend.dependencies import get_db, get_requester
    from backend.routers import auth as auth_router
    app = FastAPI()
    app.include_router(auth_router.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_requester] = lambda: user
    return TestClient(app).request("DELETE", "/auth/me", json={"password": password})


def test_delete_account_removes_rows_in_every_owned_table(db_session):
    from backend.auth import hash_password
    from backend.database import Base
    from backend.services.account_deletion import is_owned_table

    doomed = _history_user(db_session, "doomed")
    doomed.hashed_password = hash_password("correct-password")
    db_session.commit()
    keeper = _history_user(db_session, "keeper")
    _populate_owned_rows(db_session, doomed)
    after_doomed_only = _row_counts(db_session)
    _populate_owned_rows(db_session, keeper)
    both = _row_counts(db_session)

    resp = _delete_me(db_session, doomed)

    assert 200 <= resp.status_code < 300
    remaining = _row_counts(db_session)
    for t in Base.metadata.sorted_tables:
        if is_owned_table(t):
            # exactly the keeper's share is left
            assert remaining[t.name] == both[t.name] - after_doomed_only[t.name], t.name
    assert db_session.query(models.User).filter_by(username="doomed").count() == 0
    assert db_session.query(models.User).filter_by(username="keeper").count() == 1
    assert remaining["wish_items"] == 1 and remaining["bank_connection_account_links"] == 1


def test_delete_account_unlinks_other_logins(db_session):
    from backend.auth import hash_password
    owner = _history_user(db_session, "owner")
    owner.hashed_password = hash_password("correct-password")
    member = _history_user(db_session, "member")
    member.linked_to_user_id = owner.id
    db_session.commit()
    member_id = member.id

    resp = _delete_me(db_session, owner)

    assert 200 <= resp.status_code < 300
    survivor = db_session.get(models.User, member_id)
    assert survivor is not None and survivor.linked_to_user_id is None


def test_every_table_is_owned_or_explicitly_global():
    """A new table with no user_id and no FK path to one fails here, before it
    can make account deletion leave rows behind."""
    from backend.database import Base
    from backend.services.account_deletion import is_owned_table
    allowed = {"app_settings", "scheduler_runs", "users"}
    unowned = [t.name for t in Base.metadata.sorted_tables if not is_owned_table(t) and t.name not in allowed]
    assert unowned == []


def test_scheduler__default_settings__does_not_start(monkeypatch):
    import backend.main as main

    assert Settings(_env_file=None).SCHEDULER_ENABLED is False
    monkeypatch.setattr(main.settings, "SCHEDULER_ENABLED", False)
    # The lifespan must not touch the real database file; only the scheduler gate is under test.
    monkeypatch.setattr(main, "create_tables", lambda: None)
    monkeypatch.setattr(main, "upgrade_schema", lambda: None)
    monkeypatch.setattr(main, "upgrade_categories", lambda: None)
    monkeypatch.setattr(main.os, "makedirs", lambda *a, **k: None)
    with TestClient(main.app):
        assert main._scheduler.running is False
    assert main._scheduler.running is False


def test_scheduler__enabled__starts_and_stops_with_the_app(monkeypatch):
    import backend.main as main

    started, stopped = [], []
    monkeypatch.setattr(main.settings, "SCHEDULER_ENABLED", True)
    monkeypatch.setattr(main, "create_tables", lambda: None)
    monkeypatch.setattr(main, "upgrade_schema", lambda: None)
    monkeypatch.setattr(main, "upgrade_categories", lambda: None)
    monkeypatch.setattr(main.os, "makedirs", lambda *a, **k: None)
    # Stub the scheduler so no real job can ever fire.
    fake = type("FakeScheduler", (), {
        "start": lambda self: started.append(1),
        "shutdown": lambda self, wait=True: stopped.append(1),
    })()
    monkeypatch.setattr(main, "_scheduler", fake)
    with TestClient(main.app):
        assert started == [1]
    assert stopped == [1]


def test_api_docs__default__not_served():
    import backend.main as main

    assert Settings(_env_file=None).API_DOCS_ENABLED is False
    client = TestClient(main.app)
    for path in ("/api/docs", "/api/redoc", "/docs", "/redoc", "/openapi.json", "/api/openapi.json"):
        assert client.get(path).status_code == 404, path


def _traversal_site(tmp_path):
    """dist/ with real secrets planted where the traversal paths below would reach."""
    from backend.web import mount_frontend
    site = tmp_path / "site"
    dist = site / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("SPA")
    (site / ".env").write_text("JWT_SECRET=hunter2")
    (site / "pyproject.toml").write_text("[project]\nname = 'x'")
    (site / "backend").mkdir()
    (site / "backend" / "config.py").write_text("class Settings: pass")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "budget.db").write_bytes(b"SQLite format 3\x00secret rows")
    (site / "outside.txt").write_text("JWT_SECRET=via-symlink")
    (dist / "link.txt").symlink_to("../outside.txt")
    app = FastAPI()
    mount_frontend(app, str(dist))
    return TestClient(app)


@pytest.mark.parametrize("path", [
    "/%2e%2e/.env",
    "/..%2f.env",
    "/assets/..%2f..%2f.env",
    "/%2e%2e/%2e%2e/data/budget.db",
    "/..%2fpyproject.toml",
    "/%2e%2e/backend/config.py",
    "/link.txt",
])
def test_spa_static__path_traversal__is_404(tmp_path, path):
    resp = _traversal_site(tmp_path).get(path)
    assert resp.status_code == 404 or resp.text == "SPA"
    for leaked in ("JWT_SECRET", "SQLite format", "class Settings", "[project]"):
        assert leaked not in resp.text


def test_cors__foreign_origin__gets_no_allow_origin():
    import backend.main as main
    resp = TestClient(main.app).options("/api/health", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in resp.headers


def _planned_expense_fixture(db_session):
    from datetime import date, timedelta
    from decimal import Decimal
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend import models
    from backend.dependencies import get_current_user, get_db
    from backend.routers import planned_expenses as pe_router

    owner = models.User(username="pe-owner", hashed_password="x", display_name="O")
    other = models.User(username="pe-other", hashed_password="x", display_name="X")
    db_session.add_all([owner, other])
    db_session.flush()
    mine = models.Account(user_id=owner.id, name="Mine", type=models.AccountType.checking,
                          current_balance=Decimal("100"))
    theirs = models.Account(user_id=other.id, name="Theirs", type=models.AccountType.savings,
                            current_balance=Decimal("100"))
    their_category = models.Category(user_id=other.id, name="Theirs", type=models.CategoryType.expense)
    their_card = models.CreditCard(user_id=other.id, name="Theirs", credit_limit=Decimal("1000"),
                                   statement_day=28, due_day=25)
    db_session.add_all([mine, theirs, their_card, their_category])
    db_session.flush()
    own_expense = models.PlannedExpense(user_id=owner.id, name="Own", amount=Decimal("5"),
                                        expected_date=date.today() + timedelta(days=5))
    db_session.add(own_expense)
    db_session.commit()

    app = FastAPI()
    app.include_router(pe_router.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: owner
    body = {"name": "Trip", "amount": "10.00",
            "expected_date": (date.today() + timedelta(days=9)).isoformat()}
    return TestClient(app), mine, theirs, their_card, own_expense, body, models, their_category


def _assert_planned_expense_404(db_session, client, mine, own_expense, body, models, field, value):
    rows = db_session.query(models.PlannedExpense).count()
    bad = {**body, field: value}
    if field != "account_id":
        bad["account_id"] = mine.id
    assert client.post(f"/planned-expenses/preview?account_id={mine.id}", json=bad).status_code == 404
    assert client.post("/planned-expenses", json=bad).status_code == 404
    assert client.patch(f"/planned-expenses/{own_expense.id}", json={field: value}).status_code == 404
    assert db_session.query(models.PlannedExpense).count() == rows
    db_session.refresh(own_expense)
    assert getattr(own_expense, field) is None


def test_planned_expense__other_users_card__is_404(db_session):
    """Preview, create and patch with another user's card_id are 404 and write nothing."""
    client, mine, _theirs, their_card, own, body, models, _cat = _planned_expense_fixture(db_session)
    _assert_planned_expense_404(db_session, client, mine, own, body, models, "card_id", their_card.id)


def test_planned_expense__other_users_account__is_404(db_session):
    """Preview, create and patch with another user's account_id or funding_account_id
    are 404 and write nothing; the preview's own account_id query param too."""
    client, mine, theirs, _card, own, body, models, _cat = _planned_expense_fixture(db_session)
    _assert_planned_expense_404(db_session, client, mine, own, body, models, "account_id", theirs.id)
    _assert_planned_expense_404(db_session, client, mine, own, body, models, "funding_account_id", theirs.id)
    assert client.post(f"/planned-expenses/preview?account_id={theirs.id}",
                       json={**body, "account_id": mine.id}).status_code == 404


def test_planned_expense__other_users_category__is_404(db_session):
    """Preview, create and patch with another user's category_id are 404 and write nothing."""
    client, mine, _theirs, _card, own, body, models, their_category = _planned_expense_fixture(db_session)
    _assert_planned_expense_404(db_session, client, mine, own, body, models, "category_id", their_category.id)


def _spa_and_api_app(tmp_path):
    """The real API router mounted last-before-SPA exactly as backend.main does."""
    import backend.main as main
    from backend.web import mount_frontend
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("SPA")
    app = FastAPI()
    app.include_router(main.api_router)
    mount_frontend(app, str(dist))
    return app


def test_api_routes__no_trailing_slash_paths():
    """A route registered as "/" under a prefix is /api/x/, reachable without the slash
    only via a 307 redirect, which the SPA catch-all (mounted last) turns into 404/405."""
    import backend.main as main
    paths = [p for p in main.app.openapi()["paths"] if p.startswith("/api")]
    assert len(paths) > 100
    assert [p for p in paths if p.endswith("/")] == []


def test_goals__with_spa_mounted__get_is_json_not_the_spa(db_session, tmp_path):
    from backend import models
    from backend.dependencies import get_current_user, get_db
    user = models.User(username="goal-owner", hashed_password="x", display_name="G")
    db_session.add(user)
    db_session.commit()
    app = _spa_and_api_app(tmp_path)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: user
    resp = TestClient(app).get("/api/goals")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == []


def _real_app_client(db_session, user):
    import backend.main as main
    from backend.dependencies import get_current_user, get_db
    main.app.dependency_overrides[get_db] = lambda: db_session
    main.app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(main.app), main.app


def test_preview__writes_no_audit_row_but_create_still_does(db_session):
    from sqlalchemy.orm import sessionmaker
    from datetime import date, timedelta
    from backend import models
    user = models.User(username="prev-owner", hashed_password="x", display_name="P")
    db_session.add(user)
    db_session.flush()
    acct = models.Account(user_id=user.id, name="Chk", type=models.AccountType.checking,
                          current_balance=Decimal("100"))
    db_session.add(acct)
    db_session.commit()
    client, app = _real_app_client(db_session, user)
    body = {"name": "Secret draft name", "amount": "12.00",
            "expected_date": (date.today() + timedelta(days=9)).isoformat()}
    try:
        with patch("backend.middleware.SessionLocal", sessionmaker(bind=db_session.get_bind())):
            for _ in range(2):
                r = client.post(f"/api/planned-expenses/preview?account_id={acct.id}", json=body)
                assert r.status_code == 200, r.text
            assert db_session.query(models.AuditLog).count() == 0
            assert client.post("/api/planned-expenses", json=body).status_code == 201
            assert db_session.query(models.AuditLog).filter_by(path="/api/planned-expenses").count() == 1
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("amount", ["0", "0.00", "-5.00"])
def test_planned_expense__outflow_amount_not_positive__is_422(db_session, amount, monkeypatch):
    from datetime import date, timedelta
    from backend import models
    user = models.User(username="amt-owner", hashed_password="x", display_name="A")
    db_session.add(user)
    db_session.flush()
    acct = models.Account(user_id=user.id, name="Chk", type=models.AccountType.checking,
                          current_balance=Decimal("100"))
    db_session.add(acct)
    db_session.commit()
    # The audit middleware opens its own session; keep it off the real database file.
    from sqlalchemy.orm import sessionmaker
    monkeypatch.setattr("backend.middleware.SessionLocal", sessionmaker(bind=db_session.get_bind()))
    client, app = _real_app_client(db_session, user)
    body = {"name": "Bad", "amount": amount,
            "expected_date": (date.today() + timedelta(days=9)).isoformat()}
    try:
        assert client.post(f"/api/planned-expenses/preview?account_id={acct.id}", json=body).status_code == 422
        assert client.post("/api/planned-expenses", json=body).status_code == 422
        assert db_session.query(models.PlannedExpense).count() == 0
        # An inflow is not an outflow: a negative amount there is left to the existing rules.
        ok = client.post("/api/planned-expenses", json={**body, "amount": "5.00"})
        assert ok.status_code == 201
    finally:
        app.dependency_overrides.clear()


def _recurring_owner_fixture(db_session):
    from datetime import date
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend import models
    from backend.dependencies import get_current_user, get_db
    from backend.routers import recurring as recurring_router

    owner = models.User(username="ro-owner", hashed_password="x", display_name="O")
    other = models.User(username="ro-other", hashed_password="x", display_name="X")
    db_session.add_all([owner, other])
    db_session.flush()
    mine = models.Account(user_id=owner.id, name="Mine", type=models.AccountType.checking,
                          current_balance=Decimal("100"))
    their_member = models.HouseholdMember(user_id=other.id, name="Their Kid")
    db_session.add_all([mine, their_member])
    db_session.flush()
    own_item = models.RecurringItem(
        user_id=owner.id, account_id=mine.id, name="Own Item", amount=Decimal("10.00"),
        type=models.RecurringType.expense, day_of_month=1, start_date=date(2026, 1, 1),
    )
    db_session.add(own_item)
    db_session.commit()

    app = FastAPI()
    app.include_router(recurring_router.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: owner
    body = {"name": "Tagged", "amount": "10.00", "type": "expense",
            "account_id": mine.id, "day_of_month": 1, "start_date": "2026-01-01"}
    return TestClient(app), own_item, their_member, body, models


def test_recurring_owner_id__other_users_household_member__is_404(db_session):
    """Create and patch with another user's household member as owner_id are
    404, not 201/200 -- owner_id must resolve to a HouseholdMember belonging
    to the caller, mirroring the category_id/account_id ownership checks on
    planned expenses above, applied to the owner-tag feature's own FK."""
    client, own_item, their_member, body, models = _recurring_owner_fixture(db_session)

    rows = db_session.query(models.RecurringItem).count()
    bad = {**body, "owner_id": their_member.id}
    assert client.post("/recurring", json=bad).status_code == 404
    assert client.patch(f"/recurring/{own_item.id}", json={"owner_id": their_member.id}).status_code == 404
    assert db_session.query(models.RecurringItem).count() == rows
    db_session.refresh(own_item)
    assert own_item.owner_id is None


# ── SimpleFIN credentials never leave in error text ──────────────────────────
# The access URL's userinfo IS the bank-data credential, and httpx puts the full
# request URL in its exception text. Invented credentials/hosts only.

import httpx

from backend.services.redact import redact_secrets

_FAKE_ACCESS_URL = "https://fakeuser:fakepass123@beta-bridge.simplefin.org/simplefin"
_FAKE_SECRETS = ("fakeuser", "fakepass123", "@")


def _assert_no_secret(text):
    for secret in _FAKE_SECRETS:
        assert secret not in text, f"{secret!r} leaked in {text!r}"


def _status_transport(code):
    return httpx.MockTransport(lambda request: httpx.Response(code, request=request))


def _fetch_with_transport(handler):
    real_get = httpx.get

    def fake_get(url, **kwargs):
        with httpx.Client(transport=handler) as client:
            return client.get(url, **kwargs)
    return patch("backend.services.simplefin_client.httpx.get", side_effect=fake_get), real_get


@pytest.mark.parametrize("code", [500, 503, 403, 404])
def test_simplefin_fetch__http_error__message_has_no_credentials(code):
    patcher, _ = _fetch_with_transport(_status_transport(code))
    with patcher, pytest.raises(SimpleFinError) as err:
        simplefin_client.fetch_accounts(_FAKE_ACCESS_URL)
    _assert_no_secret(str(err.value))
    assert f"HTTP {code}" in str(err.value)


def test_simplefin_fetch__connect_error__message_has_no_credentials():
    def boom(request):
        raise httpx.ConnectError(f"cannot connect to {request.url}", request=request)
    patcher, _ = _fetch_with_transport(httpx.MockTransport(boom))
    with patcher, pytest.raises(SimpleFinError) as err:
        simplefin_client.fetch_accounts(_FAKE_ACCESS_URL)
    _assert_no_secret(str(err.value))
    assert "ConnectError" in str(err.value)


@pytest.mark.parametrize("code", [500, 403])
def test_simplefin_claim__http_error__message_has_no_credentials(code):
    import base64
    claim = "https://fakeuser:fakepass123@beta-bridge.simplefin.org/simplefin/claim/FAKECLAIM"
    token = base64.b64encode(claim.encode()).decode()

    def fake_post(url, **kwargs):
        with httpx.Client(transport=_status_transport(code)) as client:
            return client.post(url, **kwargs)
    with patch("backend.services.simplefin_client.httpx.post", side_effect=fake_post), \
         pytest.raises(SimpleFinError) as err:
        claim_setup_token(token)
    _assert_no_secret(str(err.value))
    assert "FAKECLAIM" not in str(err.value)


def test_simplefin_claim__connect_error__message_has_no_credentials():
    import base64
    claim = "https://fakeuser:fakepass123@beta-bridge.simplefin.org/simplefin/claim/FAKECLAIM"
    token = base64.b64encode(claim.encode()).decode()
    exc = httpx.ConnectTimeout(f"timed out talking to {claim}")
    with patch("backend.services.simplefin_client.httpx.post", side_effect=exc), \
         pytest.raises(SimpleFinError) as err:
        claim_setup_token(token)
    _assert_no_secret(str(err.value))
    assert "ConnectTimeout" in str(err.value)


def _simplefin_error_connection(db, last_error=None):
    user = models.User(username="redactuser", hashed_password="x", display_name="the user")
    db.add(user)
    db.flush()
    account = models.Account(user_id=user.id, name="Checking", type=models.AccountType.checking,
                             current_balance=Decimal("100.00"))
    db.add(account)
    db.flush()
    connection = models.BankConnection(user_id=user.id, access_url_encrypted="ciphertext")
    db.add(connection)
    db.flush()
    db.add(models.BankConnectionAccountLink(
        connection_id=connection.id, simplefin_account_id="acc-1",
        simplefin_account_name="Checking", local_account_id=account.id,
    ))
    if last_error is not None:
        connection.last_error = last_error
        connection.status = models.BankConnectionStatus.error
    db.commit()
    return user, connection


def test_sync_connection__error_text_with_credentialed_url__is_not_stored_or_logged(db_session, caplog):
    from backend.services.bank_sync_service import sync_connection
    _, connection = _simplefin_error_connection(db_session)
    leaky = RuntimeError(f"Server error '500' for url '{_FAKE_ACCESS_URL}/accounts?account=x'")
    with caplog.at_level(logging.DEBUG), \
         patch("backend.services.bank_sync_service.decrypt", return_value=_FAKE_ACCESS_URL), \
         patch("backend.services.bank_sync_service.fetch_transactions", side_effect=leaky):
        sync_connection(db_session, connection)
    db_session.refresh(connection)
    assert connection.status == models.BankConnectionStatus.error
    assert connection.last_error
    _assert_no_secret(connection.last_error)
    _assert_no_secret(caplog.text)


def test_sync_connection__decrypt_failure_with_credentialed_url__is_not_stored(db_session, caplog):
    from backend.services.bank_sync_service import sync_connection
    _, connection = _simplefin_error_connection(db_session)
    with caplog.at_level(logging.DEBUG), \
         patch("backend.services.bank_sync_service.decrypt", side_effect=ValueError(f"bad {_FAKE_ACCESS_URL}")):
        sync_connection(db_session, connection)
    db_session.refresh(connection)
    _assert_no_secret(connection.last_error)
    _assert_no_secret(caplog.text)


def test_summary__legacy_last_error_with_credentialed_url__is_redacted(db_session):
    """A credential stored in last_error before the fix is never emailed again."""
    from backend.services.summary_generator import generate_daily_summary
    user, connection = _simplefin_error_connection(
        db_session, last_error=f"SimpleFIN request failed: Server error '500' for url '{_FAKE_ACCESS_URL}/accounts'",
    )
    html_body, text_body = generate_daily_summary(db_session, user)
    assert "failing:" in html_body + text_body
    for body in (html_body, text_body):  # the HTML has CSS @media, so check the credential itself
        assert "fakeuser" not in body and "fakepass123" not in body and "simplefin.org" not in body


def test_connections_api__legacy_last_error_with_credentialed_url__is_redacted(db_session):
    from backend import schemas
    _, connection = _simplefin_error_connection(
        db_session, last_error=f"failed for url '{_FAKE_ACCESS_URL}/accounts'",
    )
    out = schemas.BankConnectionStatusOut.model_validate(connection)
    _assert_no_secret(out.model_dump_json())


def test_scheduler_failure_record__credentialed_url__is_redacted(db_session):
    from backend.services import scheduler_state
    scheduler_state.record_failure(db_session, "bank_sync", f"1: failed for url '{_FAKE_ACCESS_URL}'")
    run = db_session.query(models.SchedulerRun).filter_by(job_name="bank_sync").one()
    _assert_no_secret(run.last_error)


@pytest.mark.parametrize("text, forbidden", [
    (f"Server error for url '{_FAKE_ACCESS_URL}/accounts'", ["fakeuser", "fakepass123", "@"]),
    ("connect to https://u:p@example.test/x failed", ["u:p", "@"]),
    ("see https://bridge.simplefin.org/simplefin/claim/abc", ["simplefin.org"]),
    ("dangling https://onlyuser@ here", ["onlyuser"]),
    ("token " + "a1b2c3d4" * 6 + " leaked", ["a1b2c3d4a1b2"]),
    ("key " + "A" * 20 + "-" + "b" * 20 + "_" + "9" * 5, ["AAAAAAAAAAAAAAAAAAAA"]),
])
def test_redact_secrets__strips_credentials(text, forbidden):
    out = redact_secrets(text)
    for bad in forbidden:
        assert bad not in out


def test_redact_secrets__keeps_ordinary_text():
    msg = "SimpleFIN server error, will retry next sync (HTTP 500)"
    assert redact_secrets(msg) == msg
    assert redact_secrets("see https://example.test/docs") == "see https://example.test/docs"
    assert redact_secrets("") == ""


def _fetch_through_mock_transport():
    """Run fetch_accounts with a credentialed URL through a recording MockTransport.
    Returns the requests the transport received."""
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"accounts": []})

    def routed_get(url, **kwargs):
        kwargs.pop("timeout", None)
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            return c.get(url, **kwargs)

    with patch.object(simplefin_client.httpx, "get", routed_get):
        simplefin_client.fetch_accounts(_FAKE_ACCESS_URL)
    return seen


def test_simplefin_fetch__credential_goes_in_auth_header_not_url_or_logs(caplog):
    import base64
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING
    with caplog.at_level(logging.DEBUG):
        seen = _fetch_through_mock_transport()
    assert len(seen) == 1
    request = seen[0]
    assert request.url.userinfo == b""
    assert request.url.host == "beta-bridge.simplefin.org"
    assert request.headers["authorization"] == "Basic " + base64.b64encode(b"fakeuser:fakepass123").decode()
    assert "fakepass123" not in caplog.text


def test_simplefin_fetch__httpx_info_logging_never_sees_the_credential(caplog):
    """Even with httpx's own logger forced to INFO, the URL it logs has no userinfo."""
    httpx_logger = logging.getLogger("httpx")
    old = httpx_logger.level
    httpx_logger.setLevel(logging.INFO)
    try:
        with caplog.at_level(logging.DEBUG):
            _fetch_through_mock_transport()
    finally:
        httpx_logger.setLevel(old)
    assert "HTTP Request" in caplog.text  # the line is logged, so the check below means something
    assert "fakepass123" not in caplog.text and "fakeuser" not in caplog.text


def test_redact_secrets__megabyte_of_letters__is_fast():
    import time
    start = time.perf_counter()
    out = redact_secrets("a" * 1_000_000)
    assert time.perf_counter() - start < 1.0
    assert len(out) <= 4100


def test_plaid_sweep_warning__legacy_last_error_is_redacted(db_session, caplog):
    from backend import main as main_module
    _, connection = _simplefin_error_connection(
        db_session, last_error=f"failed for url '{_FAKE_ACCESS_URL}/accounts'",
    )
    connection.provider = "plaid"
    db_session.commit()
    with caplog.at_level(logging.DEBUG), patch("backend.database.SessionLocal", lambda: db_session), \
         patch.object(db_session, "close"), \
         patch("backend.services.bank_sync_service.sync_all"), \
         patch("backend.services.transfer_verification.verify_scheduled_transfers"):
        main_module._run_bank_sync_locked()
    assert "Plaid connections in error" in caplog.text
    _assert_no_secret(caplog.text)


def test_sync_now__legacy_last_error_is_redacted_in_errors(db_session):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    user, connection = _simplefin_error_connection(
        db_session, last_error=f"failed for url '{_FAKE_ACCESS_URL}/accounts'",
    )
    app = FastAPI()
    app.include_router(bank_sync_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: user
    with patch("backend.routers.bank_sync.sync_connection", return_value=(0, 0)):
        resp = TestClient(app).post("/bank-sync/sync-now")
    assert resp.status_code == 200
    assert resp.json()["errors"]
    _assert_no_secret(resp.text)


def test_summary__last_error_markup__is_html_escaped(db_session):
    from backend.services.summary_generator import generate_daily_summary
    user, _ = _simplefin_error_connection(
        db_session, last_error="boom <script>alert(1)</script> & more",
    )
    html_body, _text = generate_daily_summary(db_session, user)
    assert "<script>alert(1)</script>" not in html_body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_body
    assert "&amp;amp;" not in html_body  # not double-escaped


def test_category_breakdown__foreign_or_unknown_category_ids__are_refused(db_session):
    """category_ids drill-down must not reveal another user's merchants: one
    foreign (or nonexistent) id among the list is a 404 for the whole call."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.routers import budget as budget_router_module

    mine = models.User(username="mine", hashed_password="x", display_name="Mine")
    theirs = models.User(username="theirs", hashed_password="x", display_name="Theirs")
    db_session.add_all([mine, theirs])
    db_session.flush()
    my_cat = models.Category(user_id=mine.id, name="Mine", type=models.CategoryType.expense,
                             color="#111111", sort_order=0)
    their_cat = models.Category(user_id=theirs.id, name="Theirs", type=models.CategoryType.expense,
                                color="#222222", sort_order=0)
    db_session.add_all([my_cat, their_cat])
    db_session.commit()

    app = FastAPI()
    app.include_router(budget_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: mine
    client = TestClient(app)
    base = {"year": 2026, "month": 8}
    for ids in ([their_cat.id], [my_cat.id, their_cat.id], [my_cat.id, 999999]):
        resp = client.get("/budget/category-breakdown", params={**base, "category_ids": ids})
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Category not found"


def test_category_breakdown__oversized_category_ids_list__is_refused(db_session):
    """category_ids is capped at 200 entries: an oversized list is a 422 before
    any query runs, so a caller cannot force an unbounded IN clause."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.routers import budget as budget_router_module

    user = models.User(username="cap", hashed_password="x", display_name="Cap")
    db_session.add(user)
    db_session.commit()
    app = FastAPI()
    app.include_router(budget_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: user
    client = TestClient(app)
    base = {"year": 2026, "month": 8}
    resp = client.get("/budget/category-breakdown", params={**base, "category_ids": list(range(1, 202))})
    assert resp.status_code == 422
    resp = client.get("/budget/category-breakdown", params={**base, "category_ids": list(range(1, 201))})
    assert resp.status_code == 404  # at the cap it is accepted, then ids are checked for ownership


# --- Amazon export upload safety -------------------------------------------
# - zip bomb: a member whose compression ratio exceeds 100:1 is refused.
# - zip member count: more than 5000 members is refused.
# - zip traversal: member names such as ../../etc/x.csv are never used as paths
#   (the parser works in memory and never opens a file).
# - row cap: more than 200,000 CSV rows is refused.
# - upload size cap (50 MB) is enforced by the router; its test lives with Task 5.


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


_AMAZON_ROW_HEADER = "Order ID,Order Date,Product Name,Quantity,Total Owed\n"


def test_amazon_zip_bomb_refused():
    from backend.services.amazon.parse import AmazonParseError, parse_export

    bomb = _zip_bytes({"Retail.OrderHistory.1.csv": _AMAZON_ROW_HEADER.encode() + b"0" * 5_000_000})
    with pytest.raises(AmazonParseError, match="compress"):
        parse_export(bomb, "x.zip")


def test_amazon_zip_member_count_cap():
    from backend.services.amazon.parse import MAX_ZIP_MEMBERS, AmazonParseError, parse_export

    many = _zip_bytes({f"f{i}.txt": b"x" for i in range(MAX_ZIP_MEMBERS + 1)})
    with pytest.raises(AmazonParseError, match="files"):
        parse_export(many, "x.zip")
    ok = _zip_bytes(
        {f"f{i}.txt": b"x" for i in range(MAX_ZIP_MEMBERS - 1)}
        | {"Retail.OrderHistory.1.csv": _AMAZON_ROW_HEADER.encode()}
    )
    parse_export(ok, "x.zip")  # exactly at the cap is accepted


def test_amazon_zip_member_size_cap(monkeypatch):
    from backend.services.amazon import parse as amazon_parse

    monkeypatch.setattr(amazon_parse, "MAX_MEMBER_BYTES", 100)
    big = _zip_bytes({"Retail.OrderHistory.1.csv": (_AMAZON_ROW_HEADER + "1-1-1,2026-12-01,T,1,1.00\n" * 10).encode()})
    with pytest.raises(amazon_parse.AmazonParseError, match="too large"):
        amazon_parse.parse_export(big, "x.zip")


def test_amazon_zip_traversal_names_ignored(monkeypatch):
    import builtins

    from backend.services.amazon.parse import parse_export

    row = "1-1-1,2026-12-01,T,1,1.00\n"
    data = _zip_bytes({
        "../../etc/Retail.OrderHistory.evil.csv": (_AMAZON_ROW_HEADER + row).encode(),
        "/abs/Retail.OrderHistory.2.csv": (_AMAZON_ROW_HEADER + row).encode(),
    })

    def no_disk(*args, **kwargs):
        raise AssertionError("parser must not touch the filesystem")

    monkeypatch.setattr(builtins, "open", no_disk)
    items, _, _ = parse_export(data, "x.zip")
    assert len(items) == 2  # read from memory by basename match only


def test_amazon_row_cap(monkeypatch):
    from backend.services.amazon import parse as amazon_parse

    monkeypatch.setattr(amazon_parse, "MAX_CSV_ROWS", 3)
    rows = "1-1-1,2026-12-01,T,1,1.00\n"
    with pytest.raises(amazon_parse.AmazonParseError, match="rows"):
        amazon_parse.parse_export((_AMAZON_ROW_HEADER + rows * 4).encode(), "x.csv")
    items, _, _ = amazon_parse.parse_export((_AMAZON_ROW_HEADER + rows * 3).encode(), "x.csv")
    assert len(items) == 3


def test_amazon_blank_rows_count_toward_row_cap(monkeypatch):
    from backend.services.amazon import parse as amazon_parse

    monkeypatch.setattr(amazon_parse, "MAX_CSV_ROWS", 5)
    content = (_AMAZON_ROW_HEADER + "\n" * 6).encode()
    with pytest.raises(amazon_parse.AmazonParseError, match="rows"):
        amazon_parse.parse_export(content, "x.csv")


def test_amazon_missing_tz_database_is_a_parse_error_not_an_import_error(monkeypatch):
    from zoneinfo import ZoneInfoNotFoundError

    from backend.services.amazon import parse as amazon_parse

    def no_tz(_key):
        raise ZoneInfoNotFoundError("no tz data")

    amazon_parse._local_tz.cache_clear()
    monkeypatch.setattr(amazon_parse, "ZoneInfo", no_tz)
    content = (_AMAZON_ROW_HEADER + "1-1-1,2026-12-01T10:00:00Z,T,1,1.00\n").encode()
    try:
        with pytest.raises(amazon_parse.AmazonParseError, match="Time zone data is unavailable"):
            amazon_parse.parse_export(content, "x.csv")
    finally:
        amazon_parse._local_tz.cache_clear()


def _amazon_client(db_session, user):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.dependencies import get_current_user
    from backend.routers import amazon as amazon_router

    app = FastAPI()
    app.include_router(amazon_router.router)
    app.dependency_overrides[amazon_router.get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def test_amazon_foreign_member_import_item_rule_ids_404(db_session):
    """Another user's member/import/item/rule/category ids are 404 on every
    Amazon endpoint, and nothing of theirs is changed."""
    from datetime import date
    from decimal import Decimal

    from backend import models

    owner = models.User(username="az-owner", hashed_password="x", display_name="O")
    other = models.User(username="az-other", hashed_password="x", display_name="X")
    db_session.add_all([owner, other])
    db_session.flush()
    m_owner = models.HouseholdMember(user_id=owner.id, name="Own")
    m_other = models.HouseholdMember(user_id=other.id, name="Theirs")
    cat_owner = models.Category(user_id=owner.id, name="C1", type=models.CategoryType.expense)
    cat_other = models.Category(user_id=other.id, name="C2", type=models.CategoryType.expense)
    db_session.add_all([m_owner, m_other, cat_owner, cat_other])
    db_session.flush()
    imp = models.AmazonImport(user_id=other.id, member_id=m_other.id, file_kind="csv")
    db_session.add(imp)
    db_session.flush()
    item = models.AmazonOrderItem(
        user_id=other.id, member_id=m_other.id, import_id=imp.id, order_id="o1", line_no=0,
        order_date=date(2026, 1, 1), product_name="Thing", quantity=1, item_total=Decimal("1.00"),
    )
    rule = models.AmazonTypeRule(user_id=other.id, keyword="thing", category_id=cat_other.id)
    db_session.add_all([item, rule])
    db_session.commit()

    c = _amazon_client(db_session, owner)
    body = {"member_id": m_other.id, "items": [], "refunds": []}
    assert c.post("/amazon/confirm", json=body).status_code == 404
    files = {"file": ("o.csv", b"Order ID,Order Date,Product Name,Quantity,Total Owed\n", "text/csv")}
    assert c.post("/amazon/preview", data={"member_id": m_other.id}, files=files).status_code == 404
    assert c.get(f"/amazon/last-import?member_id={m_other.id}").status_code == 404
    assert c.patch(f"/amazon/imports/{imp.id}", json={"member_id": m_owner.id}).status_code == 404
    assert c.delete(f"/amazon/imports/{imp.id}").status_code == 404
    assert c.patch(f"/amazon/items/{item.id}", json={"category_id": cat_owner.id}).status_code == 404
    assert c.delete(f"/amazon/rules/{rule.id}").status_code == 404
    assert c.post("/amazon/rules", json={"keyword": "x", "category_id": cat_other.id}).status_code == 404
    # own import, foreign target member / foreign category
    own_imp = models.AmazonImport(user_id=owner.id, member_id=m_owner.id, file_kind="csv")
    db_session.add(own_imp)
    db_session.flush()
    own_item = models.AmazonOrderItem(
        user_id=owner.id, member_id=m_owner.id, import_id=own_imp.id, order_id="o2",
        line_no=0, order_date=date(2026, 1, 1), product_name="Mine", quantity=1, item_total=Decimal("1.00"),
    )
    db_session.add(own_item)
    db_session.commit()
    assert c.patch(f"/amazon/imports/{own_imp.id}", json={"member_id": m_other.id}).status_code == 404
    assert c.patch(f"/amazon/items/{own_item.id}", json={"category_id": cat_other.id}).status_code == 404
    assert [j["id"] for j in c.get("/amazon/imports").json()] == [own_imp.id]
    assert c.get("/amazon/rules").json() == []
    db_session.refresh(item)
    assert item.member_id == m_other.id and item.item_category_id is None
    assert db_session.get(models.AmazonImport, imp.id) is not None


def test_amazon_upload_size_cap(db_session, test_user):
    from backend import models

    m = models.HouseholdMember(user_id=test_user.id, name="Pat")
    db_session.add(m)
    db_session.commit()
    c = _amazon_client(db_session, test_user)
    big = b"x" * (51 * 1024 * 1024)
    r = c.post("/amazon/preview", data={"member_id": m.id}, files={"file": ("o.csv", big, "text/csv")})
    assert r.status_code == 413


def test_amazon_preview_error_does_not_echo_paths(db_session, test_user):
    from backend import models

    m = models.HouseholdMember(user_id=test_user.id, name="Pat")
    db_session.add(m)
    db_session.commit()
    c = _amazon_client(db_session, test_user)
    name = "/Users/someone/secret/dir/orders.csv"
    r = c.post("/amazon/preview", data={"member_id": m.id}, files={"file": (name, b"not,a,real\nexport\n", "text/csv")})
    assert r.status_code == 422
    assert "secret" not in r.text and "/Users" not in r.text and "orders.csv" not in r.text


def _body_limit_app(limits):
    from fastapi import FastAPI, Request

    from backend.middleware import BodySizeLimitMiddleware

    app = FastAPI()
    seen = {"handled": 0}

    @app.post("/api/amazon/preview")
    async def preview(request: Request):
        body = await request.body()
        seen["handled"] += 1  # only counts handlers that got the whole body
        return {"n": len(body)}

    app.add_middleware(BodySizeLimitMiddleware, limits=limits)
    return app, seen


def test_amazon_body_cap_rejects_on_content_length_before_handler():
    from fastapi.testclient import TestClient

    app, seen = _body_limit_app({("POST", "/api/amazon/preview"): 100})
    c = TestClient(app)
    assert c.post("/api/amazon/preview", content=b"x" * 101).status_code == 413
    assert seen["handled"] == 0
    assert c.post("/api/amazon/preview", content=b"x" * 100).status_code == 200


def test_amazon_body_cap_counts_chunked_bodies_without_content_length():
    from fastapi.testclient import TestClient

    app, seen = _body_limit_app({("POST", "/api/amazon/preview"): 100})
    c = TestClient(app)

    def chunks(n):
        for _ in range(n):
            yield b"x" * 40

    # no Content-Length (generator => chunked); 3 x 40 = 120 > 100
    assert c.post("/api/amazon/preview", content=chunks(3)).status_code == 413
    assert seen["handled"] == 0
    assert c.post("/api/amazon/preview", content=chunks(2)).status_code == 200


def test_amazon_body_cap_is_wired_into_the_app():
    from backend.main import app
    from backend.middleware import BodySizeLimitMiddleware

    assert any(m.cls is BodySizeLimitMiddleware for m in app.user_middleware)


def test_amazon_confirm_rejects_unbounded_fields(db_session, test_user):
    from backend import models

    m = models.HouseholdMember(user_id=test_user.id, name="Pat")
    db_session.add(m)
    db_session.commit()
    c = _amazon_client(db_session, test_user)
    base = {"order_id": "111-0000000-0000001", "line_no": 0, "order_date": "2026-01-01",
            "product_name": "W", "quantity": 1, "item_total": "1.00"}

    def post(**over):
        return c.post("/amazon/confirm", json={"member_id": m.id, "items": [base | over]})

    assert post(line_no=2**70).status_code == 422
    assert post(product_name="x" * 513).status_code == 422
    assert post(order_id="1" * 33).status_code == 422
    assert post(asin="B" * 17).status_code == 422
    assert post().status_code == 200


def _real_stack_client(db_session, monkeypatch, limit=100):
    """The real backend.main app (BaseHTTPMiddleware layers included) with the
    Amazon body caps shrunk and the audit log pointed at the test DB."""
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    from backend import middleware
    from backend.main import app

    monkeypatch.setitem(middleware.BODY_LIMITS, ("POST", "/api/amazon/preview"), limit)
    monkeypatch.setattr(middleware, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    return TestClient(app, raise_server_exceptions=False)


def test_amazon_body_cap_chunked_through_real_middleware_stack(db_session, monkeypatch):
    c = _real_stack_client(db_session, monkeypatch)

    def chunks():
        for _ in range(5):
            yield b"x" * 40

    r = c.post("/api/amazon/preview", content=chunks(), headers={"Content-Type": "text/csv"}, timeout=10)
    assert r.status_code == 413  # not a 500 from an ExceptionGroup
    assert "Traceback" not in r.text


def test_amazon_body_cap_content_length_through_real_middleware_stack(db_session, monkeypatch):
    c = _real_stack_client(db_session, monkeypatch)
    r = c.post("/api/amazon/preview", content=b"x" * 101, headers={"Content-Type": "text/csv"}, timeout=10)
    assert r.status_code == 413


def test_amazon_body_cap_chunked_reaches_handler_through_real_stack(db_session, test_user, monkeypatch):
    """Authenticated, valid multipart framing, chunked: the handler's body
    parsing hits the cap inside the BaseHTTPMiddleware layers. Must be 413."""
    from backend.dependencies import get_current_user, get_db
    from backend.main import app

    import signal

    def _hung(*_):
        raise TimeoutError("request hung instead of returning 413")

    previous_handler = signal.signal(signal.SIGALRM, _hung)
    c = _real_stack_client(db_session, monkeypatch)
    app.dependency_overrides[get_current_user] = lambda: test_user
    app.dependency_overrides[get_db] = lambda: db_session
    try:
        signal.alarm(15)  # TestClient has no usable timeout; fail instead of hanging

        def chunks():
            yield b'--B\r\nContent-Disposition: form-data; name="member_id"\r\n\r\n1\r\n'
            yield b'--B\r\nContent-Disposition: form-data; name="file"; filename="o.csv"\r\n\r\n'
            for _ in range(5):
                yield b"x" * 40
            yield b"\r\n--B--\r\n"

        r = c.post("/api/amazon/preview", content=chunks(),
                   headers={"Content-Type": "multipart/form-data; boundary=B"}, timeout=10)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous_handler)
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_db, None)
    assert r.status_code == 413


def test_amazon_items_filters_refuse_another_users_member_and_category(db_session, test_user):
    """/amazon/items 404s a member_id or category_id owned by another user,
    so the filters can't probe or list someone else's Amazon data."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend import models
    from backend.dependencies import get_current_user
    from backend.routers import amazon as amazon_router

    stranger = models.User(username="amz-stranger", hashed_password="x", display_name="S")
    db_session.add(stranger)
    db_session.commit()
    member = models.HouseholdMember(user_id=stranger.id, name="Eve")
    cat = models.Category(user_id=stranger.id, name="Theirs", type=models.CategoryType.expense)
    db_session.add_all([member, cat])
    db_session.commit()
    app = FastAPI()
    app.include_router(amazon_router.router)
    app.dependency_overrides[amazon_router.get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: test_user
    client = TestClient(app)
    assert client.get("/amazon/items", params={"month": "2026-10", "member_id": member.id}).status_code == 404
    assert client.get("/amazon/items", params={"month": "2026-10", "category_id": cat.id}).status_code == 404


def test_amazon_rule_apply_refuses_foreign_rule(db_session, test_user):
    """Another user's rule can be neither previewed nor applied (404), and none of its owner's items change."""
    from datetime import date
    from decimal import Decimal

    from backend import models
    from backend.tests.test_amazon_router import make_client

    owner_cat = models.Category(user_id=test_user.id, name="Pets", type=models.CategoryType.expense)
    member = models.HouseholdMember(user_id=test_user.id, name="Pat")
    stranger = models.User(username="stranger", hashed_password="x", display_name="S")
    db_session.add_all([owner_cat, member, stranger])
    db_session.commit()
    imp = models.AmazonImport(user_id=test_user.id, member_id=member.id, file_kind="csv")
    db_session.add(imp)
    db_session.commit()
    item = models.AmazonOrderItem(
        user_id=test_user.id, member_id=member.id, import_id=imp.id, order_id="111-0000000-0000009",
        line_no=1, order_date=date(2026, 12, 1), product_name="Dog bed", quantity=1, item_total=Decimal("9"),
    )
    rule = models.AmazonTypeRule(user_id=test_user.id, keyword="dog", category_id=owner_cat.id)
    db_session.add_all([item, rule])
    db_session.commit()

    foreign = make_client(db_session, stranger)
    assert foreign.get(f"/amazon/rules/{rule.id}/preview").status_code == 404
    assert foreign.post(f"/amazon/rules/{rule.id}/apply", params={"include_typed": "true"}).status_code == 404
    db_session.refresh(item)
    assert item.item_category_id is None


def test_amazon_untyped_list_and_count_are_owner_scoped(db_session, test_user):
    """The untyped list/count never include another user's items, and a foreign member_id is refused (404)."""
    from datetime import date
    from decimal import Decimal

    from backend import models
    from backend.tests.test_amazon_router import make_client

    mine = models.HouseholdMember(user_id=test_user.id, name="Pat")
    stranger = models.User(username="stranger", hashed_password="x", display_name="S")
    db_session.add_all([mine, stranger])
    db_session.commit()
    theirs = models.HouseholdMember(user_id=stranger.id, name="X")
    db_session.add(theirs)
    db_session.commit()
    for u, m in ((test_user, mine), (stranger, theirs)):
        imp = models.AmazonImport(user_id=u.id, member_id=m.id, file_kind="csv")
        db_session.add(imp)
        db_session.commit()
        db_session.add(models.AmazonOrderItem(
            user_id=u.id, member_id=m.id, import_id=imp.id, order_id="111-0000000-0000009", line_no=1,
            order_date=date(2026, 12, 1), product_name=f"item of {u.username}", quantity=1, item_total=Decimal("9"),
        ))
    db_session.commit()

    client = make_client(db_session, test_user)
    assert [i["product_name"] for i in client.get("/amazon/items/untyped").json()] == ["item of testuser"]
    assert client.get("/amazon/items/untyped/count").json() == {"count": 1}
    assert client.get("/amazon/items/untyped", params={"member_id": theirs.id}).status_code == 404
    assert client.get("/amazon/items/untyped/count", params={"member_id": theirs.id}).status_code == 404


def test_category_history_foreign_category_404(db_session, test_user, monkeypatch):
    """/spending/category-history for another user's category is 404, never its
    name, history or merchants; the caller's own category still reads."""
    from datetime import date
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend import models
    from backend.dependencies import get_current_user, get_db
    from backend.routers import spending as spending_router

    stranger = models.User(username="hist-stranger", hashed_password="x", display_name="S")
    db_session.add(stranger)
    db_session.flush()
    theirs = models.Category(user_id=stranger.id, name="Secret", type=models.CategoryType.expense)
    mine = models.Category(user_id=test_user.id, name="Mine", type=models.CategoryType.expense)
    db_session.add_all([theirs, mine])
    db_session.commit()
    monkeypatch.setattr(spending_router, "_today", lambda: date(2026, 11, 15))
    app = FastAPI()
    app.include_router(spending_router.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: test_user
    client = TestClient(app)

    refused = client.get("/spending/category-history", params={"category_id": theirs.id})
    assert refused.status_code == 404
    assert "Secret" not in refused.text
    assert client.get("/spending/category-history", params={"category_id": mine.id}).status_code == 200
