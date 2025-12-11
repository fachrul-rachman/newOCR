from __future__ import annotations

import time
from pathlib import Path
from typing import Iterable, Optional

from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.ai.documentintelligence.models import AnalyzeResult
from azure.core.credentials import AzureKeyCredential
from azure.core.exceptions import HttpResponseError

from .config import Settings
from .errors import AzureError


class AzureLayoutClient:
    """Thin wrapper around Azure Document Intelligence prebuilt-layout model."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = DocumentIntelligenceClient(
            endpoint=settings.azure_endpoint,
            credential=AzureKeyCredential(settings.azure_api_key),
            api_version=settings.azure_api_version,
            polling_interval=settings.poll_interval_seconds,
        )

    def analyze_layout(
        self,
        pdf_path: Path,
        *,
        locale: Optional[str] = None,
        max_retries: int = 3,
        retry_backoff_seconds: Iterable[float] | None = None,
    ) -> AnalyzeResult:
        """
        Call Azure prebuilt-layout with basic retry handling.
        """
        if retry_backoff_seconds is None:
            retry_backoff_seconds = (1.0, 2.0, 4.0)

        last_error: Exception | None = None

        for attempt, backoff in zip(range(max_retries), retry_backoff_seconds):
            try:
                with pdf_path.open("rb") as f:
                    poller = self._client.begin_analyze_document(
                        model_id="prebuilt-layout",
                        body=f,
                        locale=locale,
                    )
                    return poller.result(timeout=self._settings.timeout_seconds)
            except HttpResponseError as exc:
                # Retry on typical transient HTTP issues.
                if exc.status_code in (408, 429, 500, 502, 503, 504) and attempt < max_retries - 1:
                    last_error = exc
                    time.sleep(backoff)
                    continue
                raise AzureError(f"Azure Document Intelligence error: {exc}") from exc
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt < max_retries - 1:
                    time.sleep(backoff)
                    continue
                raise AzureError(f"Azure Document Intelligence call failed: {exc}") from exc

        raise AzureError(f"Azure Document Intelligence call failed after {max_retries} attempts: {last_error}")

