import pytest

import handler


def test_scf_handler_uses_environment_without_loading_dotenv(monkeypatch, mocker, caplog):
    monkeypatch.delenv("CERT_DOMAIN", raising=False)
    monkeypatch.delenv("CERT_DOMAINS", raising=False)
    dotenv = mocker.patch.object(handler, "load_dotenv")

    with pytest.raises(RuntimeError, match="missing required env: CERT_DOMAINS"):
        handler.handler({"Type": "Timer"}, None)

    dotenv.assert_not_called()
    assert "missing required env: CERT_DOMAINS" in caplog.text


def test_scf_handler_propagates_binding_failure(monkeypatch, mocker):
    monkeypatch.setenv("CERT_DOMAINS", "api.example.com")
    monkeypatch.setenv("LE_EMAIL", "ops@example.com")
    monkeypatch.setenv("ALIYUN_DNS_AK_ID", "test-id")
    monkeypatch.setenv("ALIYUN_DNS_AK_SECRET", "test-placeholder")
    monkeypatch.setenv("TENCENT_SECRET_ID", "test-id")
    monkeypatch.setenv("TENCENT_SECRET_KEY", "test-placeholder")
    monkeypatch.setenv("ACME_ACCOUNT_KEY", "test-account-key")
    monkeypatch.setenv("LE_STAGING", "0")
    monkeypatch.setenv("RENEW_BEFORE_DAYS", "30")
    mocker.patch.object(handler.dns_providers, "create")
    target = mocker.patch.object(handler.deployers, "create").return_value
    mocker.patch.object(handler, "TencentClient")
    mocker.patch.object(handler, "days_left_from_tencent", return_value=60)
    mocker.patch.object(handler.notify, "send")
    target.bind_approved.side_effect = RuntimeError("UpdateCustomDomain denied")

    with pytest.raises(RuntimeError, match="UpdateCustomDomain denied"):
        handler.handler({"Type": "Timer"}, None)

    target.bind_approved.assert_called_once_with(["api.example.com"])
