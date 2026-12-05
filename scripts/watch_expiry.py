"""到期看门狗：只看不签。

每天跑一次，检查每个域名在腾讯云 SSL 上的证书还剩多少天。
剩余 < WARN_DAYS（默认 21）或者查不到证书，就把问题打到 stdout——
Hermes cron 看到有输出才会发飞书，否则保持安静。

为什么要单独一个看门狗：续期本身跑在 SCF 里，没有飞书凭证；
这个脚本跑在 Mac 上，用 Hermes 的通道发消息，互不依赖。
"""

import datetime
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from renewer.tencent import TencentClient  # noqa: E402

WARN_DAYS = int(os.environ.get("WARN_DAYS", "21"))

DOMAINS = [d.strip() for d in os.environ.get("CERT_DOMAINS", "").split(",") if d.strip()]
SID = os.environ.get("TENCENT_CERT_SECRET_ID") or os.environ.get("TENCENT_SECRET_ID")
SKEY = os.environ.get("TENCENT_CERT_SECRET_KEY") or os.environ.get("TENCENT_SECRET_KEY")


def days_left(client, domain):
    certs = client.describe_certificates(domain)
    best = None
    for c in certs:
        names = [n.strip() for n in (c.get("Domain") or "").split(",")]
        if domain not in names:
            continue
        try:
            end = datetime.datetime.strptime(c["CertEndTime"][:19], "%Y-%m-%d %H:%M:%S")
        except Exception:  # noqa: BLE001
            continue
        left = (end - datetime.datetime.now()).days
        if best is None or left > best:
            best = left
    return best


def main():
    if not DOMAINS:
        print("证书看门狗：CERT_DOMAINS 未配置")
        return 1
    if not (SID and SKEY):
        print("证书看门狗：缺少腾讯云凭证，无法检查")
        return 1

    client = TencentClient(SID, SKEY)
    problems = []
    for domain in DOMAINS:
        try:
            left = days_left(client, domain)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"  {domain}：查询失败（{exc}）")
            continue
        if left is None:
            problems.append(f"  {domain}：腾讯云上没有找到证书")
        elif left < WARN_DAYS:
            problems.append(f"  {domain}：只剩 {left} 天")

    if problems:
        print("⚠️ 证书需要处理")
        print("\n".join(problems))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())