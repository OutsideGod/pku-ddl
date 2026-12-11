import json
import threading
from datetime import UTC
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fakes import WINDOWS, place, script
from fastapi.testclient import TestClient

from pku_ddl.config import Config
from pku_ddl.web import create_app


@pytest.fixture
def ntfy():
    """A tiny fake ntfy server that records published JSON messages."""
    received = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append({"path": self.path,
                             "auth": self.headers.get("Authorization"),
                             **json.loads(body)})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", received
    srv.shutdown()


def make_client(tmp_path, monkeypatch, password=""):
    from datetime import datetime
    monkeypatch.setenv("FAKE_PKU3B_BASE", datetime.now(UTC).isoformat())
    wrapper = place(tmp_path / "pku3b", script())
    cfg = Config(data_dir=tmp_path / "data", host="127.0.0.1", port=0,
                 password=password, username="admin", pku3b_bin=str(wrapper),
                 timezone="Asia/Shanghai", pku3b_timeout=30)
    app = create_app(cfg, start_loop=False)
    return TestClient(app), app.state.service


def test_full_cycle(tmp_path, monkeypatch, ntfy):
    url, received = ntfy
    client, service = make_client(tmp_path, monkeypatch)

    r = client.post("/settings/push", data={
        "ntfy_url": url, "ntfy_topic": "t", "ntfy_token": "tk_secret",
        "ntfy_enabled": "1",
    }, follow_redirects=False)
    assert r.status_code == 303

    # The token is never echoed back.
    page = client.get("/settings").text
    assert "tk_secret" not in page and "已保存" in page

    client.post("/refresh")
    assert len(received) == 1
    assert received[0]["topic"] == "t"
    assert received[0]["auth"] == "Bearer tk_secret"
    assert "第十二周作业" in received[0]["title"]

    # A second run does not repeat the reminder.
    service.run_once()
    assert len(received) == 1

    html = client.get("/").text
    assert "第十二周作业" in html and "Lab 5" in html
    api = client.get("/api/deadlines").json()
    assert api["pending"] == 4
    assert api["within_24h"] == 2
    assert api["next_title"] == "第十二周作业"


def test_fetch_error_keeps_snapshot(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path, monkeypatch)
    client.post("/refresh")
    monkeypatch.setenv("FAKE_PKU3B_FAIL", "1")
    client.post("/refresh")
    html = client.get("/").text
    assert "抓取失败" in html and "登录失败" in html
    assert "Lab 5" in html  # previous data still shown


def test_settings_validation(tmp_path, monkeypatch):
    client, service = make_client(tmp_path, monkeypatch)
    r = client.post("/settings/rules", data={"thresholds_hours": "abc",
                                             "interval_minutes": "15"})
    assert "err=" in str(r.url)
    r = client.post("/settings/push", data={"ntfy_url": "ftp://x"})
    assert "err=" in str(r.url)
    # Rules are normalised: sorted descending, de-duplicated.
    client.post("/settings/rules", data={"thresholds_hours": "1, 24，5, 5",
                                         "interval_minutes": "30"})
    assert service.store.get_setting("thresholds_hours") == "24, 5, 1"
    assert service.store.get_setting("interval_minutes") == "30"


