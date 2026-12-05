from types import SimpleNamespace

import pytest

from handler import apex_of, sweep_stale_txt


@pytest.fixture
def dns(mocker):
    return mocker.Mock(spec_set=["find_txt", "delete_txt"])


def test_sweep_deletes_stale_txt_records_and_continues_after_failure(dns, mocker, caplog):
    dns.find_txt.return_value = [{"RecordId": "stale-1"}, {"RecordId": "stale-2"}]
    dns.delete_txt.side_effect = [RuntimeError("delete failed"), None]

    sweep_stale_txt(dns, "example.com", "_acme-challenge.api")

    assert dns.mock_calls == [
        mocker.call.find_txt("example.com", "_acme-challenge.api"),
        mocker.call.delete_txt("stale-1"),
        mocker.call.delete_txt("stale-2"),
    ]
    assert "delete failed" in caplog.text


def test_sweep_skips_deletion_if_no_records_exist(dns):
    dns.find_txt.return_value = []

    sweep_stale_txt(dns, "example.com", "_acme-challenge")

    dns.find_txt.assert_called_once_with("example.com", "_acme-challenge")
    dns.delete_txt.assert_not_called()


def test_sweep_skips_deletion_if_lookup_fails(dns, caplog):
    dns.find_txt.side_effect = RuntimeError("lookup failed")

    sweep_stale_txt(dns, "example.com", "_acme-challenge")

    dns.delete_txt.assert_not_called()
    assert "lookup failed" in caplog.text


@pytest.mark.parametrize(
    ("env", "domain", "expected"),
    [
        ({"DNS_APEX": " example.co.uk "}, "api.example.co.uk", "example.co.uk"),
        ({}, "api.example.com", "example.com"),
        ({"DNS_APEX": ""}, "example.com", "example.com"),
        ({}, "localhost", "localhost"),
    ],
)
def test_apex_of_uses_configured_apex_or_falls_back_to_domain(env, domain, expected):
    assert apex_of(SimpleNamespace(env=env), domain) == expected
