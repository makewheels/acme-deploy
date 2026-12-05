"""腾讯云部署目标：上传证书 → 审核通过后绑到 SCF 自定义域名。

绑定走 tccli：SCF 的 UpdateCustomDomain 需要服务端带着调用者身份去读 SSL
证书详情，自签 TC3 请求会被判 InvalidAction/未授权；用官方 CLI 最稳。

上传仍走 renewer.tencent（TC3），那部分已验证可用。
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess

from ..tencent import TencentClient
from . import Deployer, register

log = logging.getLogger("tls-cert-manager")

APPROVED = {"OK", "SUCCESS", "DEPLOYED"}
PENDING = {"PRE-REVIEWING", "WAIT-ISSUE", "REVIEWING", ""}


def _tccli(*args: str) -> dict:
    if not shutil.which("tccli"):
        raise RuntimeError("找不到 tccli，绑定证书需要在装了 tccli 的环境跑")
    proc = subprocess.run(["tccli", *args], capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(
            f"tccli {' '.join(args)} 失败：{(proc.stderr or proc.stdout).strip()[:300]}"
        )
    out = proc.stdout.strip()
    return json.loads(out) if out.startswith("{") else {}


@register("tencent_scf")
class TencentScfDeployer(Deployer):
    def __init__(self, cfg):
        env = cfg.env
        sid = env.get("TENCENT_SECRET_ID") or env.get("TENCENT_CERT_SECRET_ID")
        skey = env.get("TENCENT_SECRET_KEY") or env.get("TENCENT_CERT_SECRET_KEY")
        if not sid or not skey:
            raise SystemExit("missing required env: TENCENT_SECRET_ID / TENCENT_SECRET_KEY")
        self.client = TencentClient(sid, skey, token=env.get("TENCENT_TOKEN") or None)
        raw = env.get("SCF_DOMAINS", "")
        self.domains = [d.strip() for d in raw.split(",") if d.strip()]

    # ---- 绑定 ----
    def bind(self, domain: str, cert_id: str) -> None:
        _tccli(
            "scf", "UpdateCustomDomain",
            "--Domain", domain,
            "--CertConfig", json.dumps({"CertificateId": cert_id}),
        )
        log.info("已绑定 %s -> %s", domain, cert_id)

    def cert_status(self, domain: str, cert_id: str) -> str:
        for c in _tccli("ssl", "DescribeCertificates").get("Certificates", []):
            if c.get("CertificateId") == cert_id:
                return c.get("StatusMsg") or ""
        return ""

    def deploy(self, domain, fullchain_pem, key_pem):
        cert_id = self.client.upload_certificate(
            domain, fullchain_pem.decode(), key_pem.decode()
        )
        log.info("已上传 %s -> %s", domain, cert_id)

        targets = self.domains or [
            d["Domain"] for d in self.client.list_custom_domains() if domain in d["Domain"]
        ]
        if not targets:
            log.warning("没有匹配的 SCF 域名，%s 只上传不绑定", domain)
            return

        status = self.cert_status(domain, cert_id)
        if status not in APPROVED:
            log.warning(
                "证书 %s 仍在审核（%s），通过后下次运行会自动绑定", cert_id, status or "未知"
            )
            return

        for target in targets:
            self.bind(target, cert_id)

    # ---- 每天顺带把「已审核通过但还没绑」的证书绑上 ----
    def bind_approved(self, domains: list[str]) -> None:
        if not shutil.which("tccli"):
            return
        certs = _tccli("ssl", "DescribeCertificates").get("Certificates", [])
        bound = {
            d.get("Domain"): (d.get("CertConfig") or {}).get("CertificateId")
            for d in self.client.list_custom_domains()
        }
        for domain in domains:
            approved = [
                c
                for c in certs
                if domain in (c.get("Domain") or "")
                and (c.get("StatusMsg") or "") in APPROVED
            ]
            if not approved:
                continue
            approved.sort(key=lambda c: c.get("CertEndTime") or "", reverse=True)
            best = approved[0]
            if bound.get(domain) != best["CertificateId"]:
                self.bind(domain, best["CertificateId"])