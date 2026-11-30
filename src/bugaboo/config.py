"""Runtime settings for every Bugaboo process.

Implements the "Technical architecture" layer table ("Models ... configured in .env",
"Budgets", "Sandbox") of the build plan. This is the only place configuration is read:
modules receive a ``Settings`` instance, they never touch ``os.environ`` directly.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Self
from urllib.parse import urlparse

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Mode(StrEnum):
    """``live`` calls a real LLM; ``replay`` serves recorded responses and needs no key."""

    LIVE = "live"
    REPLAY = "replay"


class TregMode(StrEnum):
    OFF = "off"  # no outbound research call, ever (the default)
    MOCK = "mock"  # recorded fixture results, no token and no network
    LIVE = "live"  # Treg's HTTP API, needs TREG_TOKEN in the api service


class DepsInstall(StrEnum):
    AUTO = "auto"
    OFF = "off"


class LargePR(StrEnum):
    FIX = "fix"  # over 400 changed lines: fix every cluster of failures, wait for approval
    REVIEW = "review"  # over 400 changed lines: review only, change nothing


class ReportFormat(StrEnum):
    HTML = "html"  # headings, tables, details and code as HTML (what forges render safely)
    MARKDOWN = "markdown"


class DeciderSwitch(StrEnum):
    """``on`` asks the local decider service for a second opinion that can only add caution."""

    ON = "on"
    OFF = "off"


class LLMProvider(StrEnum):
    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    OPENROUTER = "openrouter"


_PROVIDER_KEY_FIELD: dict[LLMProvider, str] = {
    LLMProvider.ANTHROPIC: "anthropic_api_key",
    LLMProvider.OPENAI: "openai_api_key",
    LLMProvider.OPENROUTER: "openrouter_api_key",
}


class SettingsError(RuntimeError):
    """Raised at startup when configuration is missing or invalid. Names the env keys."""


class Settings(BaseSettings):
    """All keys are documented in ``.env.example``. Field name == env var name, any case."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- LLM -------------------------------------------------------------------------------
    bb_mode: Mode = Mode.REPLAY
    llm_provider: LLMProvider = LLMProvider.ANTHROPIC
    anthropic_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    model_strong: str = "claude-opus-5-5"
    model_cheap: str = "claude-haiku-5-5"
    llm_fixtures_dir: Path = Path("traces/llm-fixtures")

    # --- Forge -----------------------------------------------------------------------------
    gitea_url: str = "http://localhost:3000"
    gitea_public_url: str = "http://localhost:3000"
    gitea_admin_user: str = "bb-admin"
    gitea_admin_password: SecretStr = SecretStr("bb-admin-local-only")
    gitea_admin_email: str = "bb-admin@bugaboo.local"
    gitea_bot_user: str = "bugaboo-bot"
    gitea_repo_owner: str = "bb-admin"
    gitea_repo_name: str = "invoicekit"
    forge_token: SecretStr | None = None
    forge_token_file: Path = Path("data/secrets/forge_token")
    permission_token_file: Path = Path("data/secrets/permission_token")
    webhook_secret: SecretStr = SecretStr("local-dev-webhook-secret-change-me")
    webhook_url: str = "http://api:8000/webhook/gitea"
    gateway_url: str = "http://localhost:8000"
    gateway_secret: SecretStr = SecretStr("local-dev-gateway-secret-change-me")
    seed_dir: Path = Path("seed")
    dependency_bots: str = "dependabot[bot],renovate[bot]"

    # --- Storage ---------------------------------------------------------------------------
    redis_url: str = "redis://localhost:16379/0"
    sqlite_path: Path = Path("data/bugaboo.sqlite")
    trace_dir: Path = Path("data/traces")
    auditor_dir: Path = Path("data/audit")
    proof_dir: Path = Path("data/proof")
    checkpoint_path: Path = Path("data/checkpoints.sqlite")
    approval_timeout_s: int = Field(default=86_400, gt=0)
    auditor_port: int = Field(default=8100, ge=1, le=65535)

    # --- Sandbox ---------------------------------------------------------------------------
    sandbox_image: str = "bugaboo-sandbox:0.1.0"
    sandbox_node_image: str = "bugaboo-sandbox-node:0.1.0"  # JavaScript and TypeScript repos
    # auto: install a Node repo's locked deps once, in a no-script container with a network
    # (the only one). off: never; Node repos then need node_modules already in the checkout.
    sandbox_deps_install: DepsInstall = DepsInstall.AUTO
    sandbox_install_memory: str = "3g"  # memory cap of the install container only
    sandbox_cpus: float = Field(default=1.0, gt=0, le=8)
    sandbox_memory: str = "1g"
    sandbox_timeout_s: int = Field(default=120, gt=0, le=1800)
    sandbox_network: str = "none"
    sandbox_docker_host: str = "tcp://docker-socket-proxy:2375"
    sandbox_user: str = "10001:10001"
    sandbox_pids_limit: int = Field(default=256, gt=0, le=4096)
    workspace_dir: Path = Path("data/workspaces")
    sandbox_volume: str = ""
    sandbox_volume_root: Path = Path("/data")

    # --- Limits ----------------------------------------------------------------------------
    budget_usd_per_run: float = Field(default=0.50, ge=0)
    budget_tokens_per_run: int = Field(default=200_000, ge=0)
    max_candidates: int = Field(default=3, ge=1, le=3)
    max_attempts: int = Field(default=4, ge=1, le=4)  # candidates: lane 0 + up to 3 lanes
    max_wall_time_s: int = Field(default=480, gt=0)
    max_diff_lines: int = Field(default=60, gt=0)
    # Pull requests over 400 changed lines (see gateway/risk.py): fix them cluster by cluster, with
    # larger budgets, and always wait for a maintainer's approval before pushing.
    large_pr_mode: LargePR = LargePR.FIX
    report_format: ReportFormat = ReportFormat.HTML  # the PR comment's format
    large_pr_diff_lines: int = Field(default=240, gt=0)
    large_pr_max_clusters: int = Field(default=8, ge=1, le=16)

    # --- Treg research tool (optional; the token lives only in the api service) -------------
    treg_mode: TregMode = TregMode.OFF
    treg_token: SecretStr | None = None
    treg_base_url: str = "https://treg.to"
    treg_search_tool: str = "treg.web.search"
    treg_max_cost_usd: float = Field(default=0.01, ge=0, le=0.25)  # per call (route-max-cost)
    treg_budget_usd_per_run: float = Field(default=0.03, ge=0, le=1.0)
    treg_max_calls_per_run: int = Field(default=2, ge=1, le=5)

    # --- Local decision layer ---------------------------------------------------------------
    decider: DeciderSwitch = DeciderSwitch.OFF
    decider_url: str = "http://decider:8090"
    decider_timeout_s: float = Field(default=4.0, gt=0, le=30)
    decisions_dir: Path = Path("data/decisions")

    # --- Ports and logging -----------------------------------------------------------------
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_url: str = "http://localhost:8000"
    monitor_port: int = 3001
    log_level: str = "INFO"
    log_json: bool = False

    @field_validator(
        "anthropic_api_key",
        "openai_api_key",
        "openrouter_api_key",
        "forge_token",
        "treg_token",
        mode="before",
    )
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        """``KEY=`` in .env means unset, never an empty secret."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return value

    @model_validator(mode="after")
    def _validate_runtime(self) -> Self:
        """Live mode needs the provider's key (replay never does); the sandbox has no network."""
        if self.bb_mode is Mode.LIVE:
            field = _PROVIDER_KEY_FIELD[self.llm_provider]
            if getattr(self, field) is None:
                raise ValueError(
                    f"{field.upper()} is required when BB_MODE=live and "
                    f"LLM_PROVIDER={self.llm_provider.value}. "
                    "Set it in .env, or use BB_MODE=replay (no key needed)."
                )
        if self.treg_mode is TregMode.LIVE and self.treg_token is None:
            raise ValueError(
                "TREG_TOKEN is required when TREG_MODE=live. Use TREG_MODE=mock (no token) or off."
            )
        host = urlparse(self.treg_base_url)
        if host.scheme != "https" or (host.hostname or "") not in {"treg.to", "www.treg.to"}:
            raise ValueError("TREG_BASE_URL must be https://treg.to: the only host Bugaboo calls.")
        if self.sandbox_network != "none":
            raise ValueError("SANDBOX_NETWORK must be 'none': the sandbox never gets a network.")
        return self


def _format_error(exc: ValidationError) -> str:
    lines = ["Invalid configuration (see .env.example):"]
    for err in exc.errors():
        key = ".".join(str(p) for p in err["loc"]).upper() or "SETTINGS"
        lines.append(f"  - {key}: {err['msg']}")
    return "\n".join(lines)


def load_settings(**overrides: object) -> Settings:
    """Build settings, turning pydantic errors into one readable message naming each key."""
    try:
        return Settings(**overrides)  # type: ignore[arg-type]
    except ValidationError as exc:
        raise SettingsError(_format_error(exc)) from exc


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings, validated once at startup."""
    return load_settings()
