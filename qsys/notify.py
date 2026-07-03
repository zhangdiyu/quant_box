# -*- coding: utf-8 -*-
"""
消息推送模块（ARCHITECTURE.md 第32节契约）。

配置文件 data/notify_config.json（**不入库、不写真实密钥到任何示例文件**）：
    {
      "dingtalk_webhook": "https://oapi.dingtalk.com/robot/send?access_token=...",
      "wecom_webhook":    "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...",
      "feishu_webhook":   "https://open.feishu.cn/open-apis/bot/v2/hook/...",
      "smtp": {"host":"", "port":465, "ssl":true, "user":"", "password":"",
               "from":"", "to":["a@b.com"]}
    }
留空/缺失的渠道自动跳过；配置文件不存在 → 整体禁用，send() 静默返回。

只用标准库（urllib.request / smtplib），不新增第三方依赖。
send() 永不抛异常——推送失败只记录在返回值 errors 里，不影响调用方流程。
"""

import json
import smtplib
import ssl
import urllib.request
from email.header import Header
from email.mime.text import MIMEText
from pathlib import Path

DATA_ROOT = Path(__file__).resolve().parents[1] / "data"
CONFIG_PATH = DATA_ROOT / "notify_config.json"
EXAMPLE_PATH = DATA_ROOT / "notify_config.example.json"

_TIMEOUT = 10  # 每个渠道的网络超时（秒）

# 示例模板：全部空值，不含任何真实密钥
EXAMPLE_CONFIG = {
    "dingtalk_webhook": "",
    "wecom_webhook": "",
    "feishu_webhook": "",
    "smtp": {
        "host": "",
        "port": 465,
        "ssl": True,
        "user": "",
        "password": "",
        "from": "",
        "to": [],
    },
}


def load_config():
    """读 data/notify_config.json；不存在/解析失败返回 None（=禁用）。"""
    try:
        if not CONFIG_PATH.exists():
            return None
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return cfg if isinstance(cfg, dict) else None
    except Exception:
        return None


def write_example(force=False):
    """生成 data/notify_config.example.json 模板（空值，不含真实密钥）。"""
    try:
        if EXAMPLE_PATH.exists() and not force:
            return str(EXAMPLE_PATH)
        EXAMPLE_PATH.parent.mkdir(parents=True, exist_ok=True)
        EXAMPLE_PATH.write_text(
            json.dumps(EXAMPLE_CONFIG, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return str(EXAMPLE_PATH)
    except Exception:
        return None


def _post_json(url, payload):
    """urllib POST JSON，返回响应文本（异常向上抛，由调用方统一捕获）。"""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _send_dingtalk(url, title, text):
    # 钉钉机器人 markdown 消息
    _post_json(url, {
        "msgtype": "markdown",
        "markdown": {"title": title, "text": "### %s\n\n%s" % (title, text)},
    })


def _send_wecom(url, title, text):
    # 企业微信机器人 markdown 消息
    _post_json(url, {
        "msgtype": "markdown",
        "markdown": {"content": "### %s\n%s" % (title, text)},
    })


def _send_feishu(url, title, text):
    # 飞书自定义机器人（webhook 仅支持 text/post，markdown 语法按纯文本透传）
    _post_json(url, {
        "msg_type": "text",
        "content": {"text": "%s\n%s" % (title, text)},
    })


def _send_smtp(cfg, title, text):
    host = str(cfg.get("host") or "").strip()
    user = str(cfg.get("user") or "").strip()
    to = cfg.get("to") or []
    if isinstance(to, str):
        to = [to]
    to = [str(t).strip() for t in to if str(t).strip()]
    if not host or not to:
        raise ValueError("smtp 配置缺 host 或 to")
    port = int(cfg.get("port") or 465)
    use_ssl = bool(cfg.get("ssl", True))
    password = str(cfg.get("password") or "")
    sender = str(cfg.get("from") or user or "quant@localhost")

    msg = MIMEText(text, "plain", "utf-8")
    msg["Subject"] = Header(title, "utf-8")
    msg["From"] = sender
    msg["To"] = ", ".join(to)

    if use_ssl:
        server = smtplib.SMTP_SSL(host, port, timeout=_TIMEOUT,
                                  context=ssl.create_default_context())
    else:
        server = smtplib.SMTP(host, port, timeout=_TIMEOUT)
    try:
        if not use_ssl:
            try:
                server.starttls(context=ssl.create_default_context())
            except smtplib.SMTPException:
                pass  # 服务器不支持 STARTTLS 则明文继续（内网场景）
        if user and password:
            server.login(user, password)
        server.sendmail(sender, to, msg.as_string())
    finally:
        try:
            server.quit()
        except Exception:
            pass


def send(title, text):
    """依次尝试所有已配置渠道推送。

    返回 {"enabled": bool, "sent": [渠道名...], "errors": [{"channel","error"}...]}。
    未配置（无 notify_config.json 或所有渠道为空）→ 静默返回 enabled=False。
    永不抛异常。
    """
    result = {"enabled": False, "sent": [], "errors": []}
    try:
        cfg = load_config()
        if not cfg:
            return result

        channels = []
        for key, fn in (("dingtalk_webhook", _send_dingtalk),
                        ("wecom_webhook", _send_wecom),
                        ("feishu_webhook", _send_feishu)):
            url = str(cfg.get(key) or "").strip()
            if url.startswith("http"):
                channels.append((key, lambda u=url, f=fn: f(u, title, text)))
        smtp_cfg = cfg.get("smtp")
        if isinstance(smtp_cfg, dict) and str(smtp_cfg.get("host") or "").strip():
            channels.append(("smtp", lambda c=smtp_cfg: _send_smtp(c, title, text)))

        if not channels:
            return result
        result["enabled"] = True
        for name, call in channels:
            try:
                call()
                result["sent"].append(name)
            except Exception as e:  # noqa: BLE001 —— 单渠道失败不影响其余渠道
                result["errors"].append({"channel": name, "error": str(e)})
    except Exception as e:  # noqa: BLE001 —— 契约：send 永不抛异常
        result["errors"].append({"channel": "notify", "error": str(e)})
    return result
