"""Lia's settings: variables ``LIA_*`` and Docker secrets (``/run/secrets/lia_*``)."""

from pathlib import Path

from pydantic import AnyHttpUrl, Field, SecretStr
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
    tempo_url: AnyHttpUrl = AnyHttpUrl("http://api:8000")
    """Tempo's API; Lia uses its MCP server (``/mcp``)."""
    tempo_token: SecretStr
    """Lia's token at Tempo (secret ``lia_tempo_token``, Tempo's ``tempo_lia_token``)."""
    tempo_timeout_seconds: float = 120.0
    """One call to Tempo; a change re-plans (up to 20 s), a published re-plan at the end too."""
    data_dir: Path = Path("/data")
    """Lia's SQLite database (history of the conversations, model chosen): a volume."""

    llm_model: str = Field(default="gemini-3.5-flash-lite", pattern=r"^[a-z0-9][a-z0-9.-]{2,60}$")
    """Gemini model available in the project, until one is chosen in Home Assistant."""
    vertex_project_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
    vertex_region: str = Field(default="global", pattern=r"^[a-z0-9-]{2,40}$")
    vertex_credentials_file: Path = DOCKER_SECRETS_DIR / "lia_gcp_credentials"
    """Service-account JSON key (never in the image or the repository)."""
