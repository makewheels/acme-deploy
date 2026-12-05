import json
from types import SimpleNamespace

import pytest

from renewer import deploy
from renewer.deploy import tencent_scf


@pytest.fixture
def client_factory(mocker):
    factory = mocker.patch.object(tencent_scf, "TencentClient", autospec=True)
    factory.return_value.upload_certificate.return_value = "cert-123"
    return factory


@pytest.fixture
def tccli(monkeypatch, mocker):
    cli = mocker.Mock(return_value={})
    monkeypatch.setattr(tencent_scf, "_tccli", cli)
    return cli


def test_deploy_uploads_and_binds_explicit_domains(client_factory, tccli, monkeypatch, mocker):
    placeholder = "test-placeholder"
    cfg = SimpleNamespace(
        env={
            "TENCENT_SECRET_ID": "test-id",
            "TENCENT_SECRET_KEY": placeholder,
            "TENCENT_TOKEN": "test-token",
            "SCF_DOMAINS": " api.example.com, , static.example.net ",
        }
    )

    deployer = deploy.create("tencent_scf", cfg)
    cert_status = mocker.Mock(return_value="OK")
    monkeypatch.setattr(deployer, "cert_status", cert_status)

    deployer.deploy("example.com", b"certificate", b"key-placeholder")

    client_factory.assert_called_once_with("test-id", placeholder, token="test-token")
    assert client_factory.return_value.mock_calls == [
        mocker.call.upload_certificate("example.com", "certificate", "key-placeholder"),
    ]
    cert_status.assert_called_once_with("example.com", "cert-123")
    cert_config = json.dumps({"CertificateId": "cert-123"})
    assert tccli.call_args_list == [
        mocker.call(
            "scf", "UpdateCustomDomain", "--Domain", "api.example.com", "--CertConfig", cert_config
        ),
        mocker.call(
            "scf", "UpdateCustomDomain", "--Domain", "static.example.net", "--CertConfig", cert_config
        ),
    ]


def test_deploy_discovers_matching_domains_with_fallback_credentials(
    client_factory, tccli, monkeypatch, mocker
):
    placeholder = "test-placeholder"
    cfg = SimpleNamespace(
        env={"TENCENT_CERT_SECRET_ID": "test-id", "TENCENT_CERT_SECRET_KEY": placeholder}
    )
    client = client_factory.return_value
    client.list_custom_domains.return_value = [
        {"Domain": "api.example.com"},
        {"Domain": "unrelated.example.net"},
        {"Domain": "example.com"},
    ]

    deployer = deploy.create("tencent_scf", cfg)
    cert_status = mocker.Mock(return_value="SUCCESS")
    monkeypatch.setattr(deployer, "cert_status", cert_status)

    deployer.deploy("example.com", b"certificate", b"key-placeholder")

    client_factory.assert_called_once_with("test-id", placeholder, token=None)
    assert client.mock_calls == [
        mocker.call.upload_certificate("example.com", "certificate", "key-placeholder"),
        mocker.call.list_custom_domains(),
    ]
    cert_status.assert_called_once_with("example.com", "cert-123")
    cert_config = json.dumps({"CertificateId": "cert-123"})
    assert tccli.call_args_list == [
        mocker.call(
            "scf", "UpdateCustomDomain", "--Domain", "api.example.com", "--CertConfig", cert_config
        ),
        mocker.call(
            "scf", "UpdateCustomDomain", "--Domain", "example.com", "--CertConfig", cert_config
        ),
    ]


@pytest.mark.parametrize(
    ("discovered_domain", "expected_warning"),
    [
        ("unrelated.example.net", "没有匹配的 SCF 域名"),
        ("api.example.com", "证书 cert-123 仍在审核（REVIEWING）"),
    ],
)
def test_deploy_uploads_without_binding(
    client_factory, tccli, monkeypatch, mocker, caplog, discovered_domain, expected_warning
):
    cfg = SimpleNamespace(
        env={"TENCENT_SECRET_ID": "test-id", "TENCENT_SECRET_KEY": "test-placeholder"}
    )
    client = client_factory.return_value
    client.list_custom_domains.return_value = [{"Domain": discovered_domain}]
    deployer = deploy.create("tencent_scf", cfg)
    cert_status = mocker.Mock(return_value="REVIEWING")
    monkeypatch.setattr(deployer, "cert_status", cert_status)

    deployer.deploy("example.com", b"certificate", b"key-placeholder")

    assert client.mock_calls == [
        mocker.call.upload_certificate("example.com", "certificate", "key-placeholder"),
        mocker.call.list_custom_domains(),
    ]
    if discovered_domain == "api.example.com":
        cert_status.assert_called_once_with("example.com", "cert-123")
    else:
        cert_status.assert_not_called()
    tccli.assert_not_called()
    assert expected_warning in caplog.text


def test_deployer_requires_credentials_before_creating_client(client_factory):
    with pytest.raises(SystemExit, match="missing required env: TENCENT_SECRET_ID"):
        deploy.create("tencent_scf", SimpleNamespace(env={}))

    client_factory.assert_not_called()
