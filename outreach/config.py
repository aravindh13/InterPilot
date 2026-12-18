"""Typed settings from .env. Key values stay hidden (SecretStr) everywhere."""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, Field, SecretStr, ValidationError, field_validator

ROOT = Path(__file__).resolve().parent.parent

KEY_FIELDS = ("anthropic_api_key", "outscraper_api_key", "apify_token", "skrapp_api_key")


class ConfigError(Exception):
    pass


class Settings(BaseModel):
    model_config = {"extra": "ignore", "frozen": True}

    mode: Literal["dry-run", "review", "semi", "auto"] = "dry-run"
    pause: bool = False
    # REGION in .env is a comma list, e.g. "Chennai,Bengaluru". Remote companies are kept too.
    region: list[str] = ["Chennai", "Bengaluru", "Puducherry", "Coimbatore"]
    daily_new_limit: int = Field(default=5, ge=1, le=25)  # 25 a day is the hard cap

    scout_model: str = "claude-haiku-5-5"
    strategy_model: str = "claude-sonnet-5-5"
    max_tokens_per_run: int = Field(default=100_000, ge=1_000)  # AI tokens, one command

    anthropic_api_key: SecretStr | None = None
    outscraper_api_key: SecretStr | None = None
    apify_token: SecretStr | None = None
    skrapp_api_key: SecretStr | None = None

    gmail_credentials_file: Path = ROOT / "private" / "gmail_credentials.json"
    gmail_token_file: Path = ROOT / "private" / "gmail_token.json"
    db_path: Path = ROOT / "out" / "tracker.db"
    log_path: Path = ROOT / "out" / "log.jsonl"

    @field_validator(*KEY_FIELDS, mode="before")
    @classmethod
    def _empty_is_none(cls, v):
        return None if v is None or str(v).strip() == "" else v

    @field_validator("region", mode="before")
    @classmethod
    def _comma_list(cls, v):
        if isinstance(v, str):
            v = [part.strip() for part in v.split(",")]
        v = [part for part in v if part]
        if not v:
            raise ValueError("REGION needs at least one city")
        return v

    @field_validator("gmail_credentials_file", "gmail_token_file", "db_path", "log_path")
    @classmethod
    def _from_root(cls, v: Path) -> Path:
        # A relative path in .env starts from the project folder, not the current folder.
        return v if v.is_absolute() else ROOT / v


def load_settings(env_file: Path | None = ROOT / ".env",
                  environ: Mapping[str, str] | None = None) -> Settings:
    """Read .env, then real environment variables (they win). os.environ is not changed."""
    environ = os.environ if environ is None else environ
    raw = dict(dotenv_values(env_file)) if env_file and Path(env_file).exists() else {}
    names = {name.upper() for name in Settings.model_fields}
    raw.update({k: v for k, v in environ.items() if k.upper() in names})
    # An empty value means "not set": missing or empty MODE = dry-run, empty key = None.
    values = {k.lower(): v for k, v in raw.items()
              if k.upper() in names and v is not None and str(v).strip() != ""}
    try:
        return Settings(**values)
    except ValidationError as e:
        # include_input=False: a bad value (maybe a key) is never echoed back
        lines = [f"{'.'.join(map(str, err['loc'])).upper()}: {err['msg']}"
                 for err in e.errors(include_input=False, include_url=False)]
        raise ConfigError("Bad setting in .env:\n  " + "\n  ".join(lines)) from None


def load_profile(path: Path = ROOT / "private" / "profile.yaml") -> dict:
    """The only source of facts about Aravind."""
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}
