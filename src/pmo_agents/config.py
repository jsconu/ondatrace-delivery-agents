from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Anchored to the repo root rather than left cwd-relative (".env") -- a cwd-relative path silently
# finds nothing when this process is launched from a different working directory (e.g. some
# process-launcher/service contexts), leaving anthropic_api_key unset with no error until the
# first real API call fails deep inside the Anthropic SDK.
_ENV_FILE = Path(__file__).parent.parent.parent / ".env"


class Settings(BaseSettings):
    # Compatibility default. MCP-only deployments explicitly set SERVER_AI_ENABLED=false.
    server_ai_enabled: bool = True
    support_self_service_only: bool = False
    support_email: str = ""
    support_primary_email: str = ""
    support_backup_email: str = ""
    support_portal_url: str = ""
    memory_indexed_link_lookup: bool = False
    # env_ignore_empty: a variable set to "" (as Railway leaves one whose value was cleared) means
    # "use the default", not an empty model name or log level.
    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore", env_ignore_empty=True)

    database_url: str = "postgresql://pmo:pmo@localhost:5432/pmo_agents"
    test_database_url: str = "postgresql://pmo:pmo@localhost:5432/pmo_agents_test"
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-sonnet-5"
    # Only used to estimate each org's AI cost (pmo_agents/llm_usage.py). Keep them at the current
    # price of anthropic_model: https://platform.claude.com/docs/en/about-claude/pricing (claude-sonnet-5
    # is $2 / $10 per million input / output tokens; web search is $10 per 1,000 searches).
    llm_input_usd_per_million_tokens: float = 2.0
    llm_output_usd_per_million_tokens: float = 10.0
    web_search_usd_per_thousand: float = 10.0
    # A smaller, cheaper model for high-volume simple calls (sorting each new message).
    anthropic_light_model: str = "claude-haiku-4-5-20251001"
    # Model routing (pmo_agents/llm_router.py): "provider:model" for each tier, e.g.
    # "openai:gpt-6-luna". Empty means ANTHROPIC_MODEL / ANTHROPIC_LIGHT_MODEL.
    ai_main_model: str = ""
    ai_light_model: str = ""
    # Per pipeline stage, a model that replaces its tier's, e.g. AI_STAGE_MODELS=
    # '{"classification": "openai:gpt-6-luna", "portfolio_reasoning": "anthropic:claude-opus-5-5"}'.
    # Stage names are the cost-report labels (llm_router.STAGES). Ignored while AI is simulated.
    ai_stage_models: dict[str, str] = {}
    # Features paused for the design-partner pilot (pmo_agents/pilot_scope.py lists them and what
    # pausing each one stops). Remove a name to bring that feature back; [] restores everything.
    pilot_paused_features: list[str] = [
        "coaching", "industry_watch", "intake", "backlog", "schedule_editing", "resources", "metrics",
        "reports", "exports", "comms_cadence", "digests", "gmail", "easter_eggs", "google_zoom",
        "direct_connectors",
    ]
    # Pilot organizations (orgs.is_pilot) ask each person's role, and the Owner for the sources, on
    # the first visit (pmo_agents/pilot_setup.py).
    pilot_setup: bool = True
    # Opt-in until a paid held-out evaluation establishes the chosen model's quality.
    ai_portfolio_fast_model: str = ""
    openai_api_key: str | None = None
    # OpenAI reasoning effort (none/low/medium/high/xhigh/max); empty keeps the model's default.
    openai_reasoning_effort: str = ""
    # Price per model spec: [input $/M, output $/M, cache-read multiplier, cache-write multiplier].
    # Used to record each call at its true cost. OpenAI rows were verified against OpenAI's
    # official model/pricing pages on 2026-10-07 (Luna again 2026-10-11), Opus 5.5 against
    # Anthropic's pricing page on 2026-10-11; re-check if routing or provider prices change.
    llm_model_prices: dict[str, list[float]] = {
        "anthropic:claude-sonnet-5": [2.0, 10.0, 0.1, 2.0],
        "anthropic:claude-opus-5-5": [4.0, 20.0, 0.05, 2.0],
        "anthropic:claude-haiku-4-5-20251001": [1.0, 5.0, 0.1, 2.0],
        "openai:gpt-6-luna": [0.10, 0.50, 0.1, 1.0],
        "openai:gpt-6.1-sol": [2.0, 10.0, 0.1, 1.0],
        "openai:gpt-6-astra": [10.0, 50.0, 0.1, 1.0],
    }
    # Prompt caching (portfolio reasoning): a 1-hour cache, since a 5-minute one would expire between
    # 30-minute passes (its write premium is the model's cache-write multiplier above).
    llm_cache_ttl: str = "1h"
    app_env: str = "local"
    log_level: str = "INFO"
    # Deployment-wide browser policy. These are product defaults, not HIPAA-mandated durations.
    session_idle_minutes: int = Field(default=30, ge=1, le=1440)
    session_absolute_hours: int = Field(default=8, ge=1, le=24)
    # When enabled, site-wide operators and organization Owners must have TOTP MFA enrolled
    # before privileged administration routes are allowed. Regular project work is unchanged.
    require_privileged_mfa: bool = False
    # When enabled, everyone must turn on two-factor login before using the app: a signed-in person
    # without it is sent to /account/security first (webapp/auth.py require_terms_accepted), and
    # can't turn it off. Production sets it for the pilot (REQUIRE_MFA=true on Railway).
    require_mfa: bool = False
    # Accounts that may skip require_mfa, as comma-separated email addresses. It exists for one case: a
    # directory reviewer's test login, which cannot receive a code. An address listed here is still
    # required to use two-factor login if it is an operator, or an Owner or Admin of any organization
    # (webapp/auth.py mfa_required_for), so the exemption can never cover an account with authority.
    mfa_exempt_emails: str = ""
    # Security hardening: CSRF protection (webapp/csrf.py) is on by default everywhere. The one
    # place this flips False is tests/conftest.py's own autouse fixture -- every existing webapp
    # test posts a plain {"field": "value"} dict with no token, and updating ~90 forms' worth of
    # test call sites would be pure busywork with no real security benefit (this exact flag, not
    # the tests, is what proves the real protection -- see tests/webapp/test_csrf.py).
    csrf_protection_enabled: bool = True
    # Same on-by-default-except-in-tests shape as csrf_protection_enabled above -- webapp/rate_limit.py.
    rate_limiting_enabled: bool = True
    # Assistant (MCP) tool-call limits shared across every instance (pmo_agents/mcp_quota.py). On by
    # default; tests that don't exercise limits switch it off the same way they do rate_limiting_enabled.
    mcp_quota_enabled: bool = True
    # Enable only after the CIMD/legacy-client drill; disabling keeps DCR and existing bearer tokens working.
    mcp_cimd_enabled: bool = False
    # Lets a person approve or decline a proposed change by clicking in an assistant's card, when they chose to grant
    # the separate "decide" permission (pmo_agents/mcp_decide.py). Off: the permission is not offered and any grant
    # that holds it is trimmed to what it could do before. Turn on per deployment only after the host-visibility drill.
    mcp_decide_org_ids: str = ""
    mcp_decide_enabled: bool = False
    # Key for the argument hashes in the assistant audit trail (pmo_agents/mcp_audit.py). Falls back to
    # ENCRYPTION_KEY. Changing it only stops new hashes matching old ones; nothing else depends on it.
    mcp_audit_salt: str | None = None
    # How long assistant audit events are kept before the worker deletes them.
    mcp_audit_retention_days: int = 400
    # Encryption at rest (pmo_agents/encryption.py) for stored OAuth/connector credentials --
    # Slack bot tokens (org_connectors.credentials) and Google/Microsoft OAuth access+refresh
    # tokens (calendar/email/docs connections), all previously stored as plain text. A Fernet key
    # (44 base64-url-safe chars) -- generate one with:
    # python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    encryption_key: str | None = None
    # Only while changing ENCRYPTION_KEY: the old key (or several, comma-separated). Values sealed
    # with it still read, everything new is sealed with ENCRYPTION_KEY, and
    # scripts/rotate_encryption_key.py re-seals what's stored. Remove it once that script reports
    # nothing left on an old key.
    encryption_key_previous: str | None = None
    # Phase 40: Stripe test-mode keys during development; only switch to real live keys once
    # ready to go live. Same blank-string-to-None handling as anthropic_api_key below.
    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None
    # Self-service purchase (pmo_agents/billing/plans.py): the Stripe Price for the AI agent and for
    # each paid add-on, one per team-size tier. Blank means that item isn't on sale at that tier.
    stripe_price_agent_small: str = ""
    stripe_price_agent_medium: str = ""
    stripe_price_agent_large: str = ""  # no longer sold; kept so an old subscription holding it keeps access
    # Solo, $19 a month: one person, no project cap. Blank means Solo isn't on sale.
    stripe_price_solo: str = ""
    # Comma-separated IDs of retired prices ($79 / $299 / $1,799 and the like) that live subscriptions still hold.
    stripe_legacy_price_ids: str = ""
    # The Coaching and Industry insights add-ons are no longer sold (their prices run nothing now).
    stripe_price_coaching_small: str = ""
    stripe_price_coaching_medium: str = ""
    stripe_price_coaching_large: str = ""
    stripe_price_industry_watch_small: str = ""
    stripe_price_industry_watch_medium: str = ""
    stripe_price_industry_watch_large: str = ""
    # The first flat prices. No longer sold, but a subscription holding one keeps its access.
    stripe_price_agent: str = ""
    stripe_price_coaching: str = ""
    stripe_price_industry_watch: str = ""
    # Anyone can create a team at /signup only while this is on. Off until real AI is switched on.
    signup_enabled: bool = False
    # Separate switch for no-card Lite signup. Off until quota + Claude acceptance gates pass.
    signup_lite_enabled: bool = False
    # Addresses whose website visits are not counted (the owner's own), comma-separated; CIDR ranges allowed,
    # e.g. "203.0.113.7,2001:db8:1:2::/64". See pmo_agents/analytics/site_visits.py.
    site_visits_exclude_ips: str = ""
    # Separately permit verified Lite owners in the restricted MCP rollout.
    # Both this and Lite signup remain off until Claude host acceptance passes.
    mcp_lite_access_enabled: bool = False
    signup_trial_days: int = 30
    # A new self-service team's monthly AI budget in dollars, so its AI spend stays below its price.
    # Stripe's confirmation then sets the budget for the tier the team chose (billing/plans.py).
    signup_monthly_ai_budget_usd: float = 40.0
    # Phase 42: Deepgram (STT) + ElevenLabs (TTS) for the Help bot's voice front-end. Same
    # blank-string-to-None handling as every other key here.
    deepgram_api_key: str | None = None
    elevenlabs_api_key: str | None = None
    elevenlabs_voice_id: str | None = None
    # Voice help and voice intake (Deepgram + ElevenLabs, both paid) are off in this version: their
    # links stay, but they lead to a "not set up in this version" page and every voice endpoint
    # refuses, so no voice call can be made. The code is kept; VOICE_ENABLED=true brings it back.
    voice_enabled: bool = False
    # Outbound notification/password-reset email via SmtpEmailSender. The sender now fails clearly
    # when unconfigured rather than claiming a reset message was sent; pilot_preflight.py treats
    # usable SMTP as required for unsupervised design-partner access. This remains behind a
    # swappable EmailSender Protocol;
    # a future real Gmail/Outlook OAuth inbox integration is a separate implementation of that
    # same Protocol, not a rework of these settings.
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    lite_signup_notify_email: str = ""
    notification_from_email: str | None = None
    # Send through the Gmail API over HTTPS instead of SMTP (pmo_agents/notifications/email.py,
    # GmailApiEmailSender). The whole JSON key of a Google service account that a Workspace admin
    # has allowed, by domain-wide delegation, to use the gmail.send scope as
    # notification_from_email. Railway blocks outbound mail ports on its lower plans; HTTPS works.
    gmail_service_account_json: str | None = None
    # Public address of the web app (e.g. https://app.example.com), used to put a link to the finding
    # in attention alert emails (notifications/attention_alerts.py). Jobs run outside any request, so
    # they can't work it out; without it the email just says to open Today.
    app_base_url: str | None = None
    # Phase 50: real Slack OAuth integration.
    slack_client_id: str | None = None
    slack_client_secret: str | None = None
    # Salesforce platform OAuth for the personal read-only Opportunity signal source. Salesforce
    # now recommends External Client Apps for new integrations; these are the server-side client
    # credentials for its authorization-code + refresh-token flow.
    salesforce_client_id: str | None = None
    salesforce_client_secret: str | None = None
    # Atlassian sign-in (OAuth 2.0 3LO) for connecting Jira in one click; see docs/connections_setup.md.
    atlassian_client_id: str | None = None
    atlassian_client_secret: str | None = None
    # Phase D (BACKLOG.md): verifies inbound Slack Events API webhooks (HMAC-SHA256 over the raw
    # request body, see connectors/slack_events.py) -- Phase 50 deliberately had no such setting
    # since nothing registered an Events API subscription yet; this is the first inbound webhook
    # from Slack, everything before it was outbound calls this app initiated.
    slack_signing_secret: str | None = None
    # Merchandise: print-on-demand fulfillment via Printful. A no-op, not an error, when unset --
    # order-submission simply fails closed with a clear error until this is configured, same as
    # every other optional integration key here.
    printful_api_key: str | None = None
    # Per-user calendar integration (Phase 53): Google Calendar + Microsoft/Outlook (Graph),
    # both providers from the start. Each is its own OAuth app registration (Google Cloud
    # Console / Azure App Registration) with its own fixed redirect URI, so both client id/secret
    # pairs are configured independently -- neither is required for the other to work.
    # One app per provider for the account-level sign-in (Google Workspace, Microsoft 365): every
    # Google or Microsoft service below uses it unless it has its own. A sign-in only works with the
    # app that made it, so one account sign-in can serve mail, calendar and docs together.
    google_client_id: str | None = None
    google_client_secret: str | None = None
    microsoft_client_id: str | None = None
    microsoft_client_secret: str | None = None
    google_calendar_client_id: str | None = None
    google_calendar_client_secret: str | None = None
    microsoft_calendar_client_id: str | None = None
    microsoft_calendar_client_secret: str | None = None
    # Per-user email integration (Phase 54): Gmail + Microsoft/Outlook (Graph mail), both
    # providers, both directions (pull as a signal, send directly and via approved Comms drafts).
    # Deliberately SEPARATE OAuth app credentials from the calendar ones above -- a real Google
    # Cloud / Azure app registration is scoped to the specific APIs/scopes it requests, so reusing
    # the calendar app's client id/secret here would silently grant it mail scopes too.
    google_gmail_client_id: str | None = None
    google_gmail_client_secret: str | None = None
    microsoft_gmail_client_id: str | None = None
    microsoft_gmail_client_secret: str | None = None
    # Per-user docs export integration (Phase 55): Google Docs + Microsoft Word, export-only
    # (publish already-generated agent output as a real, editable document). Deliberately a THIRD
    # separate OAuth app pair per provider, same reasoning as the calendar/email blocks above -- a
    # real vendor app registration is scoped to the specific APIs/scopes it requests.
    google_docs_client_id: str | None = None
    google_docs_client_secret: str | None = None
    microsoft_docs_client_id: str | None = None
    microsoft_docs_client_secret: str | None = None
    # Teams channel reading (pmo_agents/connectors/teams_oauth.py). The same Microsoft app
    # registration can serve this, with the Teams read permissions added; see
    # docs/connections_setup.md.
    microsoft_teams_client_id: str | None = None
    microsoft_teams_client_secret: str | None = None
    # Automatic meeting transcripts (pmo_agents/meeting_platforms; setup steps in
    # docs/meeting_transcripts_setup.md). Google Meet falls back to the Google app above.
    zoom_client_id: str | None = None
    zoom_client_secret: str | None = None
    webex_client_id: str | None = None
    webex_client_secret: str | None = None
    google_meet_client_id: str | None = None
    google_meet_client_secret: str | None = None
    # Crash reporting via Sentry (webapp/main.py). A no-op, not an error, when unset --
    # sentry_sdk.init() with a None/blank dsn is the SDK's own documented way of disabling itself,
    # same "quietly does nothing until configured" shape as every other optional integration key
    # here. Create a free project at sentry.io (Python -> FastAPI) and paste its DSN here.
    sentry_dsn: str | None = None
    # Kill switch for the background worker (pmo_agents/worker). Read when the process starts, so
    # changing it means restarting the worker service. While false the worker keeps ticking (and
    # keeps sending its Sentry heartbeat) but runs no jobs.
    worker_enabled: bool = True

    @field_validator("anthropic_api_key", mode="before")
    @classmethod
    def _trim_anthropic_api_key(cls, value):
        return (value.strip() or None) if isinstance(value, str) else value

    @field_validator(
        "anthropic_api_key", "stripe_secret_key", "stripe_webhook_secret",
        "deepgram_api_key", "elevenlabs_api_key", "elevenlabs_voice_id",
        "smtp_host", "smtp_username", "smtp_password", "notification_from_email", "app_base_url",
        "gmail_service_account_json",
        "slack_client_id", "slack_client_secret", "salesforce_client_id", "salesforce_client_secret",
        "atlassian_client_id", "atlassian_client_secret",
        "slack_signing_secret", "printful_api_key",
        "google_client_id", "google_client_secret", "microsoft_client_id", "microsoft_client_secret",
        "google_calendar_client_id", "google_calendar_client_secret",
        "microsoft_calendar_client_id", "microsoft_calendar_client_secret",
        "google_gmail_client_id", "google_gmail_client_secret",
        "microsoft_gmail_client_id", "microsoft_gmail_client_secret",
        "google_docs_client_id", "google_docs_client_secret",
        "microsoft_docs_client_id", "microsoft_docs_client_secret",
        "microsoft_teams_client_id", "microsoft_teams_client_secret",
        "zoom_client_id", "zoom_client_secret", "webex_client_id", "webex_client_secret",
        "google_meet_client_id", "google_meet_client_secret",
        "encryption_key", "encryption_key_previous", "sentry_dsn",
        mode="before",
    )
    @classmethod
    def _blank_key_is_unset(cls, value):
        # An empty ANTHROPIC_API_KEY= in .env should behave as "not configured", not as a
        # literal empty-string key passed to the Anthropic SDK (which would short-circuit the
        # SDK's own env-var fallback and produce a confusing auth error instead of a clear one).
        # Same reasoning applies to every other key listed above.
        return value or None

    @model_validator(mode="after")
    def _services_share_the_provider_app(self):
        for provider, services in (("google", ("calendar", "gmail", "docs")),
                                   ("microsoft", ("calendar", "gmail", "docs", "teams"))):
            for service in services:
                for part in ("client_id", "client_secret"):
                    name = f"{provider}_{service}_{part}"
                    if getattr(self, name) is None:
                        setattr(self, name, getattr(self, f"{provider}_{part}"))
        return self

    @field_validator("anthropic_model", "anthropic_light_model", mode="before")
    @classmethod
    def _blank_model_is_default(cls, value, info):
        # A blank ANTHROPIC_MODEL= (as production has) would otherwise ask Anthropic for a model
        # with no name once simulated AI is switched off.
        if isinstance(value, str) and value.strip():
            return value.strip()
        return cls.model_fields[info.field_name].default

    @field_validator("log_level", mode="before")
    @classmethod
    def _blank_log_level_is_default(cls, value):
        # A blank LOG_LEVEL= (as the production worker once had) otherwise reaches
        # logging.basicConfig as '' and crashes the process at startup with "Unknown level: ''".
        return (value or "").strip().upper() or "INFO"


settings = Settings()

