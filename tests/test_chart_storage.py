"""Unit tests for app.chart_storage (GCS upload + local fallback)."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app import chart_storage, config


@pytest.fixture(autouse=True)
def _reset_gcs_client():
    chart_storage.reset_client()
    yield
    chart_storage.reset_client()


def test_build_blob_name_and_public_url(monkeypatch):
    monkeypatch.setattr(config, "GCS_CHART_PREFIX", "charts")
    assert chart_storage.build_blob_name("abc.png") == "charts/abc.png"
    assert chart_storage.build_blob_name("abc.png", prefix="/custom/dir/") == "custom/dir/abc.png"
    assert chart_storage.build_blob_name("abc.png", prefix="") == "abc.png"
    assert (
        chart_storage.build_public_url("stockv-linebot-charts", "charts/abc.png")
        == "https://storage.googleapis.com/stockv-linebot-charts/charts/abc.png"
    )


def test_publish_chart_local_fallback_when_bucket_unset(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GCS_CHART_BUCKET", "")
    png = tmp_path / "abc.png"
    png.write_bytes(b"\x89PNG")

    url = chart_storage.publish_chart(str(png), "abc.png", "https://stockv.example.com")
    assert url == "https://stockv.example.com/charts/abc.png"
    assert png.exists()


def test_publish_chart_uploads_to_gcs_and_removes_local_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GCS_CHART_BUCKET", "stockv-linebot-charts")
    monkeypatch.setattr(config, "GCS_CHART_PREFIX", "charts")
    monkeypatch.setattr(config, "GCS_CHART_CACHE_CONTROL", "public, max-age=604800")

    blob_mock = MagicMock()
    bucket_mock = MagicMock()
    bucket_mock.blob.return_value = blob_mock
    client_mock = MagicMock()
    client_mock.bucket.return_value = bucket_mock
    client_ctor = MagicMock(return_value=client_mock)
    monkeypatch.setattr(chart_storage.storage, "Client", client_ctor)

    png1 = tmp_path / "one.png"
    png1.write_bytes(b"\x89PNG1")
    url1 = chart_storage.publish_chart(str(png1), "one.png", "https://stockv.example.com")

    assert url1 == "https://storage.googleapis.com/stockv-linebot-charts/charts/one.png"
    assert not png1.exists()
    client_mock.bucket.assert_called_once_with("stockv-linebot-charts")
    bucket_mock.blob.assert_called_once_with("charts/one.png")
    assert blob_mock.cache_control == "public, max-age=604800"
    blob_mock.upload_from_filename.assert_called_once_with(
        str(png1), content_type="image/png", timeout=15
    )

    # Second upload reuses cached singleton client; missing local file on os.remove is tolerated
    png2 = tmp_path / "two.png"
    url2 = chart_storage.publish_chart(str(png2), "two.png", "https://stockv.example.com")
    assert url2 == "https://storage.googleapis.com/stockv-linebot-charts/charts/two.png"
    assert client_ctor.call_count == 1


def test_publish_chart_falls_back_to_local_on_gcs_error(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GCS_CHART_BUCKET", "stockv-linebot-charts")
    monkeypatch.setattr(config, "GCS_CHART_PREFIX", "")

    blob_mock = MagicMock()
    blob_mock.upload_from_filename.side_effect = RuntimeError("network timeout")
    bucket_mock = MagicMock()
    bucket_mock.blob.return_value = blob_mock
    client_mock = MagicMock()
    client_mock.bucket.return_value = bucket_mock
    monkeypatch.setattr(chart_storage.storage, "Client", MagicMock(return_value=client_mock))

    png = tmp_path / "fail.png"
    png.write_bytes(b"\x89PNG")

    url = chart_storage.publish_chart(str(png), "fail.png", "https://stockv.example.com")
    assert url == "https://stockv.example.com/charts/fail.png"
    # Local file must stay intact so /charts/fail.png can still serve it
    assert png.exists()
