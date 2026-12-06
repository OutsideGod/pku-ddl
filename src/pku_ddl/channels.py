"""Push channels.

Each channel is declared once: its settings fields (which drive the settings
page) and a ``send`` function. Settings are stored as ``<channel>_<field>``,
plus ``<channel>_enabled``. To add a platform, add a :class:`Channel` to
:data:`CHANNELS`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import logging
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote_plus, urlencode, urlsplit

from .notifier import Notice, PushError

log = logging.getLogger("pku_ddl")


# -- schema --------------------------------------------------------------------
@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str = "text"  # text | url | secret | bool
    default: str = ""
    placeholder: str = ""
    hint: str = ""
    required: bool = False
    wide: bool = False  # take a full row in the form grid


@dataclass(frozen=True)
class Channel:
    id: str
    name: str
    tagline: str
    description: str
    docs: str
    icon: str  # symbol id in templates/icons.html
    color: str
    fields: tuple[Field, ...]
    send: Callable[[dict, Notice], None]
    # Optional hook to clean up submitted values; may raise ValueError.
    normalize: Callable[[dict], dict] | None = None
    category: str = ""

    def key(self, name: str) -> str:
        return f"{self.id}_{name}"

    @property
    def enabled_key(self) -> str:
        return self.key("enabled")

    def values(self, settings: dict) -> dict:
        return {f.name: settings[self.key(f.name)] for f in self.fields}

    def missing(self, settings: dict) -> list[str]:
        v = self.values(settings)
        return [f.label for f in self.fields if f.required and not v[f.name]]

    def ready(self, settings: dict) -> bool:
        return settings[self.enabled_key] == "1" and not self.missing(settings)

    def redact(self, text: str, values: dict) -> str:
        for f in self.fields:
            if f.kind == "secret" and len(values[f.name]) >= 4:
                text = text.replace(values[f.name], "•••")
        return text

    def deliver(self, settings: dict, notice: Notice) -> None:
        missing = self.missing(settings)
        if missing:
            raise PushError("还没有填写：" + "、".join(missing))
        values = self.values(settings)
        try:
            self.send(values, notice)
        except PushError as e:
            # Some services quote the key back in their error message.
            raise PushError(self.redact(str(e), values)) from None
        except ValueError as e:  # e.g. urllib rejecting a malformed address
            raise PushError("地址格式不正确，请检查填写的地址") from e
        except Exception as e:
            log.exception("%s: unexpected error while sending", self.id)
            raise PushError(f"发送时出现意外错误（{type(e).__name__}）") from e


# -- HTTP helpers ----------------------------------------------------------------
def _request(url: str, data: bytes, content_type: str,
             headers: dict | None = None, timeout: int = 15) -> bytes:
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": content_type, "User-Agent": "pku-ddl", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:200]
        raise PushError(f"HTTP {e.code}：{detail}") from e
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        reason = getattr(e, "reason", None) or type(e).__name__
        raise PushError(f"连接失败：{reason}") from e


def post_json(url: str, payload: dict, headers: dict | None = None) -> bytes:
    body = json.dumps(payload, ensure_ascii=False).encode()
    return _request(url, body, "application/json; charset=utf-8", headers)


def post_form(url: str, payload: dict) -> bytes:
    return _request(url, urlencode(payload).encode(),
                    "application/x-www-form-urlencoded; charset=utf-8")


def _check(raw: bytes, key: str, ok: tuple, msg_keys: tuple = ("msg", "message", "errmsg")):
    """Some APIs answer HTTP 200 with an error code in the JSON body."""
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        return
    if not isinstance(data, dict) or key not in data:
        return
    if data[key] not in ok:
        msg = next((data[k] for k in msg_keys if data.get(k)), "")
        raise PushError(f"返回 {key}={data[key]} {msg}".strip())


def _text(n: Notice) -> str:
    parts = [n.title, n.body]
    if n.click:
        parts.append(n.click)
    return "\n".join(parts)


def check_http_url(value: str, label: str) -> None:
    parts = urlsplit(value.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"{label}需要以 http:// 或 https:// 开头")


def _url_secret(name: str, label: str) -> Callable[[dict], dict]:
    """normalize hook for a secret field that must be a URL. An empty value
    means "keep the saved one", so only new input is checked."""
    def normalize(v: dict) -> dict:
        if v[name]:
            check_http_url(v[name], label)
        return v
    return normalize


# -- senders -----------------------------------------------------------------------
def split_bark_url(text: str) -> tuple[str, str]:
    """Split what the Bark app shows, e.g. "https://api.day.app/KEY/", into
    (server, key). A bare server URL gives an empty key."""
    parts = urlsplit(text.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("Bark 地址需要以 http:// 或 https:// 开头")
    segments = [p for p in parts.path.split("/") if p]
    return f"{parts.scheme}://{parts.netloc}", (segments[0] if segments else "")


def clean_bark_sound(name: str) -> str:
    """A ringtone name as listed in the Bark app: built-in (e.g. "minuet") or
    imported by the user. Bark wants it without the ".caf" extension."""
    name = name.strip()
    if name.lower().endswith(".caf"):
        name = name[:-4].rstrip()
    if len(name) > 64 or any(c in "/\\" or not c.isprintable() for c in name):
        raise ValueError("铃声名不能包含斜杠或控制字符，且不超过 64 个字符")
    return name


def clean_bark_volume(text: str) -> str:
    """Critical-alert volume, 0 to 10. Empty leaves it to Bark (5)."""
    text = text.strip()
    if text and not (text.isdigit() and 0 <= int(text) <= 10):
        raise ValueError("音量需要是 0 到 10 的整数")
    return str(int(text)) if text else ""


def _bark_normalize(v: dict) -> dict:
    server, key = split_bark_url(v["url"] or "https://api.day.app")
    v["url"] = server
    if key and not v.get("key"):
        v["key"] = key
    v["sound"] = clean_bark_sound(v["sound"])
    v["volume"] = clean_bark_volume(v["volume"])
    return v


def send_bark(v: dict, n: Notice) -> None:
    msg = {"device_key": v["key"], "title": n.title, "body": n.body, "group": "PKU DDL",
           # Critical alerts sound through Focus and the silent switch. Tests
           # use the same level, so they show what a reminder will do.
           "level": "critical"}
    if v["sound"]:
        msg["sound"] = v["sound"]
    if v["volume"]:
        msg["volume"] = int(v["volume"])
    if n.click:
        msg["url"] = n.click
    _check(post_json(v["url"].rstrip("/") + "/push", msg), "code", (200,))


def send_ntfy(v: dict, n: Notice) -> None:
    msg = {
        "topic": v["topic"], "title": n.title, "message": n.body,
        "priority": 5 if n.urgent else 4,
        "tags": ["white_check_mark" if n.test else "alarm_clock"],
    }
    if n.click:
        msg["click"] = n.click
    headers = {"Authorization": f"Bearer {v['token']}"} if v["token"] else {}
    post_json(v["url"].rstrip("/") + "/", msg, headers)


def send_gotify(v: dict, n: Notice) -> None:
    msg = {"title": n.title, "message": n.body,
           "priority": 8 if n.urgent else 6}
    if n.click:
        msg["extras"] = {"client::notification": {"click": {"url": n.click}}}
    post_json(v["url"].rstrip("/") + "/message", msg, {"X-Gotify-Key": v["token"]})


def send_pushover(v: dict, n: Notice) -> None:
    msg = {"token": v["app_token"], "user": v["user_key"], "title": n.title,
           "message": n.body, "priority": 1 if n.urgent else 0}
    if n.click:
        msg["url"] = n.click
    _check(post_form("https://api.pushover.net/1/messages.json", msg), "status", (1,),
           ("errors",))


def send_telegram(v: dict, n: Notice) -> None:
    api = (v["api"] or "https://api.telegram.org").rstrip("/")
    msg = {"chat_id": v["chat_id"], "text": _text(n), "disable_web_page_preview": True}
    _check(post_json(f"{api}/bot{v['bot_token']}/sendMessage", msg), "ok", (True,),
           ("description",))


def serverchan_url(key: str) -> str:
    # Server酱³ keys look like "sctp<uid>t..."; Turbo keys use sctapi.
    m = re.match(r"sctp(\d+)t", key)
    if m:
        return f"https://{m.group(1)}.push.ft07.com/send/{key}.send"
    return f"https://sctapi.ftqq.com/{key}.send"


def send_serverchan(v: dict, n: Notice) -> None:
    desp = n.body.replace("\n", "\n\n") + (f"\n\n[打开 PKU DDL]({n.click})" if n.click else "")
    _check(post_form(serverchan_url(v["sendkey"]), {"title": n.title, "desp": desp}),
           "code", (0,))


def send_pushplus(v: dict, n: Notice) -> None:
    msg = {"token": v["token"], "title": n.title, "content": _text(n), "template": "txt"}
    if v["topic"]:
        msg["topic"] = v["topic"]
    _check(post_json("https://www.pushplus.plus/send", msg), "code", (200,))


def _webhook_url(value: str, base: str, param: str) -> str:
    value = value.strip()
    return value if value.startswith(("http://", "https://")) else f"{base}?{param}={value}"


def send_wecom(v: dict, n: Notice) -> None:
    url = _webhook_url(v["webhook"], "https://qyapi.weixin.qq.com/cgi-bin/webhook/send", "key")
    _check(post_json(url, {"msgtype": "text", "text": {"content": _text(n)}}),
           "errcode", (0,))


def send_dingtalk(v: dict, n: Notice) -> None:
    url = _webhook_url(v["webhook"], "https://oapi.dingtalk.com/robot/send", "access_token")
    if v["secret"]:
        ts = str(round(time.time() * 1000))
        digest = hmac.new(v["secret"].encode(), f"{ts}\n{v['secret']}".encode(),
                          hashlib.sha256).digest()
        url += f"&timestamp={ts}&sign={quote_plus(base64.b64encode(digest))}"
    _check(post_json(url, {"msgtype": "text", "text": {"content": _text(n)}}),
           "errcode", (0,))


def send_feishu(v: dict, n: Notice) -> None:
    url = v["webhook"].strip()
    if not url.startswith(("http://", "https://")):
        url = f"https://open.feishu.cn/open-apis/bot/v2/hook/{url}"
    msg = {"msg_type": "text", "content": {"text": _text(n)}}
    if v["secret"]:
        ts = str(int(time.time()))
        digest = hmac.new(f"{ts}\n{v['secret']}".encode(), b"", hashlib.sha256).digest()
        msg.update(timestamp=ts, sign=base64.b64encode(digest).decode())
    raw = post_json(url, msg)
    _check(raw, "code", (0,))
    _check(raw, "StatusCode", (0,), ("StatusMessage",))


def send_discord(v: dict, n: Notice) -> None:
    post_json(v["webhook"], {"content": _text(n)[:2000]})


def send_webhook(v: dict, n: Notice) -> None:
    post_json(v["url"], {
        "source": "pku-ddl", "title": n.title, "body": n.body,
        "urgent": n.urgent, "click": n.click or None, "test": n.test,
    })


# -- registry ----------------------------------------------------------------------
CHANNELS: dict[str, Channel] = {c.id: c for c in [
    Channel(
        id="bark", name="Bark", tagline="iOS 原生推送", category="手机 App",
        description="经苹果 APNs 直接送达，手机不需要连回服务器。以“重要提醒”发送，专注模式和静音时也会响。",
        docs="https://github.com/Finb/Bark", icon="phone", color="#ea580c",
        fields=(
            Field("url", "推送地址", "url", default="https://api.day.app",
                  placeholder="https://api.day.app/你的设备密钥", wide=True,
                  hint="粘贴 Bark App 首页带密钥的完整地址即可，密钥会自动拆出单独保存。"),
            Field("key", "设备密钥", "secret", required=True,
                  placeholder="也可以直接粘贴在上面的地址里", wide=True),
            Field("sound", "铃声", placeholder="留空则跟随 App，例如 minuet", wide=True,
                  hint="填 Bark App 铃声列表里的名字，自己导入的铃声也可以，不用加 .caf。"
                       "名字对不上时手机会响默认铃声，点“测试”就能试听。"),
            Field("volume", "音量", placeholder="0–10，留空为 5",
                  hint="重要提醒的音量，不跟随手机音量。0 为静音，10 最响。"),
        ),
        send=send_bark, normalize=_bark_normalize,
    ),
    Channel(
        id="ntfy", name="ntfy", tagline="开源，Android / 桌面", category="手机 App",
        description="开源推送服务，可以用公共的 ntfy.sh 或自建服务器。"
                    "iOS 上需要服务器配置 upstream 中转，并且手机要能连到服务器。",
        docs="https://docs.ntfy.sh/", icon="bell", color="#0d9488",
        fields=(
            Field("url", "服务器地址", "url", default="https://ntfy.sh",
                  placeholder="https://ntfy.sh", required=True),
            Field("topic", "Topic", placeholder="例如 pku-ddl-随机字符串", required=True,
                  hint="使用公共 ntfy.sh 时 topic 相当于密码，请取别人猜不到的名字。"),
            Field("token", "Access token（可选）", "secret", wide=True,
                  placeholder="服务器开启访问控制时需要"),
        ),
        send=send_ntfy,
    ),
    Channel(
        id="gotify", name="Gotify", tagline="自建，Android", category="手机 App",
        description="自建的推送服务器，配合 Gotify Android App 使用。在 Gotify 网页里新建一个应用，复制它的 token。",
        docs="https://gotify.net/docs/", icon="server", color="#2563eb",
        fields=(
            Field("url", "服务器地址", "url", placeholder="https://gotify.example.com",
                  required=True),
            Field("token", "应用 token", "secret", required=True),
        ),
        send=send_gotify,
    ),
    Channel(
        id="pushover", name="Pushover", tagline="iOS / Android，付费", category="手机 App",
        description="稳定的商业推送服务，iOS 和 Android 都有 App（一次性付费）。需要用户 key 和一个应用的 API token。",
        docs="https://pushover.net/api", icon="bell-ring", color="#7c3aed",
        fields=(
            Field("user_key", "User key", "secret", required=True),
            Field("app_token", "应用 API token", "secret", required=True),
        ),
        send=send_pushover,
    ),
    Channel(
        id="telegram", name="Telegram", tagline="Bot 消息", category="聊天软件",
        description="通过你自己的 Telegram Bot 发消息。用 @BotFather 创建 bot 得到 token，"
                    "先给 bot 发一条消息，再查出你的 chat ID。",
        docs="https://core.telegram.org/bots/api#sendmessage", icon="send", color="#0284c7",
        fields=(
            Field("bot_token", "Bot token", "secret", required=True),
            Field("chat_id", "Chat ID", placeholder="例如 123456789", required=True),
            Field("api", "API 地址（可选）", "url", default="https://api.telegram.org",
                  hint="服务器无法直连 Telegram 时，可以填反向代理地址。", wide=True),
        ),
        send=send_telegram,
    ),
    Channel(
        id="wecom", name="企业微信", tagline="群机器人", category="聊天软件",
        description="在企业微信群里添加机器人，把 Webhook 地址（或其中的 key）填在这里。个人也可以免费注册企业微信使用。",
        docs="https://developer.work.weixin.qq.com/document/path/91770", icon="briefcase", color="#ca8a04",
        fields=(
            Field("webhook", "Webhook 地址或 key", "secret", required=True, wide=True),
        ),
        send=send_wecom,
    ),
    Channel(
        id="dingtalk", name="钉钉", tagline="群机器人", category="聊天软件",
        description="钉钉群自定义机器人。安全设置推荐选“加签”并填写密钥；"
                    "选“自定义关键词”时，请把关键词设为“DDL”。",
        docs="https://open.dingtalk.com/document/robots/custom-robot-access", icon="zap", color="#0891b2",
        fields=(
            Field("webhook", "Webhook 地址或 access_token", "secret", required=True, wide=True),
            Field("secret", "加签密钥（可选）", "secret", wide=True, placeholder="SEC 开头"),
        ),
        send=send_dingtalk,
    ),
    Channel(
        id="feishu", name="飞书", tagline="群机器人", category="聊天软件",
        description="飞书群自定义机器人。开启签名校验时请填写密钥；"
                    "使用关键词校验时，请把关键词设为“DDL”。",
        docs="https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot", icon="feather", color="#059669",
        fields=(
            Field("webhook", "Webhook 地址", "secret", required=True, wide=True),
            Field("secret", "签名密钥（可选）", "secret", wide=True),
        ),
        send=send_feishu,
    ),
    Channel(
        id="discord", name="Discord", tagline="频道 Webhook", category="聊天软件",
        description="在 Discord 频道设置 → 整合 → Webhook 中创建，复制 Webhook URL。",
        docs="https://support.discord.com/hc/en-us/articles/228383668", icon="gamepad", color="#5865f2",
        fields=(
            Field("webhook", "Webhook URL", "secret", required=True, wide=True),
        ),
        send=send_discord, normalize=_url_secret("webhook", "Webhook URL"),
    ),
    Channel(
        id="serverchan", name="Server酱", tagline="推送到微信", category="微信推送",
        description="通过 Server酱 把消息推送到微信。支持 Turbo 版和 Server酱³ 的 SendKey。",
        docs="https://sct.ftqq.com/", icon="message", color="#65a30d",
        fields=(
            Field("sendkey", "SendKey", "secret", required=True, wide=True),
        ),
        send=send_serverchan,
    ),
    Channel(
        id="pushplus", name="PushPlus", tagline="推送到微信", category="微信推送",
        description="通过 PushPlus 公众号把消息推送到微信。填写你的 token；推送到群组时再填群组编码。",
        docs="https://www.pushplus.plus/doc/", icon="message-plus", color="#db2777",
        fields=(
            Field("token", "Token", "secret", required=True),
            Field("topic", "群组编码（可选）", placeholder="一对多推送时填写"),
        ),
        send=send_pushplus,
    ),
    Channel(
        id="webhook", name="Webhook", tagline="自定义 HTTP", category="通用",
        description="向任意地址 POST 一段 JSON，适合接入 n8n、Home Assistant 等自动化工具。"
                    "字段：source、title、body、urgent、click、test。",
        docs="", icon="code", color="#52525b",
        fields=(
            Field("url", "URL", "secret", required=True, wide=True,
                  placeholder="https://example.com/hook"),
        ),
        send=send_webhook, normalize=_url_secret("url", "URL"),
    ),
]}


def channel_setting_defaults() -> dict[str, str]:
    out = {}
    for c in CHANNELS.values():
        out[c.enabled_key] = "0"
        for f in c.fields:
            out[c.key(f.name)] = f.default
    return out


def channel_secret_keys() -> set[str]:
    return {c.key(f.name) for c in CHANNELS.values() for f in c.fields if f.kind == "secret"}


def apply_form(channel: Channel, form: dict, stored: dict) -> dict:
    """Turn a submitted push form into setting values for one channel.

    Secret fields are write-only: an empty value keeps what is stored, and a
    ``clear_<key>`` checkbox empties it. Raises ValueError on bad input.
    """
    v = {}
    for f in channel.fields:
        raw = (form.get(channel.key(f.name)) or "").strip()
        if f.kind == "bool":
            v[f.name] = "1" if raw == "1" else "0"
        elif f.kind == "secret":
            v[f.name] = raw  # stored value filled in below
        else:
            v[f.name] = raw or f.default
        if f.kind == "url" and v[f.name]:
            check_http_url(v[f.name], f.label)
    if channel.normalize:
        v = channel.normalize(v)
    for f in channel.fields:
        key = channel.key(f.name)
        if f.kind == "secret":
            if form.get(f"clear_{key}"):
                v[f.name] = ""
            elif not v[f.name]:
                v[f.name] = stored[key]
    out = {channel.key(k): val for k, val in v.items()}
    out[channel.enabled_key] = "1" if form.get(channel.enabled_key) == "1" else "0"
    return out
