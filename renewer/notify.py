"""飞书通知：证书更新成功 / 失败都发一条。

走自建应用的 tenant_access_token 直接发消息，不需要额外 webhook。
环境变量：
  FEISHU_APP_ID / FEISHU_APP_SECRET   应用凭证
  FEISHU_CHAT_ID                      接收人的 chat_id（单聊或群）
  FEISHU_NOTIFY=0                     显式关闭通知
"""

import logging

import requests

log = logging.getLogger("tls-cert-manager")

BASE = "https://open.feishu.cn/open-apis"


def _token(app_id, app_secret):
    r = requests.post(
        f"{BASE}/auth/v3/tenant_access_token/internal",
        json={"app_id": app_id, "app_secret": app_secret},
        timeout=20,
    )
    data = r.json()
    if data.get("code") != 0:
        raise RuntimeError(f"feishu token failed: {data.get('code')} {data.get('msg')}")
    return data["tenant_access_token"]


def send(text, env=None):
    env = env or {}
    if env.get("FEISHU_NOTIFY", "1") == "0":
        return False
    app_id = env.get("FEISHU_APP_ID")
    app_secret = env.get("FEISHU_APP_SECRET")
    chat_id = env.get("FEISHU_CHAT_ID")
    if not (app_id and app_secret and chat_id):
        log.warning("飞书通知未配置，跳过发送")
        return False
    try:
        token = _token(app_id, app_secret)
        r = requests.post(
            f"{BASE}/im/v1/messages?receive_id_type=chat_id",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={
                "receive_id": chat_id,
                "msg_type": "text",
                "content": __import__("json").dumps({"text": text}, ensure_ascii=False),
            },
            timeout=20,
        )
        data = r.json()
        if data.get("code") != 0:
            log.warning("飞书通知发送失败：%s %s", data.get("code"), data.get("msg"))
            return False
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("飞书通知异常：%s", exc)
        return False