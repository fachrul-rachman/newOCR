from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

try:  # Best-effort .env support; does nothing if library is missing.
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # pragma: no cover - purely defensive
    pass


@dataclass(slots=True)
class Settings:
    azure_endpoint: str
    azure_api_key: str
    azure_api_version: str
    default_language: str

    ghostscript_bin: Optional[str]

    max_file_mb: int
    chunk_page_limit: int
    timeout_seconds: int
    poll_interval_seconds: int


class ConfigurationError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def _get_env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except ValueError as exc:  # pragma: no cover - defensive
        raise ConfigurationError(f"Environment variable {name} must be an integer") from exc


def load_settings() -> Settings:
    endpoint = os.getenv("AZURE_ENDPOINT", "").strip()
    api_key = os.getenv("AZURE_API_KEY", "").strip()
    api_version = os.getenv("AZURE_API_VERSION", "2024-11-30").strip()
    default_language = os.getenv("DEFAULT_LANGUAGE", "id-ID").strip() or "id-ID"

    # These are required for actual Azure calls, but we allow them to be empty
    # so that services can instantiate the agent and fail later with a clear error.
    if not endpoint:
        raise ConfigurationError("AZURE_ENDPOINT is required")
    if not api_key:
        raise ConfigurationError("AZURE_API_KEY is required")

    ghostscript_bin = os.getenv("GHOSTSCRIPT_BIN")
    if ghostscript_bin is not None:
        ghostscript_bin = ghostscript_bin.strip() or None

    max_file_mb = _get_env_int("MAX_FILE_MB", 4)
    chunk_page_limit = _get_env_int("CHUNK_PAGE_LIMIT", 2)
    timeout_seconds = _get_env_int("TIMEOUT_SECONDS", 120)
    poll_interval_seconds = _get_env_int("POLL_INTERVAL_SECONDS", 1)

    if chunk_page_limit <= 0:
        raise ConfigurationError("CHUNK_PAGE_LIMIT must be > 0")

    return Settings(
        azure_endpoint=endpoint,
        azure_api_key=api_key,
        azure_api_version=api_version,
        default_language=default_language,
        ghostscript_bin=ghostscript_bin,
        max_file_mb=max_file_mb,
        chunk_page_limit=chunk_page_limit,
        timeout_seconds=timeout_seconds,
        poll_interval_seconds=poll_interval_seconds,
    )
