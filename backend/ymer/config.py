"""Application settings, loaded from environment variables (prefix ``YMER_``).

A ``.env`` file in the repository root or in ``backend/`` is read automatically
in development. Values passed to ``create_app(overrides)`` win over both.
"""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_BACKEND_DIR = Path(__file__).resolve().parent.parent
_REPO_ROOT = _BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="YMER_",
        env_file=(_REPO_ROOT / ".env", _BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Literal["development", "test", "production"] = "development"
    secret_key: str = "change-me"

    database_url: str = "postgresql+psycopg://ymer:ymer@localhost:5432/ymer"
    test_database_url: str = "postgresql+psycopg://ymer:ymer@localhost:5432/ymer_test"
    database_echo: bool = False

    redis_url: str = "redis://localhost:6379/0"

    s3_endpoint_url: str | None = "http://localhost:9000"
    s3_access_key: str = "ymer"
    s3_secret_key: str = "ymer-dev-secret"
    s3_bucket: str = "ymer"
    s3_region: str = "us-east-1"
    # Seconds an upload or download to S3 may wait for the storage server.
    s3_timeout: float = 30.0

    # Comma-separated in the environment: YMER_CORS_ORIGINS=http://a,http://b
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173"]
    )

    # JWT lifetimes in seconds. Access tokens are short-lived; refresh tokens mint new ones.
    jwt_access_ttl: int = 15 * 60
    jwt_refresh_ttl: int = 30 * 24 * 60 * 60

    # Operators can always provision accounts with the local create-user command.
    registration_enabled: bool = True

    # Browser sessions live in httpOnly cookies (ymer.auth.cookies). Secure cookies are only
    # sent over HTTPS; unset means "Secure in production". Leave the domain unset unless the
    # API and the app are on different subdomains of one site (then e.g. ".example.com").
    cookie_secure: bool | None = None
    cookie_domain: str | None = None
    # Number of reverse proxies in front of Flask whose X-Forwarded-For / -Proto headers
    # are trusted. Rate limits and the audit log use the client address they report.
    trusted_proxies: int = 0

    # --- Rate limits (ymer.ratelimit), counted in Redis -------------------------------
    rate_limit_enabled: bool = True
    # Any /api request, per signed-in user (or per address when signed out), per minute.
    rate_limit_api: int = 600
    # Sign-in attempts per address per minute, and failed sign-ins per email per 15 minutes.
    rate_limit_login: int = 20
    rate_limit_login_failures: int = 10
    # New accounts per address per hour.
    rate_limit_register: int = 10
    # Uploads per user per minute, and Factory git pushes per user per hour.
    rate_limit_uploads: int = 60
    rate_limit_git_push: int = 20
    # Imports and template uses per user per minute.
    rate_limit_imports: int = 10
    # Customer portal: ideas sent in per address per hour and per form per day, and
    # changes (messages, answers, sign-offs) per address per minute.
    rate_limit_intake: int = 5
    rate_limit_intake_daily: int = 100
    rate_limit_portal: int = 30

    # Audit events older than this are removed by `flask --app wsgi prune-audit`.
    audit_retention_days: int = 365

    # Browser-facing S3 endpoint for presigned download URLs, when it differs from
    # s3_endpoint_url (e.g. the backend reaches MinIO as http://minio:9000 inside Docker).
    s3_public_endpoint_url: str | None = None
    # Largest upload accepted, in bytes.
    max_upload_bytes: int = 25 * 1024 * 1024
    # Largest import (a zip of Markdown/CSV, such as a Notion export), in bytes.
    max_import_bytes: int = 100 * 1024 * 1024

    # Shared secret the collab service (collab/) sends on /internal/collab/* requests.
    collab_secret: str = "change-me-collab"
    # Internal HTTP destination for database change notifications (not the browser URL).
    collab_notify_url: str = "http://localhost:1234"
    # An automatic version snapshot is taken on save when the newest one is older than this.
    version_interval: int = 10 * 60

    # Seconds each dependency check in /api/health/ready may take.
    health_check_timeout: float = 2.0

    # --- Logs and metrics (ymer.observability) ----------------------------------------
    # "text" for people reading a terminal, "json" for a log pipeline (one object per line).
    log_format: Literal["text", "json"] = "text"
    log_level: str = "INFO"
    # Prometheus metrics at GET /metrics (outside /api, so the bundled nginx never serves
    # it publicly). With a token set, scrapers must send "Authorization: Bearer <token>".
    metrics_enabled: bool = True
    metrics_token: str | None = None

    # --- AI layer (ymer.ai) -----------------------------------------------------------
    # Which model answers chat-style requests (assist, Q&A, generation):
    #   fake       deterministic stand-in, no network, no key; for development and tests
    #   anthropic  Claude through the Anthropic API (key: ANTHROPIC_API_KEY or YMER_AI_API_KEY)
    #   openai     any OpenAI-compatible endpoint (Ollama, vLLM, LM Studio...) at YMER_AI_BASE_URL
    #   off        AI features are hidden and their routes answer 503
    ai_provider: Literal["fake", "anthropic", "openai", "local", "off"] = "fake"
    ai_model: str = "claude-opus-5-5"
    # Effort for Claude (low / medium / high / xhigh / max). Editor assists are short tasks.
    ai_effort: str = "medium"
    # Retry a declined Claude request on Anthropic's recommended fallback model.
    ai_fallbacks: bool = True
    ai_credential_secret: str | None = None
    ai_api_key: str | None = None
    ai_base_url: str | None = None
    ai_timeout: float = 120.0
    # More chat models a Factory project can pick, besides the default above: a JSON list
    # (see ymer/ai/catalog.py). Keys are named by environment variable, never written here.
    ai_models: str | None = None
    # What the default model costs, for the usage ledger's estimates: JSON like a catalog
    # entry's "price" (US dollars per million tokens, with its source). Unset: unknown.
    ai_default_price: str | None = None
    # Embeddings for semantic search and Q&A. Claude has no embeddings API, so this is
    # separate: "fake" (hashed bag of words, no network) or "openai" (an OpenAI-compatible
    # /embeddings endpoint, e.g. Ollama with nomic-embed-text).
    ai_embedding_provider: Literal["fake", "openai", "local", "off"] = "fake"
    ai_local_embedding_id: str | None = None
    ai_embedding_model: str = "hash-256"
    ai_embedding_base_url: str | None = None
    ai_embedding_api_key: str | None = None
    # Index pages for semantic search in the request that changed them (handy in
    # development) instead of leaving them to `flask --app wsgi ai-worker`.
    ai_index_inline: bool = False
    # AI requests per user per minute (0 = unlimited). Counted in Redis.
    ai_rate_limit: int = 30

    # --- Factory builds (ymer.factory) ------------------------------------------------
    # Where code the AI writes is run (tests, builds):
    #   fake    nothing runs: test files are only checked for syntax; for development/tests
    #   docker  one locked-down container per command (no network, CPU/memory/time limits)
    #   modal   the same, hosted on Modal (modal.com): the server needs no Docker
    #   off     builds are turned off
    factory_workspace_proposals: bool = False
    factory_sandbox: Literal["fake", "docker", "modal", "off"] = "fake"
    factory_docker_bin: str = "docker"
    factory_memory: str = "1g"
    factory_cpus: str = "1"
    # Modal sandbox (factory_sandbox="modal"). Credentials default to Modal's own
    # MODAL_TOKEN_ID / MODAL_TOKEN_SECRET environment variables.
    factory_modal_app: str = "ymer-factory"
    factory_modal_token_id: str | None = None
    factory_modal_token_secret: str | None = None
    # Images are built by Modal from infra/factory/<stack>.Dockerfile unless a registry
    # holding the pushed images is set (e.g. ghcr.io/you, giving ghcr.io/you/python-cli:1).
    factory_modal_dockerfiles: str | None = None
    factory_modal_registry: str | None = None
    factory_command_timeout: int = 300
    # Stack packs (ymer.factory.packs): more folders of packs, comma separated, and the
    # ones an admin approved, as key@version=sha256:<digest>, comma separated. A pack in
    # those folders is loaded only when its exact digest is approved.
    factory_pack_dirs: str | None = None
    factory_pack_allow: str | None = None
    # Skills (ymer.factory.skills): playbooks the build agent loads when a task calls for
    # one. false turns them off on every build (builds then get only the built-in tools).
    # More skill folders, comma separated, are added with factory_skill_dirs.
    factory_skills: bool = True
    factory_skill_dirs: str | None = None
    # MCP servers a factory's builds may call as tools, approved by the admin: a JSON
    # list (see ymer/factory/mcp/__init__.py). Header values are named by environment
    # variable, never written here.
    mcp_servers: str | None = None
    # Ymer's own MCP gateway (ymer.mcp, POST /api/mcp): AI clients such as Claude Code or
    # Codex read a workspace's Factory projects with a person's scoped token. false turns
    # the gateway off (every call answers 404; tokens are kept). Tokens last
    # mcp_token_days unless made shorter, and a token is refused after
    # mcp_rate_limit calls a minute.
    mcp_gateway: bool = True
    mcp_token_days: int = Field(default=30, ge=1, le=365)
    mcp_rate_limit: int = Field(default=120, ge=1)
    # Run builds in the request that starts them (development) instead of in
    # `flask --app wsgi factory-worker`.
    factory_run_inline: bool = False
    # A worker renews its lease on a running build or check about every third of this many
    # seconds. When a lease runs out (the worker crashed or hung), the run is marked failed
    # and queued again, at most factory_run_retries times in a row. A run nobody claimed
    # for that long in inline mode (the thread that should have run it died) is started.
    factory_lease_seconds: int = Field(default=90, ge=3)
    factory_run_retries: int = Field(default=1, ge=0)
    # A worker that commits nothing for this long (a stuck thread in a live process)
    # stops renewing its lease. Keep it above the longest command plus a model call.
    factory_stall_seconds: int = Field(default=1200, ge=30)
    # Durable runs (ymer/factory/states.py). A build that ends on a passing problem (its
    # worker stopped responding, the model provider was overloaded, the sandbox failed)
    # is retried after factory_retry_base_seconds, doubled for each retry before it, at
    # most factory_retry_max_seconds (still at most factory_run_retries times in a row).
    factory_retry_base_seconds: int = Field(default=30, ge=0)
    factory_retry_max_seconds: int = Field(default=900, ge=0)
    # The longest a build may run, wall clock, from when it started (0: no limit). The
    # run is cancelled when it is reached, sandbox command and all.
    factory_max_run_seconds: int = Field(default=7200, ge=0)
    # Per sandbox command: most processes, and most disk the working files may grow to
    # (MB; the command fails when it is passed), and the size of its /tmp (MB).
    factory_pids: int = Field(default=256, ge=16)
    factory_disk_mb: int = Field(default=1024, ge=16)
    factory_tmp_mb: int = Field(default=256, ge=16)
    # The Docker daemon the build sandbox uses (factory_sandbox="docker"), for example
    # "ssh://builder@10.0.0.5" or "tcp://builder:2376" with TLS: a dedicated host, so the
    # Ymer server and worker need no Docker socket of their own. Empty: the docker CLI's
    # default (DOCKER_HOST, else the local socket). factory_docker_tls_dir holds the
    # client certificates for tcp:// (ca.pem, cert.pem, key.pem).
    factory_docker_host: str | None = None
    factory_docker_tls_dir: str | None = None
    # How long a finished build's log details are kept, in days (0: forever). The lines
    # saying how it started and ended are always kept.
    factory_event_retention_days: int = Field(default=90, ge=0)
    # Parallel builds (ymer/factory/scheduler.py): how many independent tasks of one build
    # run at the same time (1 builds one task at a time, as before), how many may run at
    # once across a workspace's builds (each build may always run one), and how many times
    # a task whose changes clash with other tasks' is started again on the newer files
    # before it stops for a person.
    factory_parallel_tasks: int = Field(default=3, ge=1, le=16)
    factory_workspace_parallel_tasks: int = Field(default=6, ge=1)
    factory_merge_retries: int = Field(default=1, ge=0, le=5)
    # Budgets per build run: model turns in total, turns per task, and tokens.
    factory_max_steps: int = 300
    factory_task_steps: int = 30
    factory_max_tokens: int = 3_000_000
    # Tokens all Factory builds in one workspace may use per calendar month (UTC), unless
    # the workspace's owner sets its own limit. 0 means no limit.
    factory_workspace_monthly_tokens: int = 20_000_000
    # Every model call of a build or review role reserves tokens against the run's and
    # the workspace's budgets before it is sent (ymer.factory.usage), so builds running
    # at the same time cannot spend past a limit. A call reserves at least this many, or
    # more when the conversation's last turn cost more. A reservation a crashed worker
    # never settled stops counting after the TTL.
    factory_call_reserve_tokens: int = Field(default=20_000, ge=1_000, le=1_000_000)
    factory_reservation_ttl_seconds: int = Field(default=1_800, ge=60)
    # Delivery (F4). Releases are pushed over HTTPS to these hosts only, with a token the
    # person types in for that push (never stored).
    factory_git_hosts: str = "github.com,gitlab.com,bitbucket.org,codeberg.org"
    # Also allow file:// remotes (tests and local experiments only).
    factory_git_allow_local: bool = False
    # CA bundle git should trust, for a self-hosted Git server with a private certificate.
    factory_git_ca_bundle: str | None = None
    factory_git_timeout: int = 120
    # Where releases' files are kept (ymer.factory.artifacts): "db" (the database only),
    # "dual" (also an immutable object in S3; reads use the database copy) or "object"
    # (S3 only; the release is not created unless its upload is read back intact).
    factory_release_store: Literal["db", "dual", "object"] = "dual"
    # How long a preview link works.
    factory_preview_minutes: int = 60
    # Built apps' own containers (ymer.factory.apps): the checks build the Dockerfile an
    # app ships and try it, and server apps get live previews. Where they run:
    #   auto    the same kind as factory_sandbox (docker, modal, fake; off when it is off)
    #   docker  the local Docker daemon (or DOCKER_HOST), modal on Modal, fake nothing runs
    #   off     no container check and no live previews
    factory_apps: Literal["auto", "docker", "modal", "fake", "off"] = "auto"
    # Network for `docker build` of an app's image: "default" lets the Dockerfile install
    # the app's dependencies; "none" allows only images that need nothing from outside.
    factory_image_network: str = "default"
    factory_image_timeout: int = Field(default=900, ge=30)
    # Limits of a running app (a check's smoke run or a live preview).
    factory_app_memory: str = "512m"
    factory_app_cpus: str = "0.5"
    # Live previews are served at their own address, one per factory, from this pattern:
    # "*" is replaced by the factory's preview name, e.g. "https://*.apps.example.com" (a
    # wildcard DNS record pointing at Ymer; see docs/production.md), or for development
    # "http://*.preview.localhost:5000". Empty: no live previews.
    factory_preview_url: str | None = None
    # Shorthand for production behind HTTPS: YMER_PREVIEW_DOMAIN=apps.example.com means
    # https://*.apps.example.com (the bundle's Caddy serves that wildcard too).
    preview_domain: str | None = None
    # A live preview stops after this many minutes without a visit, and after this many
    # minutes in all. At most this many run at once on the server; starting another
    # stops the one visited least recently.
    factory_preview_idle_minutes: int = Field(default=30, ge=1)
    factory_preview_max_minutes: int = Field(default=240, ge=5)
    factory_preview_max: int = Field(default=5, ge=1)
    # Docker app host: where a preview's port is published, and the host Ymer's proxy
    # uses to reach it (another name when Ymer runs in a container or Docker is remote).
    # With a network set, previews join that Docker network instead and are reached by
    # container name (nothing is published).
    factory_preview_publish_host: str = "127.0.0.1"
    factory_preview_upstream_host: str = "127.0.0.1"
    factory_preview_network: str | None = None
    # One-step deploy of released apps (ymer.factory.deploy). Hosted deploys are served
    # by Ymer at their own address from this pattern: "*" is replaced by the name the
    # team picks, e.g. "https://*.example.app", or "http://*.app.localhost:5000" in
    # development. Empty: no hosted deploys (deploying over SSH still works).
    factory_deploy_url: str | None = None
    # Shorthand for production behind HTTPS: YMER_DEPLOY_DOMAIN=example.app means
    # https://*.example.app (the bundle's Caddy serves that wildcard too). Must differ
    # from the preview domain: deployed apps are public, previews are not.
    deploy_domain: str | None = None
    # Hosted server apps running at once on this server (static apps do not count).
    factory_deploy_max: int = Field(default=20, ge=1)
    # Limits of a hosted server app.
    factory_deploy_memory: str = "512m"
    factory_deploy_cpus: str = "0.5"
    # SSH deploys: how long one may take (building the image on the server included),
    # and whether the server may be a private, loopback or link-local address (only for
    # servers on the same network as Ymer; it lets editors reach internal machines).
    factory_deploy_timeout: int = Field(default=1200, ge=60)
    factory_deploy_ssh_allow_private: bool = False
    # A secret deploy keys were saved with before a rotation (the old
    # YMER_AI_CREDENTIAL_SECRET, or the old YMER_SECRET_KEY when that was unset). Keys are
    # read with it and saved again with the current secret (`flask deploy-rekey`).
    deploy_secret_previous: str | None = None
    # Checks (CI) on built apps: lint, tests, build and a smoke run in the sandbox after
    # every passed build. With the gate on, a release needs the checks to have passed on
    # exactly the files it ships.
    factory_ci_gate: bool = True
    # Fix builds a factory with auto-fix on may start in a row before a person steps in.
    factory_ci_max_auto_fixes: int = 3
    # Review roles (ymer/factory/review.py): after the other checks pass, a test evaluator
    # and an independent reviewer judge the build in conversations of their own, with
    # read-only tools. With this on, a release needs both to have approved the files it
    # ships; off is the rollback switch (the checks run as before).
    factory_review: bool = True
    # A catalog model id (YMER_AI_MODELS) for the roles; empty: the factory's build model.
    factory_review_model: str | None = None
    factory_review_steps: int = Field(default=16, ge=2, le=100)
    factory_review_max_tokens: int = Field(default=400_000, ge=1_000)
    # Four-eyes releases: the person who started a build cannot approve a release that
    # ships its work; another editor must. Off by default (one-person workspaces).
    factory_release_separate_approver: bool = False

    # Email (customer portal notices and private links). Ymer sends through any SMTP
    # server; the same YMER_SMTP_* settings feed the bundle's alert emails.
    #   auto  smtp when YMER_SMTP_HOST and YMER_SMTP_FROM are set, otherwise off
    #   smtp  always SMTP (refuses to start sending without host and sender)
    #   log   write each email to the log instead of sending it (development)
    #   off   send nothing; the portal works as before, links are passed by hand
    email_backend: Literal["auto", "smtp", "log", "off", "memory"] = "auto"
    # host or host:port (587 when no port is given).
    smtp_host: str | None = None
    # The sender, e.g. "Ymer <ymer@example.com>" or ymer@example.com.
    smtp_from: str | None = None
    smtp_user: str | None = None
    smtp_password: str | None = None
    # auto: TLS from the start on port 465, otherwise STARTTLS (refused without it when a
    # password is set). none sends in the clear: only for a relay on the same machine.
    smtp_security: Literal["auto", "ssl", "starttls", "none"] = "auto"
    smtp_timeout: int = Field(default=20, ge=1)
    # Where people open Ymer; links in emails start with it. Falls back to the first
    # CORS origin (the bundle sets both from the same value).
    public_url: str | None = None
    # Deliver queued email in the request that queued it, before answering (tests).
    # Otherwise a short background thread sends it, and the factory worker retries.
    email_send_inline: bool = False
    email_max_attempts: int = Field(default=6, ge=1)

    # --- Billing: customers pay through the portal (ymer.billing) --------------------
    # Which payment provider new payment requests use, unless a workspace picks another
    # configured one:
    #   auto    Stripe when its keys are set, else Paddle when its keys are set, else off
    #   stripe  Stripe Checkout and the Stripe customer portal
    #   paddle  Paddle Billing (merchant of record: Paddle collects and pays sales tax/VAT)
    #   fake    a stand-in checkout page on this server, no keys (development; refused in
    #           production)
    #   off     no payments: the team cannot ask for money through the portal
    billing_provider: Literal["auto", "stripe", "paddle", "fake", "off"] = "auto"
    # Currency new payment requests start in (ISO 4217, e.g. usd, eur, sek).
    billing_currency: str = "usd"
    # Stripe: a secret (sk_test_... or sk_live_...) or restricted (rk_...) key, and the
    # signing secret (whsec_...) of a webhook endpoint pointing at
    # <public url>/api/billing/webhooks/stripe.
    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None
    stripe_api_base: str = "https://api.stripe.com"
    # Paddle Billing: a server API key, the endpoint secret of a notification destination
    # pointing at <public url>/api/billing/webhooks/paddle, and a client-side token for
    # the checkout page (public by design). sandbox talks to sandbox-api.paddle.com.
    paddle_api_key: str | None = None
    paddle_webhook_secret: str | None = None
    paddle_client_token: str | None = None
    paddle_environment: Literal["sandbox", "production"] = "sandbox"
    paddle_api_base: str | None = None
    # Webhooks signed longer ago than this many seconds are refused (replays).
    billing_webhook_tolerance: int = Field(default=300, ge=5)
    billing_timeout: float = 20.0

    @field_validator("billing_currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        value = value.strip().lower()
        if len(value) != 3 or not value.isalpha():
            raise ValueError("YMER_BILLING_CURRENCY must be a 3-letter currency code")
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
