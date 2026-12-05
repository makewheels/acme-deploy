"""腾讯云 API 最小客户端（TC3-HMAC-SHA256 签名）。

用于腾讯云 SSL 证书管理、SCF 自定义域名绑定和函数部署。
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import time

import requests

SCF_REGION = "ap-beijing"
HOSTS = {
    "ssl": ("ssl.tencentcloudapi.com", "2019-12-05"),
    "scf": ("scf.tencentcloudapi.com", "2018-04-16"),
}


class TencentAPIError(RuntimeError):
    def __init__(self, service, action, error, request_id):
        self.code = error.get("Code")
        self.request_id = request_id
        super().__init__(f"{service}.{action} failed: {self.code} {error.get('Message')}")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _first_pem_block(pem: str) -> str:
    """取第一段 CERTIFICATE（叶子证书），中间链不传。"""
    begin = pem.find("-----BEGIN CERTIFICATE-----")
    if begin < 0:
        raise ValueError("no certificate block in PEM")
    end = pem.find("-----END CERTIFICATE-----", begin)
    if end < 0:
        raise ValueError("unterminated certificate block")
    return pem[begin : end + len("-----END CERTIFICATE-----")] + "\n"


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


class TencentClient:
    def __init__(self, secret_id: str, secret_key: str, token: str | None = None, region: str = ""):
        self.secret_id = secret_id
        self.secret_key = secret_key
        self.token = token
        self.region = region

    def call(self, service: str, action: str, payload: dict, region: str | None = None) -> dict:
        host, version = HOSTS[service]
        region = region if region is not None else self.region
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        ts = int(time.time())
        date = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%d")

        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Host": host,
            "X-TC-Action": action,
            "X-TC-Timestamp": str(ts),
            "X-TC-Version": version,
        }
        if region:
            headers["X-TC-Region"] = region
        if self.token:
            headers["X-TC-Token"] = self.token

        signed = "content-type;host;x-tc-action"
        canonical_headers = (
            f"content-type:{headers['Content-Type']}\n"
            f"host:{host}\n"
            f"x-tc-action:{action.lower()}\n"
        )
        canonical_request = "\n".join(
            ["POST", "/", "", canonical_headers, signed, _sha256_hex(body.encode())]
        )
        scope = f"{date}/{service}/tc3_request"
        string_to_sign = "\n".join(
            ["TC3-HMAC-SHA256", str(ts), scope, _sha256_hex(canonical_request.encode())]
        )
        k_date = _hmac(("TC3" + self.secret_key).encode(), date)
        k_service = _hmac(k_date, service)
        k_signing = _hmac(k_service, "tc3_request")
        signature = hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest()
        headers["Authorization"] = (
            f"TC3-HMAC-SHA256 Credential={self.secret_id}/{scope}, "
            f"SignedHeaders={signed}, Signature={signature}"
        )

        resp = requests.post(f"https://{host}/", headers=headers, data=body.encode(), timeout=30)
        data = resp.json()["Response"]
        if "Error" in data:
            raise TencentAPIError(service, action, data["Error"], data.get("RequestId"))
        return data

    # ---- SSL ----
    def upload_certificate(self, domain: str, fullchain_pem: str, key_pem: str) -> str:
        """上传证书：CertificatePublicKey 传完整链（叶子 + 中间链），私钥单独传。"""
        data = self.call(
            "ssl",
            "UploadCertificate",
            {
                "CertificatePublicKey": fullchain_pem,
                "CertificatePrivateKey": key_pem,
                "Alias": f"le-{domain}",
            },
            region="",
        )
        return data["CertificateId"]

    def describe_certificates(self, domain: str | None = None) -> list[dict]:
        payload = {} if domain is None else {"SearchKey": domain}
        certificates = []
        while True:
            data = self.call("ssl", "DescribeCertificates", payload, region="")
            page = data.get("Certificates") or []
            certificates.extend(page)
            if not page or len(certificates) >= data.get("TotalCount", 0):
                return certificates
            payload["Offset"] = len(certificates)

    # ---- SCF 自定义域名 ----
    def list_custom_domains(self) -> list[dict]:
        domains = []
        while True:
            data = self.call(
                "scf", "ListCustomDomains", {"Offset": len(domains)}, region=SCF_REGION
            )
            page = data.get("Domains") or []
            domains.extend(page)
            if not page or len(domains) >= data.get("Total", 0):
                return domains

    def bind_custom_domain(self, domain: str, cert_id: str) -> dict:
        return self.call(
            "scf",
            "UpdateCustomDomain",
            {"Domain": domain, "CertConfig": {"CertificateId": cert_id}},
            region=SCF_REGION,
        )
