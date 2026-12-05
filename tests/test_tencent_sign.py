import pytest

from renewer import tencent


@pytest.fixture
def post(mocker):
    mocker.patch.object(tencent.time, "time", return_value=1704067200)
    return mocker.patch.object(tencent.requests, "post", autospec=True)


def test_call_signs_the_exact_utf8_request(post):
    response = {"CertificateId": "cert-123"}
    post.return_value.json.return_value = {"Response": response}
    client = tencent.TencentClient("test-id", "", token="test-token", region="ap-beijing")

    result = client.call("ssl", "UploadCertificate", {"Alias": "证书"}, region="ap-guangzhou")

    assert result == response
    post.assert_called_once_with(
        "https://ssl.tencentcloudapi.com/",
        headers={
            "Authorization": (
                "TC3-HMAC-SHA256 Credential=test-id/2024-01-01/ssl/tc3_request, "
                "SignedHeaders=content-type;host;x-tc-action, "
                "Signature=4a668704cccb2262d6d730e00fb391e3cb477506659bdd8ef923e9303543339a"
            ),
            "Content-Type": "application/json; charset=utf-8",
            "Host": "ssl.tencentcloudapi.com",
            "X-TC-Action": "UploadCertificate",
            "X-TC-Region": "ap-guangzhou",
            "X-TC-Timestamp": "1704067200",
            "X-TC-Token": "test-token",
            "X-TC-Version": "2019-12-05",
        },
        data='{"Alias":"证书"}'.encode(),
        timeout=30,
    )


@pytest.mark.parametrize(
    ("region_override", "expected_region"),
    [(None, "ap-beijing"), ("", None)],
)
def test_call_uses_default_region_unless_overridden(post, region_override, expected_region):
    post.return_value.json.return_value = {"Response": {}}
    client = tencent.TencentClient("test-id", "", region="ap-beijing")

    client.call("scf", "ListCustomDomains", {}, region=region_override)

    assert post.call_args.args == ("https://scf.tencentcloudapi.com/",)
    headers = post.call_args.kwargs["headers"]
    assert headers["X-TC-Version"] == "2018-04-16"
    assert headers.get("X-TC-Region") == expected_region
    assert "X-TC-Token" not in headers


def test_call_raises_for_tencent_api_error(post):
    post.return_value.json.return_value = {
        "Response": {"Error": {"Code": "AuthFailure", "Message": "Invalid credential"}}
    }

    with pytest.raises(
        RuntimeError, match=r"ssl\.DescribeCertificates failed: AuthFailure Invalid credential"
    ):
        tencent.TencentClient("test-id", "").describe_certificates("example.com")

    assert post.call_args.kwargs["data"] == b'{"SearchKey":"example.com"}'


def test_scf_binding_sends_beijing_region_and_certificate_config(post):
    post.return_value.json.return_value = {"Response": {"RequestId": "request-id"}}
    client = tencent.TencentClient("test-id", "", token="test-token")

    client.bind_custom_domain("example.com", "cert-123")

    assert post.call_args.args == ("https://scf.tencentcloudapi.com/",)
    headers = post.call_args.kwargs["headers"]
    assert headers["X-TC-Action"] == "UpdateCustomDomain"
    assert headers["X-TC-Version"] == "2018-04-16"
    assert headers["X-TC-Region"] == "ap-beijing"
    assert headers["X-TC-Token"] == "test-token"
    assert post.call_args.kwargs["data"] == (
        b'{"Domain":"example.com","CertConfig":{"CertificateId":"cert-123"}}'
    )


def test_ssl_helpers_omit_region_even_with_scf_default(post):
    post.return_value.json.return_value = {"Response": {"CertificateId": "cert-123"}}
    client = tencent.TencentClient("test-id", "", region="ap-beijing")

    client.upload_certificate("example.com", "certificate", "test-placeholder")
    client.describe_certificates("example.com")

    assert all("X-TC-Region" not in request.kwargs["headers"] for request in post.call_args_list)


def test_scf_domain_discovery_paginates(post):
    post.return_value.json.side_effect = [
        {"Response": {"Total": 2, "Domains": [{"Domain": "one.example.com"}]}},
        {"Response": {"Total": 2, "Domains": [{"Domain": "two.example.com"}]}},
    ]

    domains = tencent.TencentClient("test-id", "").list_custom_domains()

    assert domains == [{"Domain": "one.example.com"}, {"Domain": "two.example.com"}]
    assert [request.kwargs["data"] for request in post.call_args_list] == [
        b'{"Offset":0}', b'{"Offset":1}'
    ]
    assert all(
        request.kwargs["headers"]["X-TC-Region"] == "ap-beijing"
        for request in post.call_args_list
    )
