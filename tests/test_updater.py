"""pku3b updates, against a local stand-in for the GitHub releases API."""

import io
import json
import tarfile
import threading
import zipfile
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote_plus

import pytest
from fakes import WINDOWS, place, script
from fastapi.testclient import TestClient

from pku_ddl import updater
from pku_ddl.config import Config
from pku_ddl.updater import UpdateError, is_newer, parse_version, probe
from pku_ddl.web import create_app

TARGET = "x86_64-unknown-linux-gnu"
FORK = "someone/pku3b"


def fake_binary(version="0.16.2", json_support=True) -> str:
    env = {"FAKE_PKU3B_VERSION": version}
    if not json_support:
        env["FAKE_PKU3B_NO_JSON"] = "1"
    return script(**env)


# These install a downloaded stand-in as data/bin/pku3b(.exe) and run it,
# which on Windows would take a real executable rather than a script.
installs = pytest.mark.skipif(WINDOWS, reason="needs a real executable on Windows")


def tarball(version, script, name="pku3b") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        data = script.encode()
        info = tarfile.TarInfo(f"pku3b-{version}-{TARGET}/{name}")
        info.size, info.mode = len(data), 0o755
        t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.fixture
def github():
    """Serves /repos/<repo>/releases/latest and /dl/<asset>. ``publish(version,
    program)`` sets the latest release of the repo updates come from (FORK);
    ``official(version)`` that of the official pku3b."""
    files: dict[str, bytes] = {}
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            body = files.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.end_headers()
            self.wfile.write(body or b"{}")

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def publish(version, program, asset_target=TARGET):
        asset = f"pku3b-{version}-{asset_target}.tar.gz"
        files[f"/dl/{asset}"] = tarball(version, program)
        files[f"/repos/{FORK}/releases/latest"] = json.dumps({
            "tag_name": version, "html_url": f"{base}/release/{version}",
            "published_at": "2026-12-20T08:00:00Z",
            "assets": [{"name": asset, "browser_download_url": f"{base}/dl/{asset}"}],
        }).encode()
        official(version)

    def official(version):
        files["/repos/sshwy/pku3b/releases/latest"] = json.dumps({
            "tag_name": version, "assets": []}).encode()

    publish.official = official
    yield base, publish, hits
    srv.shutdown()


@pytest.fixture(autouse=True)
def linux(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "platform_target", lambda: (TARGET, ".tar.gz"))
    # No pku3b on PATH, so only the managed copy (or PKU3B_BIN) is used.
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))


def make(tmp_path, api, pku3b_bin=""):
    cfg = Config(data_dir=tmp_path / "data", host="127.0.0.1", port=0, password="",
                 username="admin", pku3b_bin=pku3b_bin, timezone="Asia/Shanghai",
                 pku3b_timeout=30, github_api=api, pku3b_repo=FORK,
                 pku3b_upstream="sshwy/pku3b")
    app = create_app(cfg, start_loop=False)
    return TestClient(app), app.state.service


def test_versions():
    assert parse_version("pku3b 0.16.2\nbuild_target: x") == (0, 16, 2)
    assert is_newer("0.17.0", "0.16.2") and is_newer("0.16.10", "0.16.9")
    assert not is_newer("0.16.2", "0.16.2") and not is_newer(None, "0.16.2")
    assert is_newer("0.16.2", None)


def test_probe(tmp_path):
    good = place(tmp_path / "good", fake_binary("0.16.2"))
    assert probe(str(good)).ok and probe(str(good)).version == "0.16.2"
    old = probe(str(place(tmp_path / "old", fake_binary("0.16.2", json_support=False))))
    assert not old.ok and old.missing == ("a ls --json",)
    assert probe(str(tmp_path / "missing")).error == "找不到 pku3b"


@installs
def test_download_pku3b_on_first_run(tmp_path, github):
    api, publish, _ = github
    publish("0.17.0", fake_binary("0.17.0"))
    client, service = make(tmp_path, api)
    assert service.probe().error == "找不到 pku3b"
    html = client.get("/settings").text
    assert "pku3b 不可用" in html and "下载 pku3b" in html

    r = client.post("/update/install", follow_redirects=False)
    assert "已更新到 0.17.0" in unquote_plus(r.headers["location"])
    assert service.pku3b_bin == str(tmp_path / "data" / "bin" / "pku3b")
    assert service.probe().version == "0.17.0"
    # It fetched with the new binary right away.
    assert service.status()["fetched_at"] and service.assignments()
    assert "pku3b 0.17.0" in client.get("/settings").text


@installs
def test_incompatible_release_is_not_installed(tmp_path, github):
    api, publish, _ = github
    managed = place(tmp_path / "data" / "bin" / "pku3b", fake_binary("0.16.2"))
    publish("0.17.0", fake_binary("0.17.0", json_support=False))
    client, service = make(tmp_path, api)

    client.post("/update/check")
    assert "新版本 0.17.0" in client.get("/settings").text
    r = client.post("/update/install", follow_redirects=False)
    assert r.status_code == 303 and "err=" in r.headers["location"]
    assert service.probe().version == "0.16.2" and managed.exists()
    assert not (managed.parent / "pku3b.new").exists()
    assert "未通过检查" in client.get("/settings").text


@installs
def test_update_keeps_previous_binary(tmp_path, github):
    api, publish, _ = github
    managed = place(tmp_path / "data" / "bin" / "pku3b", fake_binary("0.16.2"))
    publish("0.17.0", fake_binary("0.17.0"))
    _, service = make(tmp_path, api)
    assert service.install_update() == "0.17.0"
    assert "0.16.2" in (managed.parent / "pku3b.old").read_text()
    with pytest.raises(UpdateError, match="已经是最新"):
        service.install_update()


def test_pku3b_bin_is_never_replaced(tmp_path, github):
    api, publish, _ = github
    own = place(tmp_path / "own-pku3b", fake_binary("0.16.2"))
    publish("0.17.0", fake_binary("0.17.0"))
    client, service = make(tmp_path, api, pku3b_bin=str(own))

    client.post("/update/check")
    html = client.get("/settings").text
    assert "新版本 0.17.0" in html and "PKU3B_BIN" in html and "/update/install" not in html
    with pytest.raises(UpdateError, match="PKU3B_BIN"):
        service.install_update()
    assert "0.16.2" in own.read_text()


@installs
def test_auto_update_follows_the_chosen_interval(tmp_path, github):
    api, publish, hits = github
    place(tmp_path / "data" / "bin" / "pku3b", fake_binary("0.16.2"))
    publish("0.17.0", fake_binary("0.17.0"))
    client, service = make(tmp_path, api)

    client.post("/settings/update", data={"pku3b_update_hours": "0"})  # off
    service.auto_update()
    assert hits == [] and service.probe().version == "0.16.2"

    client.post("/settings/update", data={"pku3b_update_hours": "6"})
    service.auto_update()
    assert service.probe().version == "0.17.0"
    checks = len(hits)
    service.auto_update()  # checked moments ago: no new request
    assert len(hits) == checks

    r = client.post("/settings/update", data={"pku3b_update_hours": "5"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    assert 'value="6" selected' in client.get("/settings").text


@installs
def test_auto_update_checks_hourly_while_fetching_fails(tmp_path, github):
    api, publish, hits = github
    place(tmp_path / "data" / "bin" / "pku3b", fake_binary("0.16.2"))
    publish("0.16.2", fake_binary("0.16.2"))
    client, service = make(tmp_path, api)
    client.post("/settings/update", data={"pku3b_update_hours": "168"})
    two_hours_ago = (datetime.now(UTC) - timedelta(hours=2)).isoformat()

    service.store.set_state("update", {"attempted_at": two_hours_ago})
    service.auto_update()  # fetching works: wait the full week
    assert hits == []

    service.store.set_state("fetch_error", "pku3b 退出码 1：")
    publish("0.17.0", fake_binary("0.17.0"))
    service.auto_update()
    assert service.probe().version == "0.17.0"


@installs
def test_official_release_not_yet_built(tmp_path, github):
    api, publish, _ = github
    place(tmp_path / "data" / "bin" / "pku3b", fake_binary("0.17.0"))
    publish("0.17.0", fake_binary("0.17.0"))
    publish.official("0.17.1")
    client, _ = make(tmp_path, api)
    client.post("/update/check")
    html = client.get("/settings").text
    assert "官方最新为 0.17.1" in html and "几小时内自动构建好" in html
    assert "/update/install" not in html  # nothing installable yet


def test_no_build_for_this_platform(tmp_path, github, monkeypatch):
    api, publish, _ = github
    publish("0.17.0", fake_binary("0.17.0"))
    monkeypatch.setattr(updater, "platform_target", lambda: None)
    _, service = make(tmp_path, api)
    with pytest.raises(UpdateError, match="没有适合本机"):
        service.install_update()


def test_github_unreachable(tmp_path):
    client, service = make(tmp_path, "http://127.0.0.1:9")
    r = client.post("/update/check", follow_redirects=False)
    assert "err=" in r.headers["location"]
    assert service.update_info()["error"].startswith("检查更新失败：连不上 GitHub")


def test_no_release_yet(tmp_path, github):
    api, _, _ = github
    client, _ = make(tmp_path, api)
    client.post("/update/check")
    html = client.get("/settings").text
    assert f"检查更新失败：GitHub 上的 {FORK} 还没有发布任何版本" in html
    assert "HTTP 404" not in html


def test_failed_check_keeps_the_time_of_the_last_good_one(tmp_path, github):
    api, publish, _ = github
    client, service = make(tmp_path, api)
    publish("0.17.0", fake_binary("0.17.0"))
    client.post("/update/check")
    info = service.store.get_state("update")
    two_hours_ago = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    service.store.set_state("update", {**info, "checked_at": two_hours_ago})
    service.pku3b.api = "http://127.0.0.1:9"
    client.post("/update/check")
    html = client.get("/settings").text
    assert "最新可用版本是" in html and "2 小时前检查" in html
    assert "检查更新失败：连不上 GitHub" in html


def test_extract_reads_only_the_binary():
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as z:
        z.writestr("pku3b-1.0.0-x/README.md", "hi")
        z.writestr("pku3b-1.0.0-x/pku3b.exe", "MZ binary")
    assert updater._extract(zbuf.getvalue(), "pku3b.exe") == b"MZ binary"
    assert updater._extract(tarball("1.0.0", "bin"), "pku3b") == b"bin"
    with pytest.raises(UpdateError, match="没有找到"):
        updater._extract(tarball("1.0.0", "bin", name="other"), "pku3b")
    with pytest.raises(UpdateError, match="不是有效的压缩包"):
        updater._extract(b"not an archive", "pku3b")


@installs
def test_newer_system_pku3b_wins_over_old_download(tmp_path, monkeypatch):
    system_dir = tmp_path / "system-bin"
    place(system_dir / "pku3b", fake_binary("0.18.0"))
    monkeypatch.setenv("PATH", str(system_dir))
    managed = place(tmp_path / "data" / "bin" / "pku3b", fake_binary("0.17.0"))
    _, service = make(tmp_path, "http://127.0.0.1:9")
    assert service.pku3b_bin == str(system_dir / "pku3b") and not managed.exists()


@installs
def test_newer_download_is_kept(tmp_path, monkeypatch):
    system_dir = tmp_path / "system-bin"
    place(system_dir / "pku3b", fake_binary("0.16.2"))
    monkeypatch.setenv("PATH", str(system_dir))
    managed = place(tmp_path / "data" / "bin" / "pku3b", fake_binary("0.17.0"))
    _, service = make(tmp_path, "http://127.0.0.1:9")
    assert service.pku3b_bin == str(managed)
