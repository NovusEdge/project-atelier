from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Read from the environment, then `.env`."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["dev", "demo"] = "dev"
    log_format: Literal["json", "console"] = "console"
    dbos_enabled: bool = True  # tests turn it off: they run on SQLite without workflows
    database_url: SecretStr = SecretStr(
        "postgresql+psycopg://atelier:atelier@localhost:54329/atelier"
    )
    public_base_url: str = "http://localhost:8000"
    plc_url: str = "https://plc.directory"
    # Development and tests only: lets PDSes and DID documents point at localhost over plain http.
    allow_private_network: bool = False
    mode: Literal["node", "registry"] = "node"
    # Read only with MODE=registry.
    mirror_dir: str = "/srv/mirror"
    trusted_nodes_file: str = ""  # empty: network/trusted-nodes.json in the repository
    web_dist_dir: str = ""  # the built web app a registry serves; empty serves none
    ingest_max_queued: int = 100
    runs_per_day: int = 20
    index_requests_per_minute: int = 30  # per client address, on POST /api/index
    # Tap marks a record it replays from history as not live. Rebuilding a registry from that
    # backfill would lose every run past the daily limit, so those events skip it while this is on.
    registry_rebuilding: bool = False
    tap_password: SecretStr = SecretStr("")
    tap_url: str = "http://tap:2480"  # the compose service; empty skips adding nodes to Tap

    # Node mode: the node's own AT Protocol account and the runs it can publish.
    node_did: str = ""
    node_app_password: SecretStr = SecretStr("")
    node_name: str = "Atelier node"
    node_description: str = ""
    node_operator: str = ""  # the operator's DID; empty names the node's own
    node_runs_dir: str = ""  # the folder of bundle folders this node can publish
    # Until a node can verify the publisher's own token, it attests records by these DIDs only.
    node_publishers: list[str] = []
    appview_url: str = ""
    # The web origins that may call the node: CORS (with credentials) and the owner check's
    # Origin test both use them, beside PUBLIC_BASE_URL. Never "*".
    web_origins: list[str] = []
    # Node mode: the one login every non-workspace route needs (app/owner.py). Empty password:
    # those routes answer 503 instead of opening.
    owner_user: str = "owner"
    owner_password: SecretStr = SecretStr("")

    verda_inference_base_url: str = "https://inference.verda.com/v1"
    verda_inference_key: SecretStr = SecretStr("")
    # The models a session's lead can run on, as provider:name, in the order the picker shows
    # them. One is offered only while its provider's key is set. All four drove the lead's tools
    # in a measurement on 5 December 2026.
    lead_models: str = (
        "verda:deepseek-4-1-flash-1017,verda:glm-5-4,verda:kimi-k3-1-pro,"
        "anthropic:claude-sonnet-5-5"
    )
    lead_token_limit: int = 2_000_000  # input and output, per session
    # Web calls per session: searches and new sources. Paid ones are the cache's misses; the
    # limit on all calls, cached ones included, stops a lead that repeats itself.
    lead_paid_web_calls: int = 60
    lead_web_calls: int = 240
    lead_tool_calls_per_turn: int = 40

    keenable_api_key: SecretStr = SecretStr("")

    boat_api_base: str = "https://boat.dev/api/v1"
    boat_api_key: SecretStr = SecretStr("")
    # The saved snapshot every sandbox VM starts from, and the workspace image on it. Both come
    # from infra/sandbox/snapshot.py build; without them no VM opens.
    boat_base_snapshot: str = ""
    workspace_image: str = ""
    anthropic_api_key: SecretStr = SecretStr("")
    agent_model: str = "claude-sonnet-5-5"
    agent_max_turns: int = 60
    # Input, cache writes and output that one run's agent may spend through the gateway. Cache
    # reads are left out: they cost a tenth of input and every turn re-reads the conversation.
    agent_token_limit: int = 4_000_000

    # Creates and deletes the GPU box (infra/gpu/box.py on Verda). Empty: the box is the fixed
    # one at GPU_HOST, which the API neither creates nor deletes.
    gpu_box_command: str = ""
    gpu_host: str = ""
    gpu_ssh_private_key: SecretStr = SecretStr("")
    gpu_admin_ssh_private_key: SecretStr = SecretStr("")  # root on a new box, to set it up
    gpu_idle_minutes: int = 15
    job_token_secret: SecretStr = SecretStr("")
    artifacts_dir: str = "/srv/artifacts"  # model outputs copied from the GPU box after each run

    run_cap_seconds: int = 25 * 60
    stall_seconds: int = 5 * 60
    # Web calls per run. A paid call is one the cache could not answer. The limit on all calls,
    # cached ones included, stops an agent that repeats itself.
    run_paid_web_calls: int = 30
    run_web_calls: int = 120

    @field_validator("web_origins")
    @classmethod
    def _origins_are_exact(cls, origins: list[str]) -> list[str]:
        # CORS compares these strings exactly while the owner check normalizes them, and "*" or
        # "null" with credentials would let any site read the owner's pages.
        for origin in origins:
            parts = urlsplit(origin)
            exact = f"{parts.scheme}://{parts.netloc}"
            if parts.scheme not in ("http", "https") or "@" in parts.netloc or origin != exact:
                raise ValueError(
                    f"WEB_ORIGINS entry {origin!r} must be scheme://host[:port], lower case, "
                    "with no path or trailing slash"
                )
        return origins

    @field_validator("database_url", mode="before")
    @classmethod
    def _use_installed_driver(cls, value: object) -> object:
        # Hosts inject postgres:// or postgresql://, which SQLAlchemy maps to psycopg2.
        if isinstance(value, str):
            for prefix in ("postgres://", "postgresql://"):
                if value.startswith(prefix):
                    return "postgresql+psycopg://" + value.removeprefix(prefix)
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
