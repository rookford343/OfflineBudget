import logging
import secrets

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

# The old default, published in this public repo: anyone could sign tokens
# with it, so it is treated exactly like a missing secret.
_PUBLISHED_DEFAULT_SECRET = "dev-secret-change-in-production"  # noqa: S105 -- the value being refused, not used


class Settings(BaseSettings):
    DATABASE_URL: str = "sqlite:///./data/budget.db"
    JWT_SECRET: str = ""
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_DAYS: int = 7
    ALLOWED_ORIGINS: str = "http://127.0.0.1:5173"
    FRONTEND_URL: str | None = None  # base URL for links in emails; falls back to first ALLOWED_ORIGINS entry
    # HOST/PORT removed 2026-08-15: nothing ever read them. Both the Docker
    # CMD and scripts/start.sh pass --host/--port to uvicorn directly, so
    # setting them in .env silently did nothing -- and the Settings page was
    # listing them as real configuration. Pass the flags to uvicorn instead.

    # Email / SMTP (all optional — app runs fine without these)
    SMTP_HOST: str | None = None
    SMTP_PORT: int = 587
    SMTP_USER: str | None = None
    SMTP_PASS: str | None = None
    SMTP_FROM: str | None = None
    DAILY_SUMMARY_HOUR: int = 7  # 24-hour local time to send daily summaries
    WEEKLY_DIGEST_DAY: str = "fri"    # APScheduler cron day_of_week value -- the day the Weekly
    # Digest section (spending by category, top merchants, balance risk) gets appended to that
    # day's Daily Summary email.
    #
    # WEEKLY_DIGEST_HOUR removed 2026-08-15: it stopped meaning anything once the
    # digest became an addendum to the Daily Summary rather than its own email.
    WEEKLY_DIGEST_ENABLED: bool = False
    # Legacy name for the flag above. It was never actually a recipient list --
    # any non-blank value just meant "enabled" -- which made it a genuine
    # footgun: setting DIGEST_RECIPIENTS=wife@example.com looked like it would
    # deliver there and silently did nothing of the sort. Honoured so existing
    # .env files keep working; recipients now live in the REPORT_RECIPIENTS
    # app setting (Settings -> Notifications & Email).
    DIGEST_RECIPIENTS: str = ""
    BANK_TOKEN_ENCRYPTION_KEY: str | None = None  # Fernet key for encrypting SimpleFIN access URLs at rest
    # Same Fernet key, honest name: it now protects every secret at rest, not
    # only bank tokens (the SMTP password stored via the Settings page uses it
    # too). Falls back to BANK_TOKEN_ENCRYPTION_KEY so existing .env files
    # keep working unchanged -- see app_encryption_key below.
    APP_ENCRYPTION_KEY: str | None = None

    # Plaid (second bank-sync provider, alongside SimpleFIN). Never stored in
    # the database or returned by any endpoint -- see
    # docs/superpowers/specs/2026-10-25-plaid-sync-design.md.
    PLAID_CLIENT_ID: str | None = None
    PLAID_SECRET: str | None = None
    # "sandbox" | "production". The base URL is built from this via a fixed
    # map (never from request input) -- anything else fails fast at startup
    # rather than silently hitting the wrong Plaid environment.
    PLAID_ENV: str = "production"

    # Run mode. Only the production instance sets SCHEDULER_ENABLED, so dev and
    # test copies never run bank sync or send emails against the same accounts.
    SCHEDULER_ENABLED: bool = False
    # Housekeeping at startup: delete Amazon data past the retention window.
    AMAZON_PURGE_ON_STARTUP: bool = True
    # Housekeeping at startup: add missing default Amazon keyword rules and type
    # still-untyped items (typed items are never changed). Idempotent.
    AMAZON_RETYPE_ON_STARTUP: bool = True
    # Built frontend directory served by the backend (None = API only).
    FRONTEND_DIST_DIR: str | None = None
    # Interactive API docs at /api/docs and /api/redoc; off unless asked for.
    API_DOCS_ENABLED: bool = False
    # The live database file, which dev/test instances must never open.
    LIVE_DATABASE_PATH: str = "data/budget.db"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @field_validator("JWT_SECRET")
    @classmethod
    def _never_a_guessable_secret(cls, value: str) -> str:
        """A missing or published secret would let anyone forge a login token.
        A random one is safe; the cost is that sessions end on restart until
        JWT_SECRET is set in .env."""
        if value and value != _PUBLISHED_DEFAULT_SECRET:
            return value
        logger.warning("JWT_SECRET is not set; using a random one. Set it in .env to keep logins across restarts.")
        return secrets.token_urlsafe(48)

    @field_validator("PLAID_ENV")
    @classmethod
    def _plaid_env_must_be_known(cls, value: str) -> str:
        allowed = {"sandbox", "production"}
        if value not in allowed:
            raise ValueError(f"PLAID_ENV must be one of {sorted(allowed)}, got {value!r}")
        return value

    @property
    def allowed_origins_list(self) -> list[str]:
        return [o.strip() for o in self.ALLOWED_ORIGINS.split(",")]

    @property
    def frontend_url(self) -> str:
        if self.FRONTEND_URL:
            return self.FRONTEND_URL.rstrip("/")
        return self.allowed_origins_list[0].rstrip("/")

    @property
    def weekly_digest_enabled(self) -> bool:
        """New flag wins; the legacy DIGEST_RECIPIENTS is treated as the
        boolean it always really was (any non-blank value = enabled)."""
        return self.WEEKLY_DIGEST_ENABLED or bool(self.DIGEST_RECIPIENTS.strip())

    @property
    def app_encryption_key(self) -> str | None:
        """One Fernet key for every secret at rest. APP_ENCRYPTION_KEY is the
        name going forward; BANK_TOKEN_ENCRYPTION_KEY is honoured so existing
        deployments (and the user's live .env) need no change."""
        return self.APP_ENCRYPTION_KEY or self.BANK_TOKEN_ENCRYPTION_KEY


settings = Settings()
