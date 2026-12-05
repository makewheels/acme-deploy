import os
from pathlib import Path


def load_dotenv(path=".env"):
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        os.environ.setdefault(k.strip(), v.strip().strip("'\""))


class Config:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.env = env
        raw_domains = env.get("CERT_DOMAINS") or env.get("CERT_DOMAIN") or ""
        self.domains = [d.strip() for d in raw_domains.split(",") if d.strip()]
        if not self.domains:
            raise SystemExit("missing required env: CERT_DOMAINS")
        self.domain = self.domains[0]
        self.email = self._req("LE_EMAIL")
        # DNS 用阿里云（万网），部署用腾讯云；两套身份分开
        self.access_key_id = env.get("ALIYUN_DNS_AK_ID") or self._req("ALIBABA_CLOUD_ACCESS_KEY_ID")
        self.access_key_secret = (
            env.get("ALIYUN_DNS_AK_SECRET") or self._req("ALIBABA_CLOUD_ACCESS_KEY_SECRET")
        )
        self.security_token = env.get("ALIBABA_CLOUD_SECURITY_TOKEN") or None
        self.staging = env.get("LE_STAGING", "").lower() in ("1", "true", "yes")
        self.renew_before_days = int(env.get("RENEW_BEFORE_DAYS", "30"))
        self.state_dir = env.get("STATE_DIR", "./state")
        self.state_oss_uri = env.get("STATE_OSS_URI") or None
        self.dns_provider = env.get("DNS_PROVIDER", "alidns")
        self.deploy_target = env.get("DEPLOY_TARGET", "oss_cname")

    def _req(self, name):
        v = self.env.get(name)
        if not v:
            raise SystemExit(f"missing required env: {name}")
        return v