def test_cross_origin_post_rejected(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path, monkeypatch)
    r = client.post("/refresh", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_password(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path, monkeypatch, password="pw")
    assert client.get("/").status_code == 401
    assert client.get("/api/deadlines").status_code == 401
    assert client.get("/healthz").status_code == 200
    assert client.get("/", auth=("admin", "pw")).status_code == 200
    assert client.get("/", auth=("admin", "nope")).status_code == 401


def test_account_update(tmp_path, monkeypatch):
    state = tmp_path / "fake-state"
    state.mkdir()
    monkeypatch.setenv("FAKE_PKU3B_STATE", str(state))
    client, _ = make_client(tmp_path, monkeypatch)
    assert "尚未登录" in client.get("/settings").text

    secret = "s3cret-密码 with space"
    r = client.post("/account", data={"username": "2300012345", "password": secret})
    assert "登录并抓取成功" in r.text
    assert "2300012345" in r.text
    assert json.loads((state / "cred.json").read_text())["password"] == secret
    assert "Lab 5" in client.get("/").text

    # The password is never shown on any page or kept in pku-ddl's own data.
    for page in ("/", "/settings", "/api/deadlines"):
        assert secret not in client.get(page).text
    for f in (tmp_path / "data").iterdir():
        assert secret.encode() not in f.read_bytes()

    r = client.post("/account", data={"username": "2300012345", "password": "wrong"})
    assert "登录或抓取失败" in r.text and "用户名或密码错误" in r.text


def test_account_validation(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path, monkeypatch)
    for data in ({"username": "", "password": "x"},
                 {"username": "a b", "password": "x"},
                 {"username": "2300012345", "password": ""},
                 {"username": "2300012345", "password": "a\nb"}):
        r = client.post("/account", data=data)
        assert "err=" in str(r.url), data
    r = client.post("/account", data={"username": "1", "password": "x"},
                    headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_bark_and_ntfy_together(tmp_path, monkeypatch, ntfy):
    url, received = ntfy
    client, service = make_client(tmp_path, monkeypatch)
    # Pasting the URL the Bark app shows stores the key separately.
    client.post("/settings/push", data={
        "bark_enabled": "1", "bark_url": f"{url}/DeviceKey123/",
        "ntfy_enabled": "1", "ntfy_url": url, "ntfy_topic": "t",
    })
    page = client.get("/settings").text
    assert "DeviceKey123" not in page
    assert service.store.get_setting("bark_url") == url

    client.post("/refresh")
    bark = [m for m in received if m["path"] == "/push"]
    ntfy_msgs = [m for m in received if m["path"] == "/"]
    assert len(bark) == 1 and len(ntfy_msgs) == 1
    assert bark[0]["device_key"] == "DeviceKey123"
    assert bark[0]["level"] == "critical"
    assert bark[0]["group"] == "PKU DDL"
    assert "第十二周作业" in bark[0]["title"] and "DDL" in bark[0]["title"]

    # Saving again with an empty key field keeps the key...
    client.post("/settings/push", data={"bark_enabled": "1", "bark_url": url})
    assert service.store.get_setting("bark_key") == "DeviceKey123"
    # ...pasting a URL with a new key replaces it...
    client.post("/settings/push", data={"bark_enabled": "1", "bark_url": f"{url}/NewKey/"})
    assert service.store.get_setting("bark_key") == "NewKey"
    # ...and the clear checkbox removes it.
    client.post("/settings/push", data={"bark_url": url, "clear_bark_key": "1"})
    assert service.store.get_setting("bark_key") == ""
    assert service.store.get_setting("bark_enabled") == "0"


def test_save_and_test_button(tmp_path, monkeypatch, ntfy):
    url, received = ntfy
    client, service = make_client(tmp_path, monkeypatch)
    r = client.post("/settings/push", data={
        "action": "test:bark", "active": "bark",
        "bark_url": f"{url}/K1/",
    })
    assert "测试推送已发送" in r.text
    assert received[-1]["level"] == "critical"
    assert service.store.get_setting("bark_key") == "K1"  # saved first
    r = client.post("/settings/push", data={"action": "test:gotify"})
    assert "Gotify 测试推送失败" in r.text and "还没有填写" in r.text


def test_failed_channel_retries_without_repeating_other(tmp_path, monkeypatch, ntfy):
    url, received = ntfy
    client, service = make_client(tmp_path, monkeypatch)
    client.post("/settings/push", data={
        "bark_enabled": "1", "bark_url": "http://127.0.0.1:9/K/",  # nothing listens
        "ntfy_enabled": "1", "ntfy_url": url, "ntfy_topic": "t",
    })
    client.post("/refresh")
    assert len(received) == 1
    assert "Bark" in service.status()["notify_error"]
    service.run_once()
    assert len(received) == 1  # ntfy not repeated


def test_settings_page_lists_every_channel(tmp_path, monkeypatch):
    from pku_ddl.channels import CHANNELS
    client, _ = make_client(tmp_path, monkeypatch)
    html = client.get("/settings").text
    for c in CHANNELS.values():
        assert f'id="panel-{c.id}"' in html
    # Enabled-but-incomplete channels are flagged.
    client.post("/settings/push", data={"gotify_enabled": "1"})
    assert "暂时不会发送" in client.get("/settings").text


def test_index_groups_and_stats(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path, monkeypatch)
    client.post("/refresh")
    html = client.get("/").text
    for heading in ("已截止未提交", "7 天内", "没有截止时间", "已完成"):
        assert heading in html
    assert "下一个截止" in html
    # No external resources are loaded by the page.
    assert "https://" not in html.split("<body>")[0]


def test_removed_bark_settings_are_cleaned_up(tmp_path):
    import sqlite3

    from pku_ddl.store import Store
    db = tmp_path / "data" / "pku-ddl.sqlite3"
    Store(db)
    con = sqlite3.connect(db)
    con.executemany("INSERT INTO settings (key, value) VALUES (?, ?)",
                    [("bark_critical", "1"), ("bark_final_hour", "call"), ("bark_sound", "alarm")])
    con.commit()
    Store(db)
    left = dict(con.execute("SELECT key, value FROM settings").fetchall())
    con.close()
    assert left == {"bark_sound": "alarm"}


def test_bark_sound_is_a_plain_input(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path, monkeypatch)
    html = client.get("/settings").text
    assert 'id="bark_sound" name="bark_sound" value=""' in html
    assert "<datalist" not in html and "<details class=\"advanced\"" not in html
    client.post("/settings/push", data={"bark_url": "https://api.day.app", "bark_sound": "我的闹钟.caf"})
    assert 'name="bark_sound" value="我的闹钟"' in client.get("/settings").text


def test_loop_survives_unexpected_errors(tmp_path, monkeypatch):
    _, service = make_client(tmp_path, monkeypatch)

    def broken(items):
        raise RuntimeError("bug")
    monkeypatch.setattr(service, "notify", broken)
    service.run_once()  # must not raise
    assert "意外错误" in service.status()["fetch_error"]


def test_origin_may_match_public_url(tmp_path, monkeypatch):
    monkeypatch.setenv("PKU_DDL_PUBLIC_URL", "https://ddl.example.org")
    client, _ = make_client(tmp_path, monkeypatch)
    ok = client.post("/settings/rules", data={"thresholds_hours": "5", "interval_minutes": "15",
                                              "public_url": "https://ddl.example.org"},
                     headers={"origin": "https://ddl.example.org"}, follow_redirects=False)
    assert ok.status_code == 303
    bad = client.post("/settings/rules", data={"thresholds_hours": "5"},
                      headers={"origin": "https://evil.example"}, follow_redirects=False)
    assert bad.status_code == 403
    no_origin = client.post("/settings/rules", data={"thresholds_hours": "5"},
                            headers={"sec-fetch-site": "cross-site"}, follow_redirects=False)
    assert no_origin.status_code == 403


@pytest.mark.skipif(WINDOWS, reason="file modes are a POSIX feature")
def test_database_is_private(tmp_path, monkeypatch):
    make_client(tmp_path, monkeypatch)
    assert (tmp_path / "data" / "pku-ddl.sqlite3").stat().st_mode & 0o077 == 0


def test_no_reminder_for_work_submitted_since_the_cache(tmp_path, monkeypatch, ntfy):
    url, received = ntfy
    client, service = make_client(tmp_path, monkeypatch)
    client.post("/settings/push", data={"ntfy_url": url, "ntfy_topic": "t", "ntfy_enabled": "1"})
    monkeypatch.setenv("FAKE_PKU3B_SUBMITTED", "a1")  # a1 is due, but already submitted

    service.run_once()  # the cached list says a1 is open; the fresh one says it is done
    assert received == []
    assert next(a for a in service.assignments() if a.id == "a1").completed

    monkeypatch.delenv("FAKE_PKU3B_SUBMITTED")
    service.run_once()
    assert len(received) == 1 and "第十二周作业" in received[0]["title"]


def test_refresh_waits_for_a_running_check(tmp_path, monkeypatch):
    import threading
    import time
    client, service = make_client(tmp_path, monkeypatch)
    service._run_lock.acquire()  # a background check is running
    threading.Thread(target=lambda: (time.sleep(0.3), service._run_lock.release())).start()
    r = client.post("/refresh", follow_redirects=False)
    assert "msg=" in r.headers["location"] and service.status()["fetched_at"]


def test_pages_cannot_be_framed(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path, monkeypatch)
    r = client.get("/settings")
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_wakes_up_when_the_next_reminder_is_due(tmp_path, monkeypatch, ntfy):
    url, _ = ntfy
    client, service = make_client(tmp_path, monkeypatch)
    client.post("/settings/rules", data={"thresholds_hours": "3", "interval_minutes": "60"})
    client.post("/refresh")
    assert service.seconds_to_next_run() == 3600  # no channel enabled
    client.post("/settings/push", data={"ntfy_url": url, "ntfy_topic": "t", "ntfy_enabled": "1"})
    # a1 is due in 3h20m: its 3-hour reminder is 20 minutes away.
    assert 19 * 60 < service.seconds_to_next_run() <= 20 * 60 + 1


def test_reminds_when_the_check_fails(tmp_path, monkeypatch, ntfy):
    # The password stopped working: the cached list still loads, the check
    # that bypasses the cache does not. The reminder must still go out.
    url, received = ntfy
    client, service = make_client(tmp_path, monkeypatch)
    client.post("/settings/push", data={"ntfy_url": url, "ntfy_topic": "t", "ntfy_enabled": "1"})
    monkeypatch.setenv("FAKE_PKU3B_FORCE_FAIL", "1")
    service.run_once()
    assert len(received) == 1 and "第十二周作业" in received[0]["title"]
    assert "登录失败" in received[0]["message"]
    assert service.status()["fetch_error"]
    service.run_once()
    assert len(received) == 1  # not repeated


def test_reminds_from_a_recent_snapshot_when_pku3b_fails(tmp_path, monkeypatch, ntfy):
    url, received = ntfy
    client, service = make_client(tmp_path, monkeypatch)
    client.post("/refresh")  # a snapshot, before any channel is set up
    client.post("/settings/push", data={"ntfy_url": url, "ntfy_topic": "t", "ntfy_enabled": "1"})
    monkeypatch.setenv("FAKE_PKU3B_FAIL", "1")
    service.run_once()
    assert len(received) == 1 and "登录失败" in received[0]["message"]

    # Too old a snapshot is not reminded from.
    from datetime import datetime, timedelta
    service.store.set_state("fetched_at", (datetime.now(UTC) - timedelta(hours=25)).isoformat())
    service.store.set_state("assignments", [])
    assert service._recent_snapshot() is None
