"""Chart PNG publishing backend (Google Cloud Storage with local fallback).

When ``config.GCS_CHART_BUCKET`` is configured, rendered chart PNGs are uploaded
to GCS so LINE Flex Message images stay readable even after Cloud Run scales to
zero or deploys a new revision. The temporary local file is removed immediately
after a successful upload to keep Cloud Run's in-memory ``/tmp`` clean.

If GCS is unconfigured (local dev / tests) or an upload fails transiently, the
chart falls back gracefully to the local ``/charts/{filename}`` endpoint.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Any

from google.cloud import storage

from app import config

log = logging.getLogger("stockv.chart_storage")

_client_lock = threading.Lock()
_gcs_client: Any = None


def _get_client() -> Any:
    """Return a cached GCS client (thread-safe lazy singleton)."""
    global _gcs_client
    if _gcs_client is None:
        with _client_lock:
            if _gcs_client is None:
                _gcs_client = storage.Client()
    return _gcs_client


def reset_client() -> None:
    """Reset the cached GCS client (used by tests)."""
    global _gcs_client
    with _client_lock:
        _gcs_client = None


def build_blob_name(filename: str, prefix: str | None = None) -> str:
    """Build the GCS object name for a chart PNG."""
    clean_prefix = (config.GCS_CHART_PREFIX if prefix is None else prefix).strip("/")
    return f"{clean_prefix}/{filename}" if clean_prefix else filename


def build_public_url(bucket_name: str, blob_name: str) -> str:
    """Return the public HTTPS URL for a GCS object."""
    return f"https://storage.googleapis.com/{bucket_name}/{blob_name}"


def publish_chart(local_path: str, filename: str, base_url: str) -> str:
    """Publish a rendered chart PNG and return its public HTTPS URL.

    Uploads to GCS when ``config.GCS_CHART_BUCKET`` is set, removing the local
    temp file on success. Falls back to ``{base_url}/charts/{filename}`` when
    GCS is disabled or if uploading fails.
    """
    bucket_name = config.GCS_CHART_BUCKET
    fallback_url = f"{base_url}/charts/{filename}"
    if not bucket_name:
        return fallback_url

    blob_name = build_blob_name(filename)
    try:
        client = _get_client()
        blob = client.bucket(bucket_name).blob(blob_name)
        blob.cache_control = config.GCS_CHART_CACHE_CONTROL
        blob.upload_from_filename(local_path, content_type="image/png", timeout=15)
    except Exception:
        log.exception("GCS chart upload failed for %s; falling back to local URL", filename)
        return fallback_url

    try:
        os.remove(local_path)
    except OSError:
        pass

    return build_public_url(bucket_name, blob_name)
