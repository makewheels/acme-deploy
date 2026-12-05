from types import SimpleNamespace

import pytest

from renewer import deploy
from renewer.deploy import tencent_scf


@pytest.fixture
def client_factory(mocker):
    factory = mocker.patch.object(tencent_scf, "TencentClient", autospec=True)
    factory.return_value.upload_certificate.return_value = "cert-123"
    return factory


def test_deploy_uploads_and_binds_explicit_domains(client_factory, mocker):
    cfg = SimpleNamespace(
        env={
            "TENCENT_SECRET_ID": "test-id",
            "TENCENT_SECRET_KEY": "test-placeholder",
            "TENCENT_SESSION_TOKEN": "test-token",
            "TENCENT_TOKEN": "old-token",
            # example.com 只有 api.example.com 是它的子域；static.example.net 不该被绑
            "TENCENT_SCF_DOMAINS": " api.example.com, , static.example.net ",
            "SCF_DOMAINS": "old.example.com",
        }
    )
    deployer = deploy.create("tencent_scf", cfg)

    deployer.deploy("example.com", b"certificate", b"key-placeholder")

    client_factory.assert_called_once_with("test-id", "test-placeholder", token="test-token")
    assert client_factory.return_value.mock_calls == [
        mocker.call.upload_certificate("example.com", "certificate", "key-placeholder"),
        mocker.call.bind_custom_domain("api.example.com", "cert-123"),
    ]


def test_deploy_discovers_matching_domains_with_fallback_credentials(client_factory, mocker):
    cfg = SimpleNamespace(
        env={"TENCENT_CERT_SECRET_ID": "test-id", "TENCENT_CERT_SECRET_KEY": "test-placeholder"}
    )
    client = client_factory.return_value
    client.list_custom_domains.return_value = [
        {"Domain": "api.example.com"},
        {"Domain": "unrelated.example.net"},
        {"Domain": "notexample.com"},
        {"Domain": "example.com"},
    ]
    deployer = deploy.create("tencent_scf", cfg)

    deployer.deploy("example.com", b"certificate", b"key-placeholder")

    client_factory.assert_called_once_with("test-id", "test-placeholder", token=None)
    assert client.mock_calls == [
        mocker.call.upload_certificate("example.com", "certificate", "key-placeholder"),
        mocker.call.list_custom_domains(),
        mocker.call.bind_custom_domain("api.example.com", "cert-123"),
        mocker.call.bind_custom_domain("example.com", "cert-123"),
    ]


def test_deploy_uploads_without_binding_when_no_domains_match(client_factory, caplog):
    cfg = SimpleNamespace(
        env={"TENCENT_SECRET_ID": "test-id", "TENCENT_SECRET_KEY": "test-placeholder"}
    )
    client = client_factory.return_value
    client.list_custom_domains.return_value = [{"Domain": "unrelated.example.net"}]
    deployer = deploy.create("tencent_scf", cfg)

    deployer.deploy("example.com", b"certificate", b"key-placeholder")

    client.upload_certificate.assert_called_once()
    client.bind_custom_domain.assert_not_called()
    assert "没有匹配的 SCF 域名" in caplog.text


def test_bind_approved_selects_latest_issued_and_skips_already_bound(client_factory):
    cfg = SimpleNamespace(
        env={
            "TENCENT_SECRET_ID": "test-id",
            "TENCENT_SECRET_KEY": "test-placeholder",
            "SCF_DOMAINS": "api.example.com,static.example.com",
        }
    )
    client = client_factory.return_value
    client.list_custom_domains.return_value = [
        {"Domain": "api.example.com", "CertConfig": {"CertificateId": "current"}},
        {"Domain": "static.example.com", "CertConfig": {"CertificateId": "old"}},
    ]
    client.describe_certificates.return_value = [
        {"Domain": "example.com", "Status": 0, "CertificateId": "pending", "CertEndTime": "2027-03"},
        {"Domain": "example.com", "Status": 1, "CertificateId": "old", "CertEndTime": "2027-01"},
        {"Domain": "example.com", "Status": 1, "CertificateId": "current", "CertEndTime": "2027-02"},
    ]

    deploy.create("tencent_scf", cfg).bind_approved(["example.com"])

    client.describe_certificates.assert_called_once_with("example.com")
    client.bind_custom_domain.assert_called_once_with("static.example.com", "current")


def test_deployer_requires_credentials_before_creating_client(client_factory):
    with pytest.raises(SystemExit, match="missing required env: TENCENT_SECRET_ID"):
        deploy.create("tencent_scf", SimpleNamespace(env={}))

    client_factory.assert_not_called()
