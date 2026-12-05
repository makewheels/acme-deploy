"""证书续期入口（腾讯云 SCF / 本地 cron 都能跑）。

流程：
  1  逐个域名查腾讯云 SSL 上现有证书的剩余天数，大于 RENEW_BEFORE_DAYS 就跳过
  2  ACME DNS-01 签发（DNS 用阿里云万网），验证完立刻删 TXT
  3  上传到腾讯云 SSL，绑定到 SCF 自定义域名
  4  任何域名失败都抛异常，让 SCF 记为失败（走云监控告警）

密钥只从环境变量注入（本机由 Infisical 提供），代码里没有明文。
"""

import datetime
import logging

from renewer import acme, notify
from renewer import deploy as deployers
from renewer import dns as dns_providers
from renewer.config import Config, load_dotenv
from renewer.tencent import TencentClient

log = logging.getLogger("tls-cert-manager")


def days_left_from_tencent(client, domain):
    """查腾讯云 SSL 上该域名最新一张证书的剩余天数。"""
    try:
        certs = client.describe_certificates(domain)
    except Exception as exc:  # noqa: BLE001
        log.warning("查询 %s 现有证书失败：%s", domain, exc)
        return None
    best = None
    for c in certs:
        names = [n.strip() for n in (c.get("Domain") or "").split(",")]
        if domain not in names:
            continue
        end = c.get("CertEndTime") or ""
        try:
            dt = datetime.datetime.strptime(end[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        left = (dt - datetime.datetime.now()).days
        if best is None or left > best:
            best = left
    return best


def sweep_stale_txt(dns, apex, rr):
    """清掉上一次失败留下的 _acme-challenge 记录，不留垃圾。"""
    try:
        leftovers = dns.find_txt(apex, rr)
    except Exception as exc:  # noqa: BLE001
        log.warning("清理 %s.%s 残留 TXT 失败：%s", rr, apex, exc)
        return
    for rec in leftovers:
        try:
            dns.delete_txt(rec["RecordId"])
            log.info("清掉残留 TXT：%s.%s", rr, apex)
        except Exception as exc:  # noqa: BLE001
            log.warning("删除残留 TXT 失败：%s", exc)


def apex_of(cfg, domain):
    """主域名：优先显式配置；否则取后两段（如 speakup.a4.fit -> a4.fit）。

    不用 alidns GetMainDomainName：那个接口不支持 RAM 子账号授权。
    """
    apex = cfg.env.get("DNS_APEX")
    if apex:
        return apex.strip()
    parts = domain.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else domain


def renew_one(cfg, dns, target, domain, account_pem):
    apex = apex_of(cfg, domain)
    rr = f"_acme-challenge.{domain}"[: -(len(apex) + 1)]
    sweep_stale_txt(dns, apex, rr)

    def set_txt(fqdn, value):
        rid = dns.add_txt(apex, rr, value)
        log.info("已加 TXT：%s.%s", rr, apex)
        return rid

    def del_txt(rid):
        dns.delete_txt(rid)
        log.info("已删 TXT：%s", rid)

    def wait_txt(fqdn, value):
        acme.wait_dns_propagation(fqdn, value, apex, timeout=int(cfg.env.get("DNS_WAIT_TIMEOUT", "420")))

    le = acme.LEClient(account_pem, cfg.email, staging=cfg.staging)
    fullchain_pem, domain_key_pem = le.obtain_certificate(domain, set_txt, del_txt, wait_txt)
    log.info("签发成功：%s（staging=%s）", domain, cfg.staging)

    if cfg.staging:
        log.info("staging 模式：跳过部署")
        return
    target.deploy(domain, fullchain_pem, domain_key_pem)
    log.info("已部署：%s -> %s", domain, cfg.deploy_target)


def run():
    cfg = Config()

    dns = dns_providers.create(cfg.dns_provider, cfg)
    target = deployers.create(cfg.deploy_target, cfg)

    tencent = None
    sid = cfg.env.get("TENCENT_SECRET_ID") or cfg.env.get("TENCENT_CERT_SECRET_ID")
    skey = cfg.env.get("TENCENT_SECRET_KEY") or cfg.env.get("TENCENT_CERT_SECRET_KEY")
    if sid and skey:
        tencent = TencentClient(
            sid,
            skey,
            token=cfg.env.get("TENCENT_SESSION_TOKEN") or cfg.env.get("TENCENT_TOKEN") or None,
        )

    account_key_env = cfg.env.get("ACME_ACCOUNT_KEY")
    if account_key_env:
        account_pem = account_key_env.replace("\\n", "\n").encode()
    else:
        account_pem = acme.new_ec_key_pem()
        log.warning("未配置 ACME_ACCOUNT_KEY，本次临时生成账户密钥（每次会新建账户）")

    results = {}
    failed = []
    for domain in cfg.domains:
        left = days_left_from_tencent(tencent, domain) if tencent else None
        if left is not None and left > cfg.renew_before_days:
            log.info("%s 还剩 %d 天（> %d），跳过", domain, left, cfg.renew_before_days)
            results[domain] = f"skip({left:d}d)"
            continue
        try:
            renew_one(cfg, dns, target, domain, account_pem)
            results[domain] = "renewed"
        except Exception as exc:
            log.exception("续期失败：%s", domain)
            results[domain] = f"failed: {exc!s}"
            failed.append(f"{domain}: {exc}")

    if not cfg.staging and hasattr(target, "bind_approved"):
        try:
            skipped = [domain for domain in cfg.domains if results[domain].startswith("skip(")]
            target.bind_approved(skipped)
        except Exception as exc:
            log.exception("补绑已审核证书失败")
            failed.append(f"补绑已审核证书: {exc}")

    if failed:
        lines = ["❌ 证书续期失败"] + [f"  {failure}" for failure in failed]
        notify.send("\n".join(lines), env=cfg.env)
        raise RuntimeError("\n".join(lines))

    renewed = [d for d, v in results.items() if v == "renewed"]
    if renewed:
        body = ["🔐 证书已更新"] + [f"  {d}" for d in renewed]
        left = {d: days_left_from_tencent(tencent, d) if tencent else None for d in renewed}
        for d, n in left.items():
            if n is not None:
                body.append(f"  {d} 还剩 {n} 天")
        notify.send("\n".join(body), env=cfg.env)
    return results


def handler(event, context):
    """腾讯云 SCF 入口。"""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.setLevel(logging.INFO)
    try:
        return {"ok": True, "result": run()}
    except SystemExit as exc:
        log.error("SCF 证书续期配置错误：%s", exc)
        raise RuntimeError(str(exc)) from exc
    except Exception:
        log.exception("SCF 证书续期失败")
        raise


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_dotenv()
    print(run())
