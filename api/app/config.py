from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Read from the environment, then `.env`."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["dev", "demo"] = "dev"
    serve_fixtures: bool = False
    dbos_enabled: bool = True  # tests turn it off: they run on SQLite without workflows
    database_url: SecretStr = SecretStr(
        "postgresql+psycopg://atelier:atelier@localhost:54329/atelier"
    )
    public_base_url: str = "http://localhost:8000"

    verda_inference_base_url: str = "https://inference.verda.com/v1"
    verda_inference_key: SecretStr = SecretStr("")
    # Flash wrote a valid plan in about 20 s; Kimi took 42 s. Kimi stays selectable by env.
    planner_model: str = "deepseek-4-1-flash-1017"
    cheap_model: str = "deepseek-4-1-flash-1017"

    keenable_api_key: SecretStr = SecretStr("")

    boat_api_base: str = "https://boat.dev/api/v1"
    boat_api_key: SecretStr = SecretStr("")
    boat_base_snapshot: str = ""  # empty: run harness/bootstrap.sh at launch
    anthropic_api_key: SecretStr = SecretStr("")
    agent_model: str = "claude-sonnet-5-5"
    agent_max_turns: int = 60

    gpu_host: str = ""
    gpu_ssh_private_key: SecretStr = SecretStr("")
    artifacts_dir: str = "/srv/artifacts"  # model outputs copied from the GPU box after each run

    run_cap_seconds: int = 25 * 60
    stall_seconds: int = 5 * 60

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
