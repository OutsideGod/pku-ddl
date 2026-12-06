"""Each platform builds the request its API expects."""
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from pku_ddl import channels
from pku_ddl.channels import CHANNELS, apply_form, serverchan_url
from pku_ddl.notifier import Notice, PushError

N = Notice(title="DDL 还剩 30分钟 · 作业", body="课程\n截止 12-06 周日 23:59",
           urgent=True, click="https://ddl.example/")


@pytest.fixture
def sent(monkeypatch):
    calls = []

    def fake(url, data, content_type, headers=None, timeout=15):
        body = (json.loads(data) if content_type.startswith("application/json")
                else {k: v[0] for k, v in parse_qs(data.decode()).items()})
        calls.append({"url": url, "body": body, "headers": headers or {}})
        return b"{}"

    monkeypatch.setattr(channels, "_request", fake)
    return calls


def settings_for(cid, **values):
    s = {c.enabled_key: "0" for c in CHANNELS.values()}
    for c in CHANNELS.values():
        for f in c.fields:
            s[c.key(f.name)] = f.default
    s[CHANNELS[cid].enabled_key] = "1"
    s.update({CHANNELS[cid].key(k): v for k, v in values.items()})
    return s


def deliver(cid, **values):
    CHANNELS[cid].deliver(settings_for(cid, **values), N)


def test_gotify(sent):
    deliver("gotify", url="https://g.example", token="tok")
    c = sent[0]
    assert c["url"] == "https://g.example/message"
    assert c["headers"]["X-Gotify-Key"] == "tok"
    assert c["body"]["priority"] == 8


def test_pushover(sent):
    deliver("pushover", user_key="u", app_token="a")
    c = sent[0]
    assert c["url"] == "https://api.pushover.net/1/messages.json"
    assert c["body"] == {"token": "a", "user": "u", "title": N.title, "message": N.body,
                         "priority": "1", "url": N.click}


def test_telegram(sent):
    deliver("telegram", bot_token="123:abc", chat_id="42")
    c = sent[0]
    assert c["url"] == "https://api.telegram.org/bot123:abc/sendMessage"
    assert c["body"]["chat_id"] == "42"
    assert N.title in c["body"]["text"] and N.click in c["body"]["text"]


def test_serverchan_urls(sent):
    assert serverchan_url("SCT123abc") == "https://sctapi.ftqq.com/SCT123abc.send"
    assert serverchan_url("sctp4567tXYZ") == "https://4567.push.ft07.com/send/sctp4567tXYZ.send"
    deliver("serverchan", sendkey="SCTkey")
    assert sent[0]["body"]["title"] == N.title


def test_pushplus(sent):
    deliver("pushplus", token="t", topic="")
    c = sent[0]
    assert c["url"] == "https://www.pushplus.plus/send"
    assert c["body"]["token"] == "t" and "topic" not in c["body"]


def test_wecom_key_or_url(sent):
    deliver("wecom", webhook="abc")
    assert sent[0]["url"] == "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc"
    deliver("wecom", webhook="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=zzz")
    assert sent[1]["url"].endswith("key=zzz")
    assert sent[0]["body"]["msgtype"] == "text"


def test_dingtalk_signing(sent):
    deliver("dingtalk", webhook="tok", secret="SECxyz")
    q = parse_qs(urlsplit(sent[0]["url"]).query)
    assert q["access_token"] == ["tok"] and "sign" in q and "timestamp" in q


def test_feishu_signing(sent):
    deliver("feishu", webhook="https://open.feishu.cn/open-apis/bot/v2/hook/x", secret="s")
    b = sent[0]["body"]
    assert b["msg_type"] == "text" and "sign" in b and "timestamp" in b


def test_discord_and_webhook(sent):
    deliver("discord", webhook="https://discord.example/hook")
    assert "content" in sent[0]["body"]
    deliver("webhook", url="https://hook.example/x")
    assert sent[1]["body"]["source"] == "pku-ddl" and sent[1]["body"]["urgent"] is True


def test_api_error_in_json_body(monkeypatch):
    monkeypatch.setattr(channels, "_request",
                        lambda *a, **k: b'{"errcode": 93000, "errmsg": "invalid webhook url"}')
    with pytest.raises(PushError, match="invalid webhook url"):
        deliver("wecom", webhook="abc")


