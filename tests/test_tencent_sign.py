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
    assert headers["X-TC-Version"] == "2019-03-15"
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
