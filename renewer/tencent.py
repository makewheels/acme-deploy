"""腾讯云 API 最小客户端（TC3-HMAC-SHA256 签名）。

只实现证书续期需要的那几个接口，不引入官方 SDK：
  ssl:UploadCertificate / DescribeCertificates
  scf:ListCustomDomains / UpdateCustomDomain
  cos:PutObject / GetObject（可选，存状态用）
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import time

import requests

HOSTS = {
    "ssl": ("ssl.tencentcloudapi.com", "2019-12-05"),
    "scf": ("scf.tencentcloudapi.com", "2019-03-15"),
}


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
        data = resp.json().get("Response", {})
        if "Error" in data:
            err = data["Error"]
            raise RuntimeError(f"{service}.{action} failed: {err.get('Code')} {err.get('Message')}")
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
        )
        return data["CertificateId"]

    def describe_certificates(self, domain: str | None = None) -> list[dict]:
        payload = {} if domain is None else {"SearchKey": domain}
        data = self.call("ssl", "DescribeCertificates", payload)
        return data.get("Certificates") or []

    # ---- SCF 自定义域名 ----
    def list_custom_domains(self) -> list[dict]:
        data = self.call("scf", "ListCustomDomains", {}, region="ap-guangzhou")
        return data.get("Domains") or []

    def bind_custom_domain(self, domain: str, cert_id: str) -> dict:
        return self.call(
            "scf", "UpdateCustomDomain", {"Domain": domain, "CertId": cert_id}, region="ap-guangzhou"
        )
