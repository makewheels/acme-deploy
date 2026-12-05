from datetime import datetime
from types import SimpleNamespace

import pytest

import handler


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls):
            return cls(2025, 1, 1, 12)

    monkeypatch.setattr(handler, "datetime", SimpleNamespace(datetime=FixedDateTime))


def test_days_left_picks_latest_certificate_for_exact_domain(mocker):
    client = mocker.Mock(spec_set=["describe_certificates"])
    client.describe_certificates.return_value = [
        {"Domain": "api.example.com", "CertEndTime": "2025-01-02 12:00:00"},
        {"Domain": "example.com, api.example.com ", "CertEndTime": "2025-02-01 11:59:59"},
        {"Domain": "cdn.api.example.com", "CertEndTime": "2026-01-01 12:00:00"},
        {"Domain": "api.example.com", "CertEndTime": "invalid"},
        {"Domain": "api.example.com", "CertEndTime": "2025-01-21 12:00:00"},
    ]

    assert handler.days_left_from_tencent(client, "api.example.com") == 30
    client.describe_certificates.assert_called_once_with("api.example.com")


@pytest.mark.parametrize(
    ("certificates", "expected"),
    [
        ([], None),
        ([{"Domain": "other.example.com", "CertEndTime": "2025-02-01 12:00:00"}], None),
        ([{"Domain": "example.com"}, {"CertEndTime": "2025-02-01 12:00:00"}], None),
        ([{"Domain": "example.com", "CertEndTime": "2025-01-01 11:59:59"}], -1),
    ],
)
def test_days_left_handles_unusable_and_expired_certificates(mocker, certificates, expected):
    client = mocker.Mock(spec_set=["describe_certificates"])
    client.describe_certificates.return_value = certificates

    assert handler.days_left_from_tencent(client, "example.com") == expected


def test_days_left_returns_none_on_lookup_failure(mocker, caplog):
    client = mocker.Mock(spec_set=["describe_certificates"])
    client.describe_certificates.side_effect = RuntimeError("SSL unavailable")

    assert handler.days_left_from_tencent(client, "example.com") is None
    assert "SSL unavailable" in caplog.text
