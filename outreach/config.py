"""Typed settings from .env. Key values stay hidden (SecretStr) everywhere."""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import yaml
from dotenv import dotenv_values
from pydantic import (BaseModel, Field, SecretStr, ValidationError, field_validator,
                      model_validator)

ROOT = Path(__file__).resolve().parent.parent

KEY_FIELDS = ("anthropic_api_key", "groq_api_key", "outscraper_api_key", "apify_token",
              "skrapp_api_key")

# Default model of every agent, per provider (each can be changed in .env).
DEFAULT_MODELS = {
    "anthropic": {"scout_model": "claude-haiku-5-5", "strategy_model": "claude-sonnet-5-5",
                  "writer_model": "claude-sonnet-5-5", "checker_model": "claude-haiku-5-5"},
    "groq": {"scout_model": "openai/gpt-oss-120b", "strategy_model": "openai/gpt-oss-120b",
             "writer_model": "openai/gpt-oss-120b", "checker_model": "openai/gpt-oss-120b"},
}


class ConfigError(Exception):
    pass


class Settings(BaseModel):
    model_config = {"extra": "ignore", "frozen": True}

    mode: Literal["dry-run", "review", "semi", "auto"] = "dry-run"
    pause: bool = False
    # REGION in .env is a comma list, e.g. "Chennai,Bengaluru". Remote companies are kept too.
    region: list[str] = ["Chennai", "Bengaluru", "Puducherry", "Coimbatore"]
    daily_new_limit: int = Field(default=5, ge=1, le=25)  # 25 a day is the hard cap

    llm_provider: Literal["anthropic", "groq", "lmstudio"] = "anthropic"
    # Per agent; empty = LLM_PROVIDER. An lmstudio agent always uses LMSTUDIO_MODEL.
    scout_provider: Literal["anthropic", "groq", "lmstudio"] | None = None
    writer_provider: Literal["anthropic", "groq", "lmstudio"] | None = None
    checker_provider: Literal["anthropic", "groq", "lmstudio"] | None = None
    lmstudio_model: str = ""   # the model id LM Studio shows, e.g. openai/gpt-oss-20b
    scout_model: str = ""      # empty = the provider's default (DEFAULT_MODELS)
    strategy_model: str = ""
    writer_model: str = ""
    checker_model: str = ""
    max_tokens_per_run: int = Field(default=100_000, ge=1_000)  # AI tokens, one command
    # The signature under every mail: the name is always there, these can be switched off.
    sign_phone: bool = True
    sign_linkedin: bool = True
    sign_github: bool = True
    skrapp_max_per_run: int = Field(default=5, ge=0, le=50)  # paid lookups, one run

    # Groq free plan limits (openai/gpt-oss-120b). Change them if your plan differs.
    groq_rpm: int = Field(default=10, ge=1)         # calls a minute
    groq_rpd: int = Field(default=100, ge=1)        # calls a day
    groq_tpm: int = Field(default=8_000, ge=1)      # tokens a minute
    groq_tpd: int = Field(default=200_000, ge=1)    # tokens a day

    anthropic_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    outscraper_api_key: SecretStr | None = None
    apify_token: SecretStr | None = None
    skrapp_api_key: SecretStr | None = None

    gmail_credentials_file: Path = ROOT / "private" / "gmail_credentials.json"
    gmail_token_file: Path = ROOT / "private" / "gmail_token.json"
    gmail_read_token_file: Path = ROOT / "private" / "gmail_read_token.json"   # gmail.readonly
    db_path: Path = ROOT / "out" / "tracker.db"
    log_path: Path = ROOT / "out" / "log.jsonl"
    # Groq usage for EVERY database in one file, so test copies and real runs share the daily limit
    usage_db_path: Path = ROOT / "out" / "llm_usage.db"

    @model_validator(mode="before")
    @classmethod
    def _default_models(cls, v):
        if isinstance(v, dict):
            v = {**v}
            main = v.get("llm_provider") or "anthropic"
            for agent in ("scout", "strategy", "writer", "checker"):
                prov = main if agent == "strategy" else (v.get(f"{agent}_provider") or main)
                if agent != "strategy":
                    v[f"{agent}_provider"] = prov
                name = f"{agent}_model"
                if prov == "lmstudio":
                    v[name] = v.get("lmstudio_model") or ""
                elif not str(v.get(name) or "").strip():
                    v[name] = DEFAULT_MODELS.get(prov, {}).get(name, "")
        return v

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

    @field_validator("gmail_credentials_file", "gmail_token_file", "gmail_read_token_file",
                     "db_path", "log_path", "usage_db_path")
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
