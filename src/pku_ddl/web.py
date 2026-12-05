"""Web page, settings form and JSON API."""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import __version__
from .channels import CHANNELS, apply_form, check_http_url
from .config import Config
from .notifier import PushError, parse_thresholds
from .service import Service
from .store import Store
from .updater import UPDATE_INTERVALS, UpdateError
from .view import build_board, relative_time

HERE = Path(__file__).parent


def create_app(cfg: Config, start_loop: bool = True) -> FastAPI:
    store = Store(cfg.db_path)
    service = Service(cfg, store)
    tz = ZoneInfo(cfg.timezone)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(service.loop()) if start_loop else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="pku-ddl", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None)
    app.state.service = service

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        # The settings forms must not be framed by other sites (clickjacking).
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")

    # -- auth & CSRF ------------------------------------------------------
    basic = HTTPBasic(auto_error=False)

    def auth(creds: HTTPBasicCredentials | None = Depends(basic)):
        if not cfg.password:
            return
        ok = creds is not None and secrets.compare_digest(
            creds.username.encode(), cfg.username.encode()
        ) & secrets.compare_digest(creds.password.encode(), cfg.password.encode())
        if not ok:
            raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})

    def same_origin(request: Request):
        """Reject cross-site form posts. Browsers send Origin on POST; it must
        match the Host header, or the configured public URL when a reverse
        proxy rewrites Host."""
        origin = request.headers.get("origin")
        if request.headers.get("sec-fetch-site") == "cross-site" and not origin:
            origin = "null"
        if not origin:
            return
        allowed = {request.headers.get("host", "")}
        public_url = store.get_setting("public_url")
        if public_url:
            allowed.add(urlsplit(public_url).netloc)
        if urlsplit(origin).netloc not in allowed:
            raise HTTPException(
                403, "请求来源与本页地址不一致，已拒绝。通过反向代理访问时，请让代理保留 Host 头，"
                     "或用环境变量 PKU_DDL_PUBLIC_URL 设置你访问用的地址。")

    # -- helpers ----------------------------------------------------------
    def redirect(path: str, anchor: str = "", **query: str) -> RedirectResponse:
        url = f"{path}?{urlencode(query)}" if query else path
        if anchor:
            url += "#" + anchor
        return RedirectResponse(url, status_code=303)

    def board():
        return build_board(service.assignments(), datetime.now(UTC), tz)

    def render(request: Request, name: str, **ctx):
        st = service.status()
        now = datetime.now(UTC)
        ctx.update(
            status=st,
            updated=relative_time(st["fetched_at"], now),
            version=__version__,
            page=name.removesuffix(".html"),
            msg=request.query_params.get("msg", "")[:500],
            err=request.query_params.get("err", "")[:2000],
        )
        return templates.TemplateResponse(request, name, ctx)

    # -- pages ------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(auth)])
    def index(request: Request):
        return render(request, "index.html", b=board())

    @app.post("/refresh", dependencies=[Depends(auth), Depends(same_origin)])
    async def refresh():
        if not await asyncio.to_thread(service.run_once, True, True):
            return redirect("/", err="后台检查一直没有结束，请稍后再试")
        if service.status()["fetch_error"]:
            return redirect("/", err="刷新失败，详情见上方")
        return redirect("/", msg="已刷新")

    @app.get("/settings", response_class=HTMLResponse, dependencies=[Depends(auth)])
    async def settings_page(request: Request):
        s = store.settings()
        username = await asyncio.to_thread(service.username)
        upd = await asyncio.to_thread(service.update_info)
        now = datetime.now(UTC)
        upd["checked"] = relative_time(upd.get("checked_at"), now)
        upd["attempted"] = relative_time(upd.get("attempted_at"), now)
        upd["published_date"] = (upd.get("published_at") or "")[:10]
        channels = [
            {
                "c": c,
                "enabled": s[c.enabled_key] == "1",
                "missing": c.missing(s),
                "values": {f.name: ("" if f.kind == "secret" else s[c.key(f.name)])
                           for f in c.fields},
                "secret_set": {f.name: bool(s[c.key(f.name)])
                               for f in c.fields if f.kind == "secret"},
            }
            for c in CHANNELS.values()
        ]
        return render(request, "settings.html", s=s, channels=channels,
                      enabled=[ch["c"] for ch in channels if ch["enabled"]],
                      threshold_presets=[48, 24, 12, 5, 3, 1],
                      interval_options=[5, 10, 15, 30, 60, 120],
                      cfg=cfg, username=username, upd=upd,
                      update_intervals=UPDATE_INTERVALS)

    @app.post("/account", dependencies=[Depends(auth), Depends(same_origin)])
    async def save_account(username: str = Form(""), password: str = Form("")):
        username = username.strip()
        if not username or len(username) > 32 or any(c.isspace() for c in username):
            return redirect("/settings", "account", err="学号格式不正确")
        if not password:
            return redirect("/settings", "account", err="请输入密码")
        if "\n" in password or "\r" in password:
            return redirect("/settings", "account", err="密码不能包含换行")
        err = await asyncio.to_thread(service.update_account, username, password)
        if err:
            return redirect("/settings", "account", err=err)
        return redirect("/settings", "account", msg="账号已保存，登录并抓取成功")

    @app.post("/settings/push", dependencies=[Depends(auth), Depends(same_origin)])
    async def save_push(request: Request):
        form = await request.form()
        action = str(form.get("action") or "save")
        active = str(form.get("active") or "")
        anchor = f"push-{active}" if active in CHANNELS else "push"
        stored = store.settings()
        values = {}
        try:
            for c in CHANNELS.values():
                values.update(apply_form(c, form, stored))
        except ValueError as e:
            return redirect("/settings", anchor, err=str(e))
        store.set_settings(values)
        service.wake()
        if action.startswith("test:"):
            channel = action.removeprefix("test:")
            name = CHANNELS[channel].name if channel in CHANNELS else channel
            try:
                await asyncio.to_thread(service.send_test, channel)
            except PushError as e:
                return redirect("/settings", f"push-{channel}",
                                err=f"已保存，但 {name} 测试推送失败：{e}")
            return redirect("/settings", f"push-{channel}",
                            msg=f"已保存，{name} 测试推送已发送")
        return redirect("/settings", anchor, msg="推送设置已保存")

    @app.post("/settings/rules", dependencies=[Depends(auth), Depends(same_origin)])
    def save_rules(
        thresholds_hours: str = Form("5"),
        interval_minutes: str = Form("15"),
        public_url: str = Form(""),
    ):
        try:
            parse_thresholds(thresholds_hours)
            interval = int(interval_minutes)
            if not 1 <= interval <= 1440:
                raise ValueError("检查间隔需在 1 到 1440 分钟之间")
            if public_url.strip():
                check_http_url(public_url, "页面地址")
        except ValueError as e:
            return redirect("/settings", "rules", err=str(e))
        store.set_settings({
            "thresholds_hours": ", ".join(
                f"{m / 60:g}" for m in sorted(parse_thresholds(thresholds_hours), reverse=True)
            ),
            "interval_minutes": str(interval),
            "public_url": public_url.strip(),
        })
        service.wake()
        return redirect("/settings", "rules", msg="提醒规则已保存")

    # -- pku3b updates ----------------------------------------------------
    @app.post("/update/check", dependencies=[Depends(auth), Depends(same_origin)])
    async def update_check():
        try:
            release = await asyncio.to_thread(service.check_update)
        except UpdateError as e:
            return redirect("/settings", "update", err=f"检查更新失败：{e}")
        if (await asyncio.to_thread(service.update_info))["available"]:
            return redirect("/settings", "update", msg=f"pku3b {release.version} 已发布")
        return redirect("/settings", "update", msg=f"pku3b 已是最新版本 {release.version}")

    @app.post("/update/install", dependencies=[Depends(auth), Depends(same_origin)])
    async def update_install():
        try:
            version = await asyncio.to_thread(service.install_update)
        except UpdateError as e:
            return redirect("/settings", "update", err=f"更新失败：{e}")
        return redirect("/settings", "update", msg=f"pku3b 已更新到 {version}")

    @app.post("/settings/update", dependencies=[Depends(auth), Depends(same_origin)])
    def save_update(pku3b_update_hours: str = Form("24")):
        choices = dict(UPDATE_INTERVALS)
        hours = int(pku3b_update_hours) if pku3b_update_hours.isdigit() else -1
        if hours not in choices:
            return redirect("/settings", "update", err="请选择检查间隔")
        store.set_settings({"pku3b_update_hours": str(hours)})
        return redirect("/settings", "update",
                        msg="已关闭自动更新" if hours == 0 else f"自动更新：{choices[hours]}检查一次")

    # -- API --------------------------------------------------------------
    @app.get("/api/deadlines", dependencies=[Depends(auth)])
    def api_deadlines():
        b = board()
        upcoming = [
            {
                "id": i.a.id,
                "course": i.a.course,
                "title": i.a.title,
                "deadline": i.deadline_iso or None,
                "remaining": i.remaining,
            }
            for key, _, items in b.groups if key != "overdue"
            for i in items
        ]
        return JSONResponse({
            **service.status(),
            "pending": b.pending,
            "overdue": b.overdue,
            "within_24h": b.within_24h,
            "within_7d": b.within_7d,
            "next_title": b.next.a.title if b.next else None,
            "next_course": b.next.a.course if b.next else None,
            "next_remaining": b.next.remaining if b.next else None,
            "upcoming": upcoming,
        })

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    return app
