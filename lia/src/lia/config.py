"""Lia's settings: variables ``LIA_*`` and Docker secrets (``/run/secrets/lia_*``)."""

from pathlib import Path
from typing import Self

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DOCKER_SECRETS_DIR = Path("/run/secrets")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="LIA_",
        extra="ignore",
        hide_input_in_errors=True,
        secrets_dir=DOCKER_SECRETS_DIR if DOCKER_SECRETS_DIR.is_dir() else None,
    )

    ha_token: SecretStr
    """Token of Home Assistant (secret ``lia_ha_token``): the conversation and the model."""
    servers: dict[str, AnyHttpUrl]
    """The MCP servers Lia uses, by name (``LIA_SERVERS``, JSON: ``{"name": "http://.../mcp"}``).
    One for now: it leads the turn (its instructions, tools and turn protocol)."""
    server_tokens: dict[str, SecretStr] = {}
    """Lia's token at each server: the secret ``lia_<name>_token`` (read when not given)."""
    call_timeout_seconds: float = 120.0
    """One call to a server (a call may compute for a while, such as a re-plan)."""
    data_dir: Path = Path("/data")
    """Lia's SQLite database (history of the conversations, model chosen): a volume."""

    llm_model: str = Field(default="gemini-3.5-flash-lite", pattern=r"^[a-z0-9][a-z0-9.-]{2,60}$")
    """Gemini model available in the project, until one is chosen in Home Assistant."""
    vertex_project_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
    vertex_region: str = Field(default="global", pattern=r"^[a-z0-9-]{2,40}$")
    vertex_credentials_file: Path = DOCKER_SECRETS_DIR / "lia_gcp_credentials"
    """Service-account JSON key (never in the image or the repository)."""

    @model_validator(mode="after")
    def _one_server_with_its_token(self) -> Self:
        if len(self.servers) != 1:
            raise ValueError("LIA_SERVERS: exactly one MCP server for now (it leads the turn)")
        for name in self.servers:
            if not name.isidentifier() or not name.islower():
                raise ValueError(f"LIA_SERVERS: invalid server name {name!r}")
            secret = DOCKER_SECRETS_DIR / f"lia_{name}_token"
            if name not in self.server_tokens and secret.is_file():
                self.server_tokens[name] = SecretStr(secret.read_text(encoding="utf-8").strip())
            if name not in self.server_tokens:
                raise ValueError(f"missing token of server {name!r} (secret lia_{name}_token)")
        return self