def test_missing_required_field():
    with pytest.raises(PushError, match="还没有填写"):
        CHANNELS["telegram"].deliver(settings_for("telegram", bot_token="x"), N)


def test_apply_form_secrets_and_validation():
    c = CHANNELS["gotify"]
    stored = settings_for("gotify", url="https://g.example", token="old")
    out = apply_form(c, {"gotify_url": "https://g2.example", "gotify_enabled": "1"}, stored)
    assert out == {"gotify_url": "https://g2.example", "gotify_token": "old", "gotify_enabled": "1"}
    out = apply_form(c, {"gotify_url": "https://g2.example", "clear_gotify_token": "1"}, stored)
    assert out["gotify_token"] == "" and out["gotify_enabled"] == "0"
    with pytest.raises(ValueError):
        apply_form(c, {"gotify_url": "g.example"}, stored)


def test_bark_sound_is_sent_for_every_push(sent):
    deliver("bark", key="K", sound="")
    assert "sound" not in sent[-1]["body"]
    deliver("bark", key="K", sound="我的闹钟")
    assert sent[-1]["body"]["sound"] == "我的闹钟"
    assert sent[-1]["body"]["level"] == "critical" and "call" not in sent[-1]["body"]
    CHANNELS["bark"].deliver(settings_for("bark", key="K", sound="我的闹钟"),
                             Notice(title="t", body="b", test=True))
    assert sent[-1]["body"]["sound"] == "我的闹钟" and sent[-1]["body"]["level"] == "critical"


def test_bark_custom_sound_names():
    c = CHANNELS["bark"]
    stored = settings_for("bark", key="K")
    form = {"bark_url": "https://api.day.app"}
    for typed, saved in [("  Wake Up 2.caf ", "Wake Up 2"), ("闹钟-最后提醒", "闹钟-最后提醒"),
                         ("minuet", "minuet"), ("", "")]:
        assert apply_form(c, {**form, "bark_sound": typed}, stored)["bark_sound"] == saved
    for bad in ("a/b", "x" * 65):
        with pytest.raises(ValueError):
            apply_form(c, {**form, "bark_sound": bad}, stored)


def test_bark_volume(sent):
    deliver("bark", key="K", volume="")
    assert "volume" not in sent[-1]["body"]
    deliver("bark", key="K", volume="7")
    assert sent[-1]["body"]["volume"] == 7
    c = CHANNELS["bark"]
    stored = settings_for("bark", key="K")
    form = {"bark_url": "https://api.day.app"}
    for typed, saved in [(" 7 ", "7"), ("0", "0"), ("10", "10"), ("07", "7"), ("", "")]:
        assert apply_form(c, {**form, "bark_volume": typed}, stored)["bark_volume"] == saved
    for bad in ("11", "-1", "5.5", "响"):
        with pytest.raises(ValueError):
            apply_form(c, {**form, "bark_volume": bad}, stored)


def test_unexpected_send_errors_become_push_errors(monkeypatch):
    import http.client

    from pku_ddl.notifier import PushError

    def boom(*a, **k):
        raise http.client.IncompleteRead(b"")
    monkeypatch.setattr(channels.urllib.request, "urlopen", boom)
    with pytest.raises(PushError, match="连接失败"):
        CHANNELS["bark"].deliver(settings_for("bark", key="K"), Notice(title="t", body="b"))

    # A malformed stored address must not leak into the message or crash the loop.
    with pytest.raises(PushError, match="地址格式不正确"):
        CHANNELS["discord"].deliver(settings_for("discord", webhook="hooks/secret-token"),
                                    Notice(title="t", body="b"))


def test_url_secrets_are_checked_on_save():
    c = CHANNELS["webhook"]
    stored = settings_for("webhook", url="https://saved.example/hook")
    with pytest.raises(ValueError):
        apply_form(c, {"webhook_url": "example.com/hook"}, stored)
    assert apply_form(c, {"webhook_url": ""}, stored)["webhook_url"] == "https://saved.example/hook"


def test_secrets_are_masked_in_errors(monkeypatch):
    def reject(*a, **k):
        raise PushError('HTTP 400：failed to get [DemoKey123] device token')
    monkeypatch.setattr(channels, "_request", reject)
    with pytest.raises(PushError) as e:
        CHANNELS["bark"].deliver(settings_for("bark", key="DemoKey123"), Notice(title="t", body="b"))
    assert "DemoKey123" not in str(e.value) and "[•••]" in str(e.value)
