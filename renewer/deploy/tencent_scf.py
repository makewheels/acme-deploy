"""腾讯云部署目标：把证书上传到 SSL，再绑到 SCF 自定义域名。

需要的环境变量：
  TENCENT_SECRET_ID / TENCENT_SECRET_KEY   部署身份（最小权限子账号）
  SCF_DOMAINS                              要绑定的域名，逗号分隔；留空则按证书域名自动匹配
"""

from __future__ import annotations

import logging

from ..tencent import TencentClient
from . import Deployer, register

log = logging.getLogger("tls-cert-manager")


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

    def deploy(self, domain, fullchain_pem, key_pem):
        cert_id = self.client.upload_certificate(
            domain, fullchain_pem.decode(), key_pem.decode()
        )
        log.info("uploaded cert for %s -> %s", domain, cert_id)

        targets = self.domains or [d["Domain"] for d in self.client.list_custom_domains() if domain in d["Domain"]]
        if not targets:
            log.warning("no SCF custom domain matched %s, cert uploaded but not bound", domain)
            return

        for target in targets:
            self.client.bind_custom_domain(target, cert_id)
            log.info("bound %s -> %s", target, cert_id)