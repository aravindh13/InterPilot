"""Typed settings from .env. Key values stay hidden (SecretStr) everywhere."""

import os
import re
from collections.abc import Mapping
from datetime import time, tzinfo
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from dotenv import dotenv_values
from pydantic import (BaseModel, Field, SecretStr, ValidationError, field_validator,
                      model_validator)

ROOT = Path(__file__).resolve().parent.parent
SEND_LIMITS = (time(9, 0), time(18, 0))     # the sending window must be inside this (local time)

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


NOT_UTF8 = ("{} has letters saved in an old Windows encoding: open it in Notepad, choose File, "
            "Save as, Encoding UTF-8")


class _Zone(tzinfo):
    """The user's time zone (TIME_ZONE, India by default). load_settings sets it, so one object
    is right everywhere and a new zone counts at once, without a restart."""
    zone = ZoneInfo("Asia/Kolkata")

    def utcoffset(self, dt): return self.zone.utcoffset(dt)
    def dst(self, dt): return self.zone.dst(dt)
    def tzname(self, dt): return self.zone.tzname(dt)

    def fromutc(self, dt):
        return self.zone.fromutc(dt.replace(tzinfo=self.zone)).replace(tzinfo=self)


LOCAL = _Zone()


class Settings(BaseModel):
    model_config = {"extra": "ignore", "frozen": True}

    mode: Literal["dry-run", "review", "semi", "auto"] = "dry-run"
    pause: bool = False
    # REGION in .env is a comma list, e.g. "Chennai,Bengaluru".
    region: list[str] = []      # empty: clean stops and says so
    remote: bool = True         # keep remote companies outside those cities too
    daily_new_limit: int = Field(default=5, ge=1, le=25)  # 25 a day is the hard cap
    time_zone: str = "Asia/Kolkata"     # sending window, dates and follow-ups use it (LOCAL)
    send_start: time = time(9, 30)      # time in that zone, Monday to Friday, inside SEND_LIMITS
    send_end: time = time(11, 30)
    follow_ups: bool = True
    auto_send: bool = False     # may the Windows task send? Set by the Auto-send switch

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
    sign_portfolio: bool = True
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

    @field_validator("time_zone")
    @classmethod
    def _known_zone(cls, v):
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ValueError("write a time zone like Asia/Kolkata or Europe/Berlin") from None
        return v

    @field_validator("send_start", "send_end", mode="before")
    @classmethod
    def _clock(cls, v):
        if isinstance(v, str):
            m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", v)
            if not m or int(m[1]) > 23 or int(m[2]) > 59:
                raise ValueError("write a time like 09:30")
            v = time(int(m[1]), int(m[2]))
        return v

    @model_validator(mode="after")
    def _window(self):
        lo, hi = SEND_LIMITS
        if not lo <= self.send_start < self.send_end <= hi:
            raise ValueError(f"the sending window must start before it ends, inside "
                             f"{lo:%H:%M}-{hi:%H:%M}")
        return self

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
    try:
        raw = dict(dotenv_values(env_file)) if env_file and Path(env_file).exists() else {}
    except UnicodeDecodeError:
        raise ConfigError("Bad setting in .env:\n  " + NOT_UTF8.format(".env")) from None
    names = {name.upper() for name in Settings.model_fields}
    raw.update({k: v for k, v in environ.items() if k.upper() in names})
    # An empty value means "not set": missing or empty MODE = dry-run, empty key = None.
    values = {k.lower(): v for k, v in raw.items()
              if k.upper() in names and v is not None and str(v).strip() != ""}
    try:
        settings = Settings(**values)
    except ValidationError as e:
        # include_input=False: a bad value (maybe a key) is never echoed back
        lines = [f"{'.'.join(map(str, err['loc'])).upper()}: {err['msg']}"
                 for err in e.errors(include_input=False, include_url=False)]
        raise ConfigError("Bad setting in .env:\n  " + "\n  ".join(lines)) from None
    LOCAL.zone = ZoneInfo(settings.time_zone)
    return settings


def load_profile(path: Path = ROOT / "private" / "profile.yaml") -> dict:
    """The only source of facts about the user."""
    with open(path, encoding="utf-8") as f:
        try:
            return yaml.safe_load(f) or {}
        except UnicodeDecodeError:      # a YAMLError, because every caller handles that one
            raise yaml.YAMLError(NOT_UTF8.format(Path(path).name)) from None
