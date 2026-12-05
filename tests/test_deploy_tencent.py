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
    placeholder = "test-placeholder"
    cfg = SimpleNamespace(
        env={
            "TENCENT_SECRET_ID": "test-id",
            "TENCENT_SECRET_KEY": placeholder,
            "TENCENT_TOKEN": "test-token",
            "SCF_DOMAINS": " api.example.com, , static.example.net ",
        }
    )

    deploy.create("tencent_scf", cfg).deploy("example.com", b"certificate", b"key-placeholder")

    client_factory.assert_called_once_with("test-id", placeholder, token="test-token")
    assert client_factory.return_value.mock_calls == [
        mocker.call.upload_certificate("example.com", "certificate", "key-placeholder"),
        mocker.call.bind_custom_domain("api.example.com", "cert-123"),
        mocker.call.bind_custom_domain("static.example.net", "cert-123"),
    ]


def test_deploy_discovers_matching_domains_with_fallback_credentials(client_factory, mocker):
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

    deploy.create("tencent_scf", cfg).deploy("example.com", b"certificate", b"key-placeholder")

    client_factory.assert_called_once_with("test-id", placeholder, token=None)
    assert client.mock_calls == [
        mocker.call.upload_certificate("example.com", "certificate", "key-placeholder"),
        mocker.call.list_custom_domains(),
        mocker.call.bind_custom_domain("api.example.com", "cert-123"),
        mocker.call.bind_custom_domain("example.com", "cert-123"),
    ]


def test_deploy_uploads_without_binding_when_no_domain_matches(client_factory, caplog):
    cfg = SimpleNamespace(
        env={"TENCENT_SECRET_ID": "test-id", "TENCENT_SECRET_KEY": "test-placeholder"}
    )
    client = client_factory.return_value
    client.list_custom_domains.return_value = [{"Domain": "unrelated.example.net"}]

    deploy.create("tencent_scf", cfg).deploy("example.com", b"certificate", b"key-placeholder")

    client.upload_certificate.assert_called_once_with("example.com", "certificate", "key-placeholder")
    client.list_custom_domains.assert_called_once_with()
    client.bind_custom_domain.assert_not_called()
    assert "no SCF custom domain matched example.com" in caplog.text


def test_deployer_requires_credentials_before_creating_client(client_factory):
    with pytest.raises(SystemExit, match="missing required env: TENCENT_SECRET_ID"):
        deploy.create("tencent_scf", SimpleNamespace(env={}))

    client_factory.assert_not_called()
