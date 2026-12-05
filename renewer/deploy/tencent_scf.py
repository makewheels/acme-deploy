"""上传证书到腾讯云 SSL，并绑定到 SCF 自定义域名。"""

from __future__ import annotations

import logging

from ..tencent import TencentClient
from . import Deployer, register

log = logging.getLogger("tls-cert-manager")

APPROVED = {"OK", "SUCCESS", "DEPLOYED"}


@register("tencent_scf")
class TencentScfDeployer(Deployer):
    def __init__(self, cfg):
        env = cfg.env
        sid = env.get("TENCENT_SECRET_ID") or env.get("TENCENT_CERT_SECRET_ID")
        skey = env.get("TENCENT_SECRET_KEY") or env.get("TENCENT_CERT_SECRET_KEY")
        if not sid or not skey:
            raise SystemExit("missing required env: TENCENT_SECRET_ID / TENCENT_SECRET_KEY")
        self.client = TencentClient(
            sid, skey, token=env.get("TENCENT_SESSION_TOKEN") or env.get("TENCENT_TOKEN") or None
        )
        raw = env.get("TENCENT_SCF_DOMAINS") or env.get("SCF_DOMAINS", "")
        self.domains = [d.strip() for d in raw.split(",") if d.strip()]

    def bind(self, domain: str, cert_id: str) -> None:
        self.client.bind_custom_domain(domain, cert_id)
        log.info("已绑定 %s -> %s", domain, cert_id)

    def targets_for(self, domain, custom_domains):
        # 只返回与这个域名匹配的目标；配置里写了多个域名时不能全绑同一张证书
        names = self.domains or list(custom_domains)
        return [name for name in names if name == domain or name.endswith("." + domain)]

    def deploy(self, domain, fullchain_pem, key_pem):
        cert_id = self.client.upload_certificate(domain, fullchain_pem.decode(), key_pem.decode())
        log.info("已上传 %s -> %s", domain, cert_id)

        custom_domains = [] if self.domains else [
            entry["Domain"] for entry in self.client.list_custom_domains()
        ]
        targets = self.targets_for(domain, custom_domains)
        if not targets:
            log.warning("没有匹配的 SCF 域名，%s 只上传不绑定", domain)
        for target in targets:
            self.bind(target, cert_id)

    def bind_approved(self, domains: list[str]) -> None:
        if not domains:
            return

        bound = {
            entry["Domain"]: (entry.get("CertConfig") or {}).get("CertificateId")
            for entry in self.client.list_custom_domains()
        }
        for domain in domains:
            targets = self.targets_for(domain, bound)
            if not targets:
                continue
            approved = [
                cert
                for cert in self.client.describe_certificates(domain)
                if domain in (cert.get("Domain") or "").replace(" ", "").split(",")
                and (cert.get("Status") == 1 or cert.get("StatusMsg") in APPROVED)
            ]
            best = max(approved, default=None, key=lambda cert: cert.get("CertEndTime") or "")
            if best is None:
                continue
            cert_id = best["CertificateId"]
            for target in targets:
                if bound.get(target) != cert_id:
                    self.bind(target, cert_id)
                    bound[target] = cert_id
