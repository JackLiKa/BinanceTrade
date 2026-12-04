"""FastAPI application: research jobs, market data and the built SPA.

Security model is deliberately small: one access token, kept in ``var/token``
(or ``BINANCETRADE_TOKEN``), sent as a Bearer header, an ``X-API-Token`` header,
or the httpOnly ``gt_token`` cookie set by the login endpoint. The WebSocket
additionally accepts ``?token=`` because browsers cannot set headers on it.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import pathlib
import time
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi.responses import RedirectResponse, JSONResponse
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..research.runner import ResearchParams
from ..strategy.grid import GridParams
from .config import Settings
from .auto_live import AutoLive, AutoLiveConfig
from .pairs_paper import PairPaper, PairPaperConfig
from .pairs_portfolio import PairsPortfolio, PortfolioConfig
from .trading import TradingService
from .binance_node import BinanceNodeClient, BinanceNodeError
from .jobs import JobQueue
from .live import LiveMarket
from .admin import ADMIN_COOKIE, SESSION_TTL, AdminError, AdminService, AdminAuth
from urllib.parse import parse_qs, quote, urlencode
from .tw_auth import (
    TwAuthStore,
    change_password_page,
    login_page,
    safe_next,
    set_password_page,
)
from .google_auth import (
    GoogleAuthError,
    GoogleAuthStore,
    GoogleDeviceFlow,
    GoogleWebError,
    GoogleWebOAuth,
)
from .envfile import write_env_file
from .paper import PaperEngine
from .service import INTERVALS, ResearchService
from .store import Store

VERSION = "0.3.5"
COOKIE_NAME = "gt_token"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30
MODES = {
    "research": {"enabled": True, "label": "研究", "detail": "本地 Parquet 回放"},
    "paper": {
        "enabled": True,
        "label": "模拟盘",
        "detail": "Gate 永续实时行情，网格纸面成交（含手续费与资金费）",
    },
    "live": {
        "enabled": True,
        "locked": False,
        "label": "实盘",
        "detail": "Gate 实盘只读分析；下单受 .env 总开关与风控上限锁定",
    },
}

log = logging.getLogger("binancetrade.api")


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    capital: float = Field(10_000.0, gt=0, le=10_000_000)
    spacing_bp: float = Field(120.0, gt=0, le=10_000)
    levels: int = Field(30, ge=1, le=500)
    leverage: float = Field(0.5, gt=0, le=10)
    reanchor_bars: int | None = Field(None, ge=1, le=100_000)
    stop_dd: float | None = Field(0.10, ge=0, le=1)
    maker_fee: float = Field(0.0002, ge=0, le=0.01)
    taker_fee: float = Field(0.0005, ge=0, le=0.01)
    slip_bp: float = Field(0.2, ge=0, le=100)
    intrabar: bool = False
    auto: bool = False
    auto_interval: int = Field(1440, ge=10, le=100_000)
    auto_atr_window: int = Field(120, ge=20, le=5_000)
    auto_target_vol: float = Field(0.25, gt=0, le=5)
    liquidation_enabled: bool = True
    liquidation_fee: float = Field(0.005, ge=0, le=0.05)

    @model_validator(mode="after")
    def _range(self) -> ResearchRequest:
        if self.start and self.end and self.start >= self.end:
            raise ValueError("start must be before end")
        return self

    def to_params(self) -> ResearchParams:
        return ResearchParams(
            capital=self.capital,
            spacing_bp=self.spacing_bp,
            levels=self.levels,
            leverage=self.leverage,
            reanchor_bars=self.reanchor_bars,
            stop_dd=self.stop_dd,
            maker_fee=self.maker_fee,
            taker_fee=self.taker_fee,
            slip_bp=self.slip_bp,
            intrabar=self.intrabar,
            auto=self.auto,
            auto_interval=self.auto_interval,
            auto_atr_window=self.auto_atr_window,
            auto_target_vol=self.auto_target_vol,
            liquidation_enabled=self.liquidation_enabled,
            liquidation_fee=self.liquidation_fee,
        )

    def stored(self) -> dict[str, Any]:
        return {
            **asdict(self.to_params()),
            "start": self.start.isoformat() if self.start else None,
            "end": self.end.isoformat() if self.end else None,
        }


class WalkforwardRequest(ResearchRequest):
    min_days: int = Field(5, ge=1, le=31)


class SweepAxes(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spacings: list[float] = Field(default_factory=lambda: [60.0, 90.0, 120.0])
    levels: list[int] = Field(default_factory=lambda: [10, 20, 30])
    leverages: list[float] = Field(default_factory=lambda: [0.5, 1.0])

    @field_validator("spacings")
    @classmethod
    def _spacings(cls, values: list[float]) -> list[float]:
        cleaned = sorted({round(value, 4) for value in values if value > 0})
        if not cleaned or len(cleaned) > 12:
            raise ValueError("spacings must contain 1-12 positive values")
        return cleaned

    @field_validator("levels")
    @classmethod
    def _levels(cls, values: list[int]) -> list[int]:
        cleaned = sorted({value for value in values if value > 0})
        if not cleaned or len(cleaned) > 12 or max(cleaned) > 500:
            raise ValueError("levels must contain 1-12 values between 1 and 500")
        return cleaned

    @field_validator("leverages")
    @classmethod
    def _leverages(cls, values: list[float]) -> list[float]:
        cleaned = sorted({round(value, 4) for value in values if value > 0})
        if not cleaned or len(cleaned) > 8 or max(cleaned) > 10:
            raise ValueError("leverages must contain 1-8 values up to 10x")
        return cleaned


class SweepRequest(ResearchRequest):
    axes: SweepAxes = Field(default_factory=SweepAxes)

    @model_validator(mode="after")
    def _size(self) -> SweepRequest:
        combos = len(self.axes.spacings) * len(self.axes.levels) * len(self.axes.leverages)
        if combos > 48:
            raise ValueError(f"sweep has {combos} combinations; maximum is 48")
        return self


class LoginRequest(BaseModel):
    token: str = Field(min_length=1, max_length=256)


class GooglePollRequest(BaseModel):
    flow_id: str = Field(min_length=8, max_length=128)


class GoogleExchangeRequest(BaseModel):
    code: str = Field(min_length=8, max_length=128)


class AdminGoogleConfig(BaseModel):
    client_id: str | None = None
    client_secret: str | None = None
    enabled: bool | None = None
    clear_secret: bool = False
    web_client_id: str | None = None
    web_client_secret: str | None = None
    clear_web_secret: bool = False


class AdminGoogleUser(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    name: str = Field("", max_length=120)
    is_admin: bool = False


class AdminGoogleRole(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    is_admin: bool


class KillSwitchRequest(BaseModel):
    engaged: bool


class PaperConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbols: list[str] | None = Field(None, min_length=1, max_length=8)
    capital: float | None = Field(None, gt=0, le=10_000_000)
    leverage: float | None = Field(None, gt=0, le=20)
    spacing_bp: float | None = Field(None, gt=0, le=5_000)
    levels: int | None = Field(None, ge=1, le=500)
    stop_dd_pct: float | None = Field(None, ge=0, le=100)
    maker_fee_bp: float | None = Field(None, ge=0, le=200)
    taker_fee_bp: float | None = Field(None, ge=0, le=500)
    poll_seconds: float | None = Field(None, ge=1, le=60)


class PaperStartRequest(BaseModel):
    reset: bool = False
    config: PaperConfigRequest | None = None






class AdminLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)




class AdminPaperRequest(BaseModel):
    symbols: list[str] | None = None
    capital: float | None = Field(None, gt=0)
    leverage: float | None = Field(None, gt=0)
    spacing_bp: float | None = Field(None, gt=0)
    levels: int | None = Field(None, ge=1, le=500)
    stop_dd_pct: float | None = Field(None, ge=0, le=100)
    maker_fee_bp: float | None = Field(None, ge=0, le=200)
    taker_fee_bp: float | None = Field(None, ge=0, le=500)
    poll_seconds: float | None = Field(None, ge=1, le=600)


class AdminActionRequest(BaseModel):
    action: str = Field(pattern="^(start|stop|reset)$")


class AdminPasswordRequest(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=5, max_length=128)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = Store(settings.var_dir / "binancetrade.db")
    live = LiveMarket(
        enabled=settings.market_live,
        proxy=settings.proxy,
        node_url=settings.binance_node_url,
    )
    service = ResearchService(settings.data_dir, live)
    jobs = JobQueue(store, workers=2)
    paper = PaperEngine(settings.paper, settings.var_dir)
    admin_service = AdminService(settings, store, paper)
    google_store = GoogleAuthStore(settings.var_dir / "auth.db")
    google_flow = GoogleDeviceFlow(
        google_store,
        relay_url=settings.google_relay_url,
        relay_token=settings.google_relay_token,
    )
    google_web = GoogleWebOAuth(
        google_store,
        relay_url=settings.google_relay_url,
        relay_token=settings.google_relay_token,
    )
    tw_store = TwAuthStore(settings.var_dir / "tw_auth.db", settings.tw_allowed_emails)
    tw_google = GoogleWebOAuth(
        google_store,
        relay_url=settings.google_relay_url,
        relay_token=settings.google_relay_token,
        client_id=settings.tw_google_client_id,
        client_secret=settings.tw_google_client_secret,
        allow_store_fallback=False,
    )
    started_at = time.time()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if settings.auto_run:
            recovered = store.fail_interrupted("服务重启导致任务中断")
            if recovered:
                log.warning("recovered %s stale run(s) from previous process", recovered)
        jobs.start()
        paper.autostart()
        if trading is not None and os.environ.get("BINANCETRADE_TRADE_AUTORUN", "0").strip().lower() in {"1", "true", "yes"}:
            trading.start()
        symbols = service.symbols()
        log.info(
            "binancetrade api up: data=%s symbols=%s web=%s",
            settings.data_dir,
            ",".join(symbols) or "none",
            settings.web_dir if settings.web_dir.exists() else "not built",
        )
        store.audit("server.start", f"symbols={','.join(symbols)} version={VERSION}")
        try:
            yield
        finally:
            jobs.stop()
            if trading is not None:
                trading.stop()
            paper.close()
            await live.close()

    app = FastAPI(
        title="Binancetrade Research API",
        version=VERSION,
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.state.settings = settings
    app.state.store = store
    app.state.service = service
    app.state.jobs = jobs
    app.state.paper = paper

    app.add_middleware(GZipMiddleware, minimum_size=1024)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if request.url.path.startswith("/api/") and not request.url.path.endswith("/artifact"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    def supplied_token(request: Request) -> str:
        header = request.headers.get("authorization", "")
        if header[:7].lower() == "bearer ":
            return header[7:].strip()
        api_token = request.headers.get("x-api-token", "").strip()
        if api_token:
            return api_token
        return request.cookies.get(COOKIE_NAME, "")

    def actor_for(token: str) -> str | None:
        if token and hmac.compare_digest(token, settings.token):
            return "token"
        email = google_store.session_email(token)
        return email

    def require_token(request: Request) -> None:
        actor = actor_for(supplied_token(request))
        if actor is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid or missing access token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        request.state.actor = actor

    def visible_symbols() -> list[str]:
        return service.symbols()

    def resolve_symbol(name: str | None) -> str:
        symbols = visible_symbols()
        if not symbols:
            raise HTTPException(status_code=503, detail="no research datasets found")
        candidate = (name or settings.symbol or symbols[0]).upper()
        if candidate not in symbols:
            raise HTTPException(
                status_code=404,
                detail=f"unknown symbol {candidate}; available: {', '.join(symbols)}",
            )
        return candidate

    guarded = [Depends(require_token)]

    def admin_token(request: Request) -> str:
        return request.cookies.get(ADMIN_COOKIE, "")

    def require_admin(request: Request) -> None:
        if not admin_service.auth.check(admin_token(request)):
            raise HTTPException(status_code=401, detail="管理员未登录或会话已过期")

    admin_guarded = [Depends(require_admin)]

    def admin_http(exc: AdminError) -> HTTPException:
        return HTTPException(status_code=exc.status_code, detail=str(exc))

    @app.get("/api/health", tags=["system"])
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": VERSION,
            "uptime_s": round(time.time() - started_at, 1),
            "symbols": visible_symbols(),
        }

    def set_panel_cookie(response: Response, value: str) -> None:
        response.set_cookie(
            COOKIE_NAME,
            value,
            max_age=COOKIE_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=settings.secure_cookie,
            path="/",
        )

    def public_base(request: Request) -> str:
        if settings.public_url:
            return settings.public_url
        proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
        host = request.headers.get("x-forwarded-host", request.headers.get("host", "")).split(",")[0].strip()
        return f"{proto}://{host}" if host else ""

    def web_redirect_uri(request: Request) -> str:
        return f"{public_base(request)}/api/auth/google/callback"

    def oauth_error_redirect(request: Request, purpose: str, message: str) -> RedirectResponse:
        target = "/admin" if purpose == "admin" else "/"
        return RedirectResponse(f"{target}?oauth_error={message[:180]}", status_code=302)

    def set_tw_cookie(response: Response, value: str) -> None:
        response.set_cookie(
            "tw_session",
            value,
            max_age=30 * 24 * 3600,
            httponly=True,
            samesite="lax",
            secure=settings.secure_cookie,
            path="/",
        )

    async def form_fields(request: Request) -> dict[str, str]:
        try:
            values = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        except UnicodeDecodeError:
            return {}
        return {key: value[0] for key, value in values.items() if value}

    def tw_redirect(path: str) -> RedirectResponse:
        return RedirectResponse(f"{settings.tw_public_url}{safe_next(path)}", status_code=302)

    @app.get("/__tw_auth/login", response_class=HTMLResponse, include_in_schema=False)
    async def tw_login_page(request: Request, next: str = "/TradingWorkstation") -> HTMLResponse:
        error = request.query_params.get("error", "")
        return HTMLResponse(login_page(next_path=next, error=error))

    @app.get("/__tw_auth/change-password", response_class=HTMLResponse, include_in_schema=False)
    async def tw_change_password_page(request: Request, next: str = "/TradingWorkstation") -> Response:
        email = tw_store.session_email(request.cookies.get("tw_session", ""))
        if email is None:
            return RedirectResponse(
                "/__tw_auth/login?next=" + quote("/__tw_auth/change-password")
                + "&error=" + urlencode({"": "请先登录后再修改密码"})[1:],
                status_code=302,
            )
        return HTMLResponse(change_password_page(email=email, next_path=next))

    @app.post("/__tw_auth/change-password", include_in_schema=False)
    async def tw_change_password(request: Request, response: Response) -> RedirectResponse:
        email = tw_store.session_email(request.cookies.get("tw_session", ""))
        if email is None:
            return RedirectResponse("/__tw_auth/login?error=" + urlencode({"": "请先登录"})[1:], status_code=302)
        fields = await form_fields(request)
        current = fields.get("current", "")
        new = fields.get("new", "")
        new2 = fields.get("new2", "")
        next_path = safe_next(fields.get("next"))
        if len(new) < 8:
            return RedirectResponse(
                f"/__tw_auth/change-password?next={quote(next_path)}&error=" + urlencode({"": "新密码至少 8 位"})[1:],
                status_code=302,
            )
        if new != new2:
            return RedirectResponse(
                f"/__tw_auth/change-password?next={quote(next_path)}&error=" + urlencode({"": "两次新密码不一致"})[1:],
                status_code=302,
            )
        if not tw_store.change_password(email, current, new):
            return RedirectResponse(
                f"/__tw_auth/change-password?next={quote(next_path)}&error=" + urlencode({"": "当前密码不正确"})[1:],
                status_code=302,
            )
        return RedirectResponse(
            f"/__tw_auth/change-password?next={quote(next_path)}&ok=" + urlencode({"": "密码已更新"})[1:],
            status_code=302,
        )

    @app.post("/__tw_auth/login", include_in_schema=False)
    async def tw_password_login(request: Request, response: Response) -> RedirectResponse:
        fields = await form_fields(request)
        email = fields.get("email", "").strip().lower()
        password = fields.get("password", "")
        next_path = safe_next(fields.get("next"))
        if not tw_store.allowed_email(email) or not tw_store.verify(email, password):
            return RedirectResponse(
                f"/__tw_auth/login?next={urlencode({'': next_path})[1:]}&error=" + urlencode({"": "邮箱或密码错误；首次使用请先 Gmail 登录"})[1:],
                status_code=302,
            )
        redirect = tw_redirect(next_path)
        set_tw_cookie(redirect, tw_store.create_session(email))
        return redirect

    @app.get("/__tw_auth/logout", include_in_schema=False)
    async def tw_logout(request: Request, response: Response) -> RedirectResponse:
        tw_store.revoke(request.cookies.get("tw_session", ""))
        redirect = RedirectResponse("/__tw_auth/login", status_code=302)
        redirect.delete_cookie("tw_session", path="/")
        return redirect

    @app.get("/__tw_auth/check", include_in_schema=False)
    async def tw_check(request: Request) -> Response:
        if tw_store.session_email(request.cookies.get("tw_session", "")) is None:
            return Response(status_code=401)
        return Response(status_code=204)

    @app.get("/__tw_auth/google/start", include_in_schema=False)
    async def tw_google_start(request: Request, next: str = "/TradingWorkstation") -> RedirectResponse:
        try:
            url = await asyncio.to_thread(
                tw_google.start,
                redirect_uri=f"{settings.tw_public_url}/__tw_auth/google/callback",
                purpose="tw",
                next_path=safe_next(next),
            )
        except GoogleWebError as exc:
            return RedirectResponse(
                "/__tw_auth/login?error=" + urlencode({"": exc.message})[1:],
                status_code=302,
            )
        return RedirectResponse(url, status_code=302)

    @app.get("/__tw_auth/google/callback", include_in_schema=False)
    async def tw_google_callback(code: str = "", state: str = "") -> RedirectResponse:
        if not code or not state:
            return RedirectResponse("/__tw_auth/login?error=" + urlencode({"": "Google 回调缺少参数"})[1:], status_code=302)
        try:
            result = await asyncio.to_thread(tw_google.exchange, code, state)
        except GoogleWebError as exc:
            return RedirectResponse("/__tw_auth/login?error=" + urlencode({"": exc.message})[1:], status_code=302)
        email = result["email"]
        if not tw_store.allowed_email(email):
            return RedirectResponse(
                "/__tw_auth/login?error=" + urlencode({"": f"{email} 不在允许登录名单中"})[1:],
                status_code=302,
            )
        target = safe_next(result.get("next"))
        if not tw_store.has_password(email):
            pending = tw_store.create_pending(email, target)
            return RedirectResponse(
                f"/__tw_auth/set-password?token={quote(pending)}&next={quote(target)}",
                status_code=302,
            )
        login_code = tw_store.create_code(email, target)
        return RedirectResponse(
            f"/__tw_auth/google/return?code={quote(login_code)}",
            status_code=302,
        )

    @app.get("/__tw_auth/google/return", include_in_schema=False)
    async def tw_google_return(request: Request, response: Response, code: str = "", next: str = "/TradingWorkstation") -> RedirectResponse:
        pair = tw_store.consume_code(code)
        if pair is None:
            return RedirectResponse("/__tw_auth/login?error=" + urlencode({"": "登录码无效或已过期"})[1:], status_code=302)
        email, target = pair
        redirect = tw_redirect(target or next)
        set_tw_cookie(redirect, tw_store.create_session(email))
        return redirect

    @app.get("/__tw_auth/set-password", response_class=HTMLResponse, include_in_schema=False)
    async def tw_set_password_page(token: str = "", next: str = "/TradingWorkstation", error: str = "") -> Response:
        pair = tw_store.peek_pending(token) if token else None
        if pair is None:
            return RedirectResponse(
                "/__tw_auth/login?error=" + urlencode({"": "设置密码链接已失效，请重新 Gmail 登录"})[1:],
                status_code=302,
            )
        email, target = pair
        if tw_store.has_password(email):
            return RedirectResponse(
                "/__tw_auth/login?error=" + urlencode({"": "该账号已有密码，请直接登录"})[1:],
                status_code=302,
            )
        return HTMLResponse(set_password_page(token=token, next_path=target or next, error=error))

    @app.post("/__tw_auth/set-password", include_in_schema=False)
    async def tw_set_password(request: Request, response: Response) -> RedirectResponse:
        fields = await form_fields(request)
        token = fields.get("token", "")
        password = fields.get("password", "")
        password2 = fields.get("password2", "")
        pair = tw_store.consume_pending(token)
        if pair is None:
            return RedirectResponse("/__tw_auth/login?error=" + urlencode({"": "设置密码凭证已过期"})[1:], status_code=302)
        email, target = pair
        if len(password) < 8:
            pending = tw_store.create_pending(email, target)
            return RedirectResponse(
                f"/__tw_auth/set-password?token={quote(pending)}&next={quote(target)}&error=" + urlencode({"": "密码至少 8 位"})[1:],
                status_code=302,
            )
        if password != password2:
            pending = tw_store.create_pending(email, target)
            return RedirectResponse(
                f"/__tw_auth/set-password?token={quote(pending)}&next={quote(target)}&error=" + urlencode({"": "两次密码不一致"})[1:],
                status_code=302,
            )
        tw_store.set_password(email, password)
        redirect = tw_redirect(target)
        set_tw_cookie(redirect, tw_store.create_session(email))
        return redirect

    @app.get("/api/auth/google/web/start", tags=["auth"])
    async def google_web_start(
        request: Request,
        next: str = Query("/", max_length=300),
        app: int = Query(0, ge=0, le=1),
    ) -> RedirectResponse:
        try:
            url = await asyncio.to_thread(
                google_web.start,
                redirect_uri=web_redirect_uri(request),
                purpose="panel",
                next_path=next,
                app=bool(app),
            )
        except GoogleWebError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        return RedirectResponse(url, status_code=302)

    @app.get("/api/admin/google/web/start", tags=["admin"])
    async def admin_google_web_start(request: Request, next: str = Query("/admin", max_length=300)) -> RedirectResponse:
        try:
            url = await asyncio.to_thread(
                google_web.start,
                redirect_uri=web_redirect_uri(request),
                purpose="admin",
                next_path=next,
            )
        except GoogleWebError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        return RedirectResponse(url, status_code=302)

    @app.get("/api/auth/google/callback", tags=["auth"])
    async def google_web_callback(request: Request, code: str = Query(""), state: str = Query("")) -> RedirectResponse:
        if not code or not state:
            return oauth_error_redirect(request, "panel", "missing code/state")
        try:
            result = await asyncio.to_thread(google_web.exchange, code, state)
        except GoogleWebError as exc:
            return oauth_error_redirect(request, "panel", exc.message)
        email = result["email"]
        purpose = result["purpose"]
        target = result.get("next") or ("/admin" if purpose == "admin" else "/")
        if purpose == "tw":
            if not tw_store.allowed_email(email):
                return RedirectResponse(
                    f"{settings.tw_public_url}/__tw_auth/login?error="
                    + urlencode({"": f"{email} 不在允许登录名单中"})[1:],
                    status_code=302,
                )
            target = safe_next(result.get("next"))
            if not tw_store.has_password(email):
                pending = tw_store.create_pending(email, target)
                return RedirectResponse(
                    f"{settings.tw_public_url}/__tw_auth/set-password?token={quote(pending)}&next={quote(target)}",
                    status_code=302,
                )
            code = tw_store.create_code(email, target)
            return RedirectResponse(
                f"{settings.tw_public_url}/__tw_auth/google/return?code={quote(code)}",
                status_code=302,
            )
        if purpose == "admin":
            if not google_store.is_admin(email):
                return oauth_error_redirect(request, "admin", f"{email} 未被授予后台权限")
            admin_token = admin_service.auth.grant(email)
            response = RedirectResponse(target, status_code=302)
            response.set_cookie(
                ADMIN_COOKIE,
                admin_token,
                max_age=SESSION_TTL,
                httponly=True,
                samesite="strict",
                secure=settings.secure_cookie,
                path="/",
            )
            store.audit("admin.google_login", email, actor="google-web")
            return response
        if not google_store.is_allowed(email):
            return oauth_error_redirect(request, "panel", f"{email} 不在允许名单中")
        if result.get("app"):
            code = google_store.create_code(email)
            return RedirectResponse(f"binancetrade://oauth?code={code}", status_code=302)
        panel_token = google_store.create_session(email)
        response = RedirectResponse(target, status_code=302)
        response.set_cookie(
            COOKIE_NAME,
            panel_token,
            max_age=COOKIE_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=settings.secure_cookie,
            path="/",
        )
        store.audit("auth.google_login", email, actor="google-web")
        return response

    @app.post("/api/auth/google/exchange", tags=["auth"])
    async def google_exchange(payload: GoogleExchangeRequest, response: Response) -> dict[str, Any]:
        email = await asyncio.to_thread(google_store.consume_code, payload.code)
        if not email:
            raise HTTPException(status_code=400, detail="登录码无效或已过期")
        token = google_store.create_session(email)
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=COOKIE_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=settings.secure_cookie,
            path="/",
        )
        store.audit("auth.google_login", email, actor="google-app")
        return {"ok": True, "email": email}

    @app.get("/api/auth/providers", tags=["auth"])
    async def auth_providers() -> dict[str, Any]:
        config = google_store.config()
        return {
            "google": {
                "enabled": config.enabled,
                "configured": config.configured,
                "device_flow": True,
                "users": len(google_store.list_users()),
                "admin_users": len([user for user in google_store.list_users() if user.get("is_admin")]),
                "web_enabled": bool(google_store.web_config()[0] and google_store.web_config()[1]),
            }
        }

    @app.post("/api/auth/google/start", tags=["auth"])
    async def google_start() -> dict[str, Any]:
        try:
            return await asyncio.to_thread(google_flow.start)
        except GoogleAuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    @app.post("/api/auth/google/poll", tags=["auth"])
    async def google_poll(payload: GooglePollRequest, response: Response) -> dict[str, Any]:
        try:
            result = await asyncio.to_thread(google_flow.poll, payload.flow_id)
        except GoogleAuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        token = result.pop("session_token", "")
        if result.get("status") == "ok" and token:
            set_panel_cookie(response, token)
            store.audit("auth.google_login", str(result.get("email") or ""), actor="google")
        return result

    @app.post("/api/auth/login", tags=["auth"])
    async def login(payload: LoginRequest, response: Response) -> dict[str, Any]:
        if not hmac.compare_digest(payload.token.strip(), settings.token):
            store.audit("auth.failed", "invalid token")
            raise HTTPException(status_code=401, detail="invalid access token")
        set_panel_cookie(response, settings.token)
        store.audit("auth.login", "cookie issued")
        return {
            "ok": True,
            "token_hint": "…" + settings.token[-4:],
            "expires_in": COOKIE_MAX_AGE,
        }

    @app.post("/api/auth/logout", tags=["auth"], dependencies=guarded)
    async def logout(request: Request, response: Response) -> dict[str, bool]:
        token = supplied_token(request)
        if not hmac.compare_digest(token, settings.token):
            google_store.revoke_session(token)
        response.delete_cookie(COOKIE_NAME, path="/")
        store.audit("auth.logout", "cookie cleared")
        return {"ok": True}

    @app.get("/api/session", tags=["system"], dependencies=guarded)
    async def session(request: Request) -> dict[str, Any]:
        return {
            "ok": True,
            "version": VERSION,
            "actor": getattr(request.state, "actor", ""),
            "symbol": resolve_symbol(None),
            "symbols": visible_symbols(),
            "modes": MODES,
            "kill_switch": store.get_bool("kill_switch", False),
        }

    # -- market & dataset -------------------------------------------------

    @app.get("/api/dataset/symbols", dependencies=guarded)
    async def dataset_symbols() -> dict[str, Any]:
        return {"symbols": visible_symbols(), "default": resolve_symbol(None)}

    @app.get("/api/dataset/quality", dependencies=guarded)
    async def dataset_quality(symbol: str | None = None) -> dict[str, Any]:
        resolved = resolve_symbol(symbol)
        return await asyncio.to_thread(service.dataset_quality, resolved)

    @app.get("/api/market/snapshot", dependencies=guarded)
    async def market_snapshot(symbol: str | None = None) -> dict[str, Any]:
        resolved = resolve_symbol(symbol)
        return await service.market_snapshot(resolved)

    @app.get("/api/market/candles", dependencies=guarded)
    async def market_candles(
        symbol: str | None = None,
        interval: str = Query("1h"),
        limit: int = Query(400, ge=20, le=3_000),
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        resolved = resolve_symbol(symbol)
        if interval not in INTERVALS:
            raise HTTPException(
                status_code=400, detail=f"interval must be one of {', '.join(INTERVALS)}"
            )
        try:
            return await service.market_candles(
                resolved,
                interval=interval,
                limit=limit,
                start=start,
                end=end,
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/market/funding", dependencies=guarded)
    async def market_funding(
        symbol: str | None = None, limit: int = Query(300, ge=10, le=2_000)
    ) -> dict[str, Any]:
        resolved = resolve_symbol(symbol)
        return await service.market_funding(resolved, limit=limit)

    @app.get("/api/overview", dependencies=guarded)
    async def overview(symbol: str | None = None) -> dict[str, Any]:
        resolved = resolve_symbol(symbol)
        snapshot, quality = await asyncio.gather(
            service.market_snapshot(resolved),
            asyncio.to_thread(service.dataset_quality, resolved),
        )
        walkforward_run = await asyncio.to_thread(store.latest_succeeded, "walkforward")
        walkforward_payload = None
        if walkforward_run is not None:
            artifact = await asyncio.to_thread(store.load_artifact, walkforward_run["id"])
            walkforward_payload = {
                "run": walkforward_run,
                "rows": (artifact or {}).get("rows", []),
                "cumulative": (artifact or {}).get("cumulative", []),
                "summary": (artifact or {}).get("summary", walkforward_run.get("summary")),
            }
        latest_replay = await asyncio.to_thread(store.latest_succeeded, "replay")
        replay_summary = None
        if latest_replay is not None:
            replay_summary = {
                "run": latest_replay,
                "summary": latest_replay.get("summary"),
            }
        return {
            "symbol": resolved,
            "market": snapshot,
            "dataset": quality,
            "runs": await asyncio.to_thread(store.list_runs, limit=8),
            "walkforward": walkforward_payload,
            "replay": replay_summary,
            "kill_switch": store.get_bool("kill_switch", False),
            "modes": MODES,
        }

    # -- research runs ----------------------------------------------------

    def submit(kind: str, symbol_name: str, params: dict[str, Any], fn) -> dict[str, Any]:
        run_id = store.create_run(kind, symbol_name, params)
        store.audit(f"run.{kind}.queued", f"{run_id} {symbol_name}")
        jobs.submit(run_id, fn)
        return {"run": store.get_run(run_id)}

    @app.post("/api/runs/replay", status_code=202, dependencies=guarded)
    async def create_replay(payload: ResearchRequest) -> dict[str, Any]:
        symbol_name = resolve_symbol(payload.symbol)
        params = payload.to_params()
        start = payload.start.isoformat() if payload.start else None
        end = payload.end.isoformat() if payload.end else None
        return submit(
            "replay",
            symbol_name,
            payload.stored(),
            service.replay_job(symbol_name, params, start, end),
        )

    @app.post("/api/runs/walkforward", status_code=202, dependencies=guarded)
    async def create_walkforward(payload: WalkforwardRequest) -> dict[str, Any]:
        symbol_name = resolve_symbol(payload.symbol)
        params = payload.to_params()
        start = payload.start.isoformat() if payload.start else None
        end = payload.end.isoformat() if payload.end else None
        stored = {**payload.stored(), "min_days": payload.min_days}
        return submit(
            "walkforward",
            symbol_name,
            stored,
            service.walkforward_job(symbol_name, params, payload.min_days, start, end),
        )

    @app.post("/api/runs/sweep", status_code=202, dependencies=guarded)
    async def create_sweep(payload: SweepRequest) -> dict[str, Any]:
        symbol_name = resolve_symbol(payload.symbol)
        params = payload.to_params()
        axes = payload.axes.model_dump()
        start = payload.start.isoformat() if payload.start else None
        end = payload.end.isoformat() if payload.end else None
        stored = {**payload.stored(), "axes": axes}
        return submit(
            "sweep",
            symbol_name,
            stored,
            service.sweep_job(symbol_name, params, axes, start, end),
        )

    @app.get("/api/runs", dependencies=guarded)
    async def list_runs(
        kind: Literal["replay", "walkforward", "sweep"] | None = None,
        limit: int = Query(30, ge=1, le=200),
    ) -> dict[str, Any]:
        runs = await asyncio.to_thread(store.list_runs, limit=limit, kind=kind)
        return {"runs": runs}

    @app.get("/api/runs/{run_id}", dependencies=guarded)
    async def get_run(run_id: str) -> dict[str, Any]:
        run = await asyncio.to_thread(store.get_run, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        return {"run": run}

    @app.get("/api/runs/{run_id}/artifact", dependencies=guarded)
    async def get_artifact(run_id: str) -> JSONResponse:
        run = await asyncio.to_thread(store.get_run, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        if run["status"] != "succeeded":
            raise HTTPException(status_code=409, detail=f"run is {run['status']}")
        artifact = await asyncio.to_thread(store.load_artifact, run_id)
        if artifact is None:
            raise HTTPException(status_code=404, detail="artifact missing")
        return JSONResponse(
            artifact,
            headers={"Cache-Control": "private, max-age=86400", "X-Run-Id": run_id},
        )

    @app.post("/api/runs/{run_id}/cancel", dependencies=guarded)
    async def cancel_run(run_id: str) -> dict[str, Any]:
        canceled = await asyncio.to_thread(store.request_cancel, run_id)
        if canceled:
            store.audit("run.cancel", run_id)
        run = await asyncio.to_thread(store.get_run, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        return {"canceled": canceled, "run": run}

    # -- risk, settings, audit -------------------------------------------

    # -- standalone admin console -----------------------------------------

    @app.post("/api/admin/google/start", tags=["admin"])
    async def admin_google_start() -> dict[str, Any]:
        try:
            return await asyncio.to_thread(google_flow.start)
        except GoogleAuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    @app.post("/api/admin/google/poll", tags=["admin"])
    async def admin_google_poll(payload: GooglePollRequest, response: Response) -> dict[str, Any]:
        try:
            result = await asyncio.to_thread(google_flow.poll, payload.flow_id)
        except GoogleAuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        panel_token = result.pop("session_token", "")
        if result.get("status") != "ok":
            return result
        email = str(result.get("email") or "")
        if panel_token:
            google_store.revoke_session(panel_token)
        if not google_store.is_admin(email):
            return {"status": "not_allowed", "email": email, "error": "该 Google 账号未被授予后台权限"}
        admin_token = admin_service.auth.grant(email)
        response.set_cookie(
            ADMIN_COOKIE,
            admin_token,
            max_age=SESSION_TTL,
            httponly=True,
            samesite="strict",
            secure=settings.secure_cookie,
            path="/",
        )
        store.audit("admin.google_login", email, actor="admin")
        return {"status": "ok", "email": email, "name": result.get("name", "")}

    @app.post("/api/admin/login", tags=["admin"])
    async def admin_login(payload: AdminLoginRequest, request: Request, response: Response) -> dict[str, Any]:
        client = request.client.host if request.client else ""
        try:
            session = admin_service.auth.login(payload.username, payload.password, client=client)
        except AdminError as exc:
            store.audit("admin.login_failed", payload.username[:32], actor="admin")
            raise admin_http(exc) from exc
        response.set_cookie(
            ADMIN_COOKIE,
            session,
            max_age=SESSION_TTL,
            httponly=True,
            samesite="strict",
            secure=settings.secure_cookie,
            path="/",
        )
        store.audit("admin.login", payload.username[:32], actor="admin")
        return {"ok": True, "default_password": admin_service.auth.default_password()}

    @app.post("/api/admin/logout", dependencies=admin_guarded)
    async def admin_logout(request: Request, response: Response) -> dict[str, Any]:
        admin_service.auth.logout(admin_token(request))
        response.delete_cookie(ADMIN_COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/admin/me", dependencies=admin_guarded)
    async def admin_me() -> dict[str, Any]:
        return {
            "username": admin_service.auth.username(),
            "default_password": admin_service.auth.default_password(),
        }

    @app.get("/api/admin/overview", dependencies=admin_guarded)
    async def admin_overview() -> dict[str, Any]:
        return await asyncio.to_thread(admin_service.overview)

    @app.get("/api/admin/audit", dependencies=admin_guarded)
    async def admin_audit(limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
        return {"entries": await asyncio.to_thread(store.list_audit, limit=limit)}

    @app.post("/api/admin/paper", dependencies=admin_guarded)
    async def admin_paper(payload: AdminPaperRequest) -> dict[str, Any]:
        try:
            result = await asyncio.to_thread(
                admin_service.save_paper, payload.model_dump(exclude_none=True)
            )
        except AdminError as exc:
            raise admin_http(exc) from exc
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"模拟盘配置失败: {exc}") from exc
        return result

    @app.post("/api/admin/paper/action", dependencies=admin_guarded)
    async def admin_paper_action(payload: AdminActionRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(admin_service.paper_action, payload.action)
        except AdminError as exc:
            raise admin_http(exc) from exc
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"模拟盘操作失败: {exc}") from exc

    @app.post("/api/admin/token/rotate", dependencies=admin_guarded)
    async def admin_rotate_token() -> dict[str, Any]:
        return await asyncio.to_thread(admin_service.rotate_token)

    @app.post("/api/admin/password", dependencies=admin_guarded)
    async def admin_password(payload: AdminPasswordRequest, request: Request) -> dict[str, Any]:
        try:
            await asyncio.to_thread(
                admin_service.change_password,
                admin_token(request),
                payload.current_password,
                payload.new_password,
            )
        except AdminError as exc:
            raise admin_http(exc) from exc
        return {"ok": True}

    # -- live paper trading ------------------------------------------------

    @app.get("/api/paper", dependencies=guarded)
    async def paper_state() -> dict[str, Any]:
        return await asyncio.to_thread(paper.snapshot)

    @app.get("/api/paper/runs", dependencies=guarded)
    async def paper_runs(limit: int = Query(30, ge=1, le=200)) -> dict[str, Any]:
        "已归档的模拟盘运行摘要（reset / 止损时写入），用于复盘。"
        return {"runs": await asyncio.to_thread(paper.runs, limit)}

    @app.post("/api/paper/start", dependencies=guarded)
    async def paper_start(payload: PaperStartRequest) -> dict[str, Any]:
        overrides = payload.config.model_dump(exclude_none=True) if payload.config else None
        try:
            state = await asyncio.to_thread(
                paper.start, reset=payload.reset, overrides=overrides
            )
        except Exception as exc:  # market feed unreachable or invalid sizing
            raise HTTPException(status_code=503, detail=f"模拟盘启动失败: {exc}") from exc
        store.audit("paper.start", f"reset={payload.reset}")
        return state

    @app.post("/api/paper/stop", dependencies=guarded)
    async def paper_stop() -> dict[str, Any]:
        state = await asyncio.to_thread(paper.stop)
        store.audit("paper.stop", "stopped")
        return state

    @app.post("/api/paper/reset", dependencies=guarded)
    async def paper_reset(payload: PaperConfigRequest | None = None) -> dict[str, Any]:
        overrides = payload.model_dump(exclude_none=True) if payload else None
        try:
            state = await asyncio.to_thread(paper.reset, overrides)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"模拟盘重置失败: {exc}") from exc
        store.audit("paper.reset", "account reset")
        return state

    # -- binance execution node (tunnel-only, read-only from the panel) ----

    node_client = (
        BinanceNodeClient(settings.binance_node_url) if settings.binance_node_url else None
    )
    auto_live = AutoLive(node_client) if node_client is not None else None
    pair_paper = (
        PairPaper(node_client, list(settings.pair_symbols)) if node_client is not None else None
    )
    pair_portfolio = (
        PairsPortfolio(node_client, list(settings.pair_symbols)) if node_client is not None else None
    )
    trading = TradingService(node_client, settings.var_dir) if node_client is not None else None
    app.state.trading = trading

    def node_or_503() -> BinanceNodeClient:
        if node_client is None:
            raise HTTPException(
                status_code=503,
                detail="未配置 Binance 执行节点（BINANCETRADE_BINANCE_NODE_URL）",
            )
        return node_client

    def node_fetch(fn: Any) -> Any:
        try:
            return fn()
        except BinanceNodeError as exc:
            status = exc.status if 400 <= exc.status < 500 else 502
            suffix = f" (code={exc.code})" if exc.code not in (None, "") else ""
            raise HTTPException(
                status_code=status, detail=f"执行节点错误: {exc.msg}{suffix}"
            ) from exc

    @app.get("/api/pairs/portfolio/status", dependencies=guarded)
    async def portfolio_status() -> dict[str, Any]:
        if pair_portfolio is None:
            raise HTTPException(status_code=503, detail="未配置 Binance 执行节点")
        return await asyncio.to_thread(pair_portfolio.snapshot)

    @app.get("/api/pairs/portfolio/scan", dependencies=guarded)
    async def portfolio_scan() -> dict[str, Any]:
        if pair_portfolio is None:
            raise HTTPException(status_code=503, detail="未配置 Binance 执行节点")
        try:
            rows = await asyncio.to_thread(pair_portfolio.scan)
            return {"ok": True, "selected": rows, "count": len(rows)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/pairs/portfolio/start", dependencies=guarded)
    async def portfolio_start(payload: dict[str, Any]) -> dict[str, Any]:
        if pair_portfolio is None:
            raise HTTPException(status_code=503, detail="未配置 Binance 执行节点")
        try:
            config = PortfolioConfig(
                capital=float(payload.get("capital", 1000)),
                max_pairs=int(payload.get("max_pairs", 6)),
                per_sector=int(payload.get("per_sector", 2)),
                min_days=int(payload.get("min_days", 100)),
                min_corr=float(payload.get("min_corr", 0.7)),
                coint_p_max=float(payload.get("coint_p_max", 0.05)),
                lookback=int(payload.get("lookback", 20)),
                entry_z=float(payload.get("entry_z", 2.0)),
                exit_z=float(payload.get("exit_z", 0.0)),
                stop_z=float(payload.get("stop_z", 4.0)),
                max_hold_days=int(payload.get("max_hold_days", 30)),
                fee_bps=float(payload.get("fee_bps", 2.0)),
                poll_seconds=float(payload.get("poll_seconds", 10.0)),
            )
            return await asyncio.to_thread(pair_portfolio.start, config)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/pairs/portfolio/stop", dependencies=guarded)
    async def portfolio_stop() -> dict[str, Any]:
        if pair_portfolio is None:
            raise HTTPException(status_code=503, detail="未配置 Binance 执行节点")
        return await asyncio.to_thread(pair_portfolio.stop)

    @app.get("/api/pairs/status", dependencies=guarded)
    async def pairs_status() -> dict[str, Any]:
        if pair_paper is None:
            raise HTTPException(status_code=503, detail="未配置 Binance 执行节点")
        return await asyncio.to_thread(pair_paper.snapshot)

    @app.get("/api/pairs/scan", dependencies=guarded)
    async def pairs_scan() -> dict[str, Any]:
        if pair_paper is None:
            raise HTTPException(status_code=503, detail="未配置 Binance 执行节点")
        return await asyncio.to_thread(pair_paper.scan)

    @app.post("/api/pairs/start", dependencies=guarded)
    async def pairs_start(payload: dict[str, Any]) -> dict[str, Any]:
        if pair_paper is None:
            raise HTTPException(status_code=503, detail="未配置 Binance 执行节点")
        try:
            config = PairPaperConfig(
                symbol_a=str(payload.get("symbol_a", "GOOGLUSDT")).upper(),
                symbol_b=str(payload.get("symbol_b", "SPCXUSDT")).upper(),
                capital=float(payload.get("capital", 1000)),
                interval=str(payload.get("interval", "1m")),
                lookback=int(payload.get("lookback", 120)),
                entry_z=float(payload.get("entry_z", 2.0)),
                exit_z=float(payload.get("exit_z", 0.0)),
                stop_z=float(payload.get("stop_z", 4.0)),
                max_hold=int(payload.get("max_hold", 240)),
                min_corr=float(payload.get("min_corr", 0.7)),
                coint_p_max=float(payload.get("coint_p_max", 0.05)),
                allow_weak_pair=bool(payload.get("allow_weak_pair", False)),
                fee_bps=float(payload.get("fee_bps", 2.0)),
                poll_seconds=float(payload.get("poll_seconds", 5.0)),
            )
            return await asyncio.to_thread(pair_paper.start, config)
        except (ValueError, BinanceNodeError) as exc:
            raise HTTPException(status_code=400, detail=getattr(exc, "msg", str(exc))) from exc

    @app.post("/api/pairs/stop", dependencies=guarded)
    async def pairs_stop() -> dict[str, Any]:
        if pair_paper is None:
            raise HTTPException(status_code=503, detail="未配置 Binance 执行节点")
        return await asyncio.to_thread(pair_paper.stop)

    # -- US stock-token sector rotation trading ---------------------------
    def trade_or_503() -> TradingService:
        if trading is None:
            raise HTTPException(status_code=503, detail="未配置 Binance 执行节点")
        return trading

    @app.get("/api/trade/overview", dependencies=guarded)
    async def trade_overview() -> dict[str, Any]:
        return await asyncio.to_thread(trade_or_503().overview)

    @app.get("/api/trade/positions", dependencies=guarded)
    async def trade_positions() -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().positions_view)

    @app.get("/api/trade/algo-orders", dependencies=guarded)
    async def trade_algo_orders() -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().algo_orders_view)

    @app.get("/api/trade/plan", dependencies=guarded)
    async def trade_plan() -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().plan_view)

    @app.get("/api/trade/signals", dependencies=guarded)
    async def trade_signals(limit: int = Query(50, ge=1, le=500)) -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().signals_view, limit)

    @app.get("/api/trade/report", dependencies=guarded)
    async def trade_report() -> dict[str, Any]:
        return await asyncio.to_thread(trade_or_503().report)

    @app.post("/api/trade/kill", dependencies=guarded)
    async def trade_kill(payload: dict[str, Any]) -> dict[str, Any]:
        if "enable" not in payload:
            raise HTTPException(status_code=400, detail="必须提供 enable")
        return await asyncio.to_thread(trade_or_503().kill, bool(payload["enable"]))

    @app.post("/api/trade/rebalance", dependencies=guarded)
    async def trade_rebalance(payload: dict[str, Any]) -> dict[str, Any]:
        if not payload.get("confirm"):
            raise HTTPException(status_code=400, detail="必须带 confirm=true")
        try:
            return await asyncio.to_thread(
                trade_or_503().rebalance_risk,
                str(payload.get("symbol", "")),
                payload.get("target_pct"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/trade/close", dependencies=guarded)
    async def trade_close(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                trade_or_503().manual_close,
                str(payload.get("symbol", "")),
                payload.get("position_side"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/trade/trades", dependencies=guarded)
    async def trade_trades(limit: int = Query(50, ge=1, le=500)) -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().trades_view, limit)

    @app.get("/api/trade/runs", dependencies=guarded)
    async def trade_runs(limit: int = Query(20, ge=1, le=200)) -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().runs_view, limit)

    @app.get("/api/trade/equity", dependencies=guarded)
    async def trade_equity(hours: int = Query(72, ge=1, le=24 * 365)) -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().equity_view, hours)

    @app.post("/api/trade/run", dependencies=guarded)
    async def trade_run(payload: dict[str, Any]) -> dict[str, Any]:
        if not payload.get("confirm"):
            raise HTTPException(status_code=400, detail="必须 confirm=true")
        execute = bool(payload.get("execute", True))
        try:
            return await asyncio.to_thread(
                trade_or_503().run_once, execute=execute, mode=str(payload.get("mode") or "auto")
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"交易运行失败: {exc}") from exc

    @app.get("/api/trade/context", dependencies=guarded)
    async def trade_context() -> dict[str, Any]:
        return await asyncio.to_thread(trade_or_503().context_view)

    @app.get("/api/trade/snapshot", dependencies=guarded)
    async def trade_snapshot() -> dict[str, Any]:
        return await asyncio.to_thread(trade_or_503().dashboard_snapshot)

    @app.get("/api/public/snapshot", tags=["public"])
    async def public_snapshot() -> dict[str, Any]:
        """只读公开快照：内容与看板一致，免令牌，便于外部页面实时拉取。"""
        resp = JSONResponse(await asyncio.to_thread(trade_or_503().dashboard_snapshot))
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/public/pnl", tags=["public"])
    async def public_pnl(days: int = Query(0, ge=0, le=3650),
                         symbol: str | None = None, kind: str | None = None,
                         side: str | None = None, limit: int = Query(2000, ge=1, le=5000)) -> Response:
        """公开只读：历史成交盈亏全景（曲线/回撤/分布/明细），供 /pnl SPA 使用。"""
        svc = trade_or_503()
        data = await asyncio.to_thread(
            svc.pnl_report, days=days, symbol=symbol, kind=kind, side=side, limit=limit)
        # 新闻驱动 shadow（只记录，不下单）：独立字段，保持现有 pnl 字段语义不变。
        try:
            data["shadow"] = await asyncio.to_thread(svc.news_shadow_report, 20)
        except Exception as exc:  # noqa: BLE001
            data["shadow"] = {
                "total": 0, "open": 0, "settled": 0, "win_rate": 0.0,
                "avg_ret_pct": 0.0, "total_ret_pct": 0.0,
                "updated_at": time.time(), "curve": [], "latest": [],
                "error": str(exc)[:200],
            }
        resp = JSONResponse(data)
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/api/trade/task/report", dependencies=guarded)
    async def trade_task_report(payload: dict[str, Any]) -> dict[str, Any]:
        svc = trade_or_503()
        return await asyncio.to_thread(
            svc.record_task_run, str(payload.get("summary") or ""),
            payload.get("steps") or [], str(payload.get("status") or "ok"),
            str(payload.get("kind") or "cron"))

    @app.get("/api/trade/task/reports", dependencies=guarded)
    async def trade_task_reports(limit: int = Query(20, ge=1, le=100)) -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().task_reports, limit)

    @app.get("/api/public/rounds", tags=["public"])
    async def public_rounds(limit: int = Query(8, ge=1, le=30)) -> dict[str, Any]:
        """公开只读：每轮决策的推理链，供看板/手机端展示「这轮到底做了什么」。"""
        svc = trade_or_503()
        rounds = await asyncio.to_thread(svc.round_reports, limit)
        tasks = await asyncio.to_thread(svc.task_reports, 10)
        resp = JSONResponse({"rounds": rounds, "tasks": tasks})
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    REVIEW_DIR = "/home/wmac/astrbot/data/trading/reviews"

    def _review_index(limit: int = 30) -> list[dict[str, Any]]:
        import json as _json
        import pathlib as _pl
        d = _pl.Path(REVIEW_DIR)
        if not d.exists():
            return []
        items: list[dict[str, Any]] = []
        for f in sorted(d.glob("*.md"), reverse=True)[:limit]:
            meta: dict[str, Any] = {}
            side = f.with_suffix(".json")
            if side.exists():
                try:
                    meta = _json.loads(side.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    meta = {}
            items.append({
                "name": f.name, "size": f.stat().st_size, "mtime": f.stat().st_mtime,
                "order_no": meta.get("order_no") or f.stem,
                "window": meta.get("window") or "",
                "verdict": meta.get("verdict") or "",
                "issues": meta.get("issues", 0),
                "net": meta.get("net"), "rounds": meta.get("rounds"),
            })
        return items

    @app.get("/api/public/reviews", tags=["public"])
    async def public_reviews(limit: int = Query(30, ge=1, le=100)) -> dict[str, Any]:
        """公开只读：12 小时复盘工单列表。"""
        resp = JSONResponse({"reviews": await asyncio.to_thread(_review_index, limit)})
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/public/reviews/{name}/download", tags=["public"])
    async def public_review_download(name: str) -> Any:
        import pathlib as _pl
        from fastapi.responses import FileResponse
        safe = _pl.Path(name).name
        path = _pl.Path(REVIEW_DIR) / safe
        if not path.exists():
            return JSONResponse({"error": "not found"}, status_code=404)
        return FileResponse(path, media_type="text/markdown", filename=safe)

    @app.get("/api/public/reviews/{name}", tags=["public"])
    async def public_review_detail(name: str) -> Any:
        """公开只读：单张工单的 Markdown 原文。"""
        import pathlib as _pl
        safe = _pl.Path(name).name
        if not safe.endswith(".md"):
            return JSONResponse({"error": "bad name"}, status_code=400)
        path = _pl.Path(REVIEW_DIR) / safe
        if not path.exists():
            return JSONResponse({"error": "not found"}, status_code=404)
        resp = JSONResponse({"name": safe, "markdown": path.read_text(encoding="utf-8")})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/trade/stats/legs", dependencies=guarded)
    async def trade_stats_legs(days: int = Query(30, ge=1, le=365)) -> dict[str, Any]:
        return await asyncio.to_thread(trade_or_503().stats_legs, days)

    @app.post("/api/trade/stats/shadow/run", dependencies=guarded)
    async def trade_shadow_run() -> dict[str, Any]:
        written = await asyncio.to_thread(trade_or_503().record_signal_outcomes, 80)
        return {"written": written}

    @app.post("/api/trade/admin/prune", dependencies=guarded)
    async def trade_admin_prune() -> dict[str, Any]:
        return await asyncio.to_thread(trade_or_503().prune_data)

    @app.get("/api/trade/diag/symbol-map", dependencies=guarded)
    async def trade_diag_symbol_map(run: bool = Query(False)) -> dict[str, Any]:
        svc = trade_or_503()
        if run:
            return await asyncio.to_thread(svc.validate_symbols)
        with svc._connect() as conn:
            try:
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM symbol_checks ORDER BY ABS(deviation_pct) DESC")]
            except Exception:  # noqa: BLE001
                rows = []
        return {"rows": rows}

    @app.get("/api/trade/diag/structure", dependencies=guarded)
    async def trade_diag_structure(symbol: str = Query(...)) -> dict[str, Any]:
        return await asyncio.to_thread(trade_or_503()._structure, symbol)

    @app.get("/api/trade/diag/shadow", dependencies=guarded)
    async def trade_diag_shadow() -> dict[str, Any]:
        svc = trade_or_503()
        rows = await asyncio.to_thread(svc.shadow_scan, True)
        return {"probe": rows}

    @app.get("/api/trade/scheduler", dependencies=guarded)
    async def trade_scheduler() -> dict[str, Any]:
        svc = trade_or_503()
        th = getattr(svc, "_thread", None)
        with svc._connect() as conn:
            row = conn.execute("SELECT MAX(ts) FROM runs WHERE error IS NULL").fetchone()
        last_ok = float(row[0] or 0) if row else 0.0
        return {"thread_alive": bool(th and th.is_alive()),
                "in_run": bool(getattr(svc, "_in_run", False)),
                "last_ok_run": last_ok,
                "seconds_since_ok": round(time.time() - last_ok, 1) if last_ok else None,
                "interval": 900}

    @app.get("/api/public/news", include_in_schema=False)
    async def public_news(limit: int = Query(30, ge=1, le=200),
                          only_key: bool = Query(False)) -> dict[str, Any]:
        """手机端「头条」页数据：按时间倒序，可选只看 importance ≥2。"""
        svc = trade_or_503()
        with svc._connect() as conn:
            svc._news_ddl(conn)
            sql = ("SELECT ts,title,source,symbols,sentiment,importance,channel,url,kind"
                   " FROM news WHERE dup_of IS NULL")
            if only_key:
                sql += " AND importance >= 2"
            sql += " ORDER BY ts DESC LIMIT ?"
            rows = [dict(r) for r in conn.execute(sql, (limit,))]
        return {"count": len(rows), "ts": __import__("time").time(), "rows": rows}

    @app.get("/api/trade/shadow", dependencies=guarded)
    async def trade_shadow(limit: int = Query(20)) -> dict[str, Any]:
        svc = trade_or_503()
        with svc._connect() as conn:
            svc._shadow_ddl(conn)
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM shadow_reversal ORDER BY id DESC LIMIT ?", (limit,))]
        return {"count": len(rows), "rows": rows}

    @app.get("/api/trade/diag/rotation", dependencies=guarded)
    async def trade_diag_rotation() -> dict[str, Any]:
        """只评估换仓逻辑，不下单：用于确认「仓位已满」时到底有没有在比较机会成本。"""
        svc = trade_or_503()
        def _run() -> dict[str, Any]:
            scan = svc.scan()
            cands = []
            for row in svc.plan(scan):
                cands.append({"symbol": row["symbol"], "side": row["side"], "entry": row["entry"],
                              "tp": row["tp"], "basis": row.get("basis"), "signal_id": row.get("signal_id"),
                              "reason": "basis"})
            pos = svc.positions()
            res = svc._try_rotation(cands, pos, dry_run=True)
            return {"candidates": len(cands), "positions": [p.get("symbol") for p in pos], "result": res}
        return await asyncio.to_thread(_run)

    @app.get("/api/trade/diag/timing", dependencies=guarded)
    async def trade_diag_timing() -> dict[str, Any]:
        """分段计时，定位单轮决策耗时。"""
        import time as _t
        svc = trade_or_503()
        out: dict[str, Any] = {}
        for name, fn in (
            ("account", svc.account),
            ("scan", svc.scan),
            ("context_cards", lambda: svc.context_cards(refresh=True)),
            ("intraday", lambda: svc.intraday_candidates(svc.account())),
            ("positions", svc.positions),
            ("algos", svc.open_algo_orders),
        ):
            t0 = _t.time()
            try:
                await asyncio.to_thread(fn)
                out[name] = round(_t.time() - t0, 2)
            except Exception as exc:  # noqa: BLE001
                out[name] = f"err:{str(exc)[:60]}"
        return out

    @app.get("/api/trade/diag/check", dependencies=guarded)
    async def trade_diag_check(symbol: str = Query(...)) -> dict[str, Any]:
        """只跑开仓前校验，不下单，用于核对盘中链路每一道闸。"""
        svc = trade_or_503()
        acct = await asyncio.to_thread(svc.account)
        cand = None
        for c in await asyncio.to_thread(svc.intraday_candidates, acct):
            if c.get("symbol") == symbol:
                cand = c
                break
        if cand is None:
            return {"symbol": symbol, "found": False}
        ok, reasons, snap = await asyncio.to_thread(svc._pre_trade_checks, cand, acct, record=False)
        return {"symbol": symbol, "found": True, "side": cand.get("side"),
                "passed": ok, "reasons": reasons, "checks": snap.get("checks")}

    @app.get("/api/trade/diag/intraday", dependencies=guarded)
    async def trade_diag_intraday(symbol: str = Query("")) -> dict[str, Any]:
        svc = trade_or_503()
        raw = await asyncio.to_thread(svc.intraday_candidates, svc.account())
        detail: dict[str, Any] = {}
        probe = symbol or "AMDUSDT"
        try:
            tk = await asyncio.to_thread(svc._gw, "GET", "/fapi/v1/ticker/24hr",
                                         {"symbol": probe}, signed=False)
            ks = await asyncio.to_thread(svc._klines, probe)
            detail = {
                "probe": probe,
                "volume": round(float(tk.get("quoteVolume") or 0) / 1e8, 3),
                "volume_min": getattr(svc, "VOLUME_MIN", None),
                "klines": len(ks),
                "volume_attr": getattr(svc, "VOLUME_MIN", "缺失"),
            }
        except Exception as exc:  # noqa: BLE001
            detail = {"probe": probe, "error": str(exc)[:200]}
        return {"count": len(raw), "items": raw[:6],
                "errors": [x for x in raw if "error" in x][:5], "detail": detail}

    @app.get("/api/trade/diag/short-gate", dependencies=guarded)
    async def trade_diag_short_gate(symbol: str = Query(...)) -> dict[str, Any]:
        svc = trade_or_503()
        row = {}
        with svc._connect() as conn:
            r = conn.execute(
                "SELECT basis_pct, funding_apr FROM signals WHERE symbol=? ORDER BY id DESC LIMIT 1",
                (symbol,)).fetchone()
            if r:
                row = {"basis": r["basis_pct"], "funding": r["funding_apr"]}
        allowed, hits, snap = await asyncio.to_thread(svc._short_gate, symbol, row)
        return {"symbol": symbol, "allowed": allowed, "hits": hits, "detail": snap}

    @app.get("/api/trade/stats/edge", dependencies=guarded)
    async def trade_stats_edge(days: int = Query(14, ge=1, le=90)) -> dict[str, Any]:
        return await asyncio.to_thread(trade_or_503().signal_edge, days)

    @app.get("/api/trade/candidates", dependencies=guarded)
    async def trade_candidates(status: str = Query("proposed"),
                               limit: int = Query(50, ge=1, le=200)) -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().candidates_view, status, limit)

    @app.get("/api/trade/candidates/scan", dependencies=guarded)
    async def trade_candidates_scan() -> dict[str, Any]:
        return await asyncio.to_thread(trade_or_503().scan_candidates)

    @app.post("/api/trade/candidates/adopt", dependencies=guarded)
    async def trade_candidates_adopt(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                trade_or_503().adopt_candidate,
                str(payload.get("symbol", "")),
                str(payload.get("sector") or "自选"),
                payload.get("bias"),
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/trade/candidates/reject", dependencies=guarded)
    async def trade_candidates_reject(payload: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(trade_or_503().reject_candidate, str(payload.get("symbol", "")))

    @app.get("/api/trade/earnings", dependencies=guarded)
    async def trade_earnings(limit: int = Query(30, ge=1, le=200)) -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().earnings_view, limit)

    @app.get("/api/trade/earnings/sync", dependencies=guarded)
    async def trade_earnings_sync(days: int = Query(21, ge=1, le=60),
                                  source: str = Query("auto")) -> dict[str, Any]:
        svc = trade_or_503()
        if source == "av":
            return await asyncio.to_thread(svc._sync_earnings_av)
        return await asyncio.to_thread(svc.sync_earnings, days)

    @app.get("/api/trade/news/recent", dependencies=guarded)
    async def trade_news_recent(limit: int = Query(30, ge=1, le=200)) -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().news_recent, limit)

    @app.get("/api/trade/news/sync", dependencies=guarded)
    async def trade_news_sync() -> dict[str, Any]:
        return await asyncio.to_thread(trade_or_503().news_sync)

    @app.get("/api/trade/events", dependencies=guarded)
    async def trade_events(limit: int = Query(50, ge=1, le=500)) -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().events_view, limit)

    @app.post("/api/trade/events", dependencies=guarded)
    async def trade_add_event(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                trade_or_503().add_event,
                str(payload.get("symbol", "ALL")),
                str(payload.get("kind", "事件")),
                str(payload.get("title", "")),
                float(payload.get("ts") or time.time()),
                str(payload.get("impact", "mid")),
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/trade/news", dependencies=guarded)
    async def trade_news() -> dict[str, Any]:
        return await asyncio.to_thread(trade_or_503().news_stats)

    @app.get("/api/trade/news/llm/status", dependencies=guarded)
    async def trade_news_llm_status() -> dict[str, Any]:
        from . import llm_news
        return await asyncio.to_thread(llm_news.status)

    @app.get("/api/trade/news/llm/recent", dependencies=guarded)
    async def trade_news_llm_recent(limit: int = Query(30, ge=1, le=200)) -> list[dict[str, Any]]:
        from . import llm_news
        svc = trade_or_503()
        return await asyncio.to_thread(llm_news.recent, svc.db_path, limit)

    @app.post("/api/trade/news/llm/backfill", dependencies=guarded)
    async def trade_news_llm_backfill(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        from . import llm_news
        from .trading_extra import KEYWORDS
        svc = trade_or_503()
        body = payload or {}
        limit = int(body.get("limit") or 40)
        hours = int(body.get("hours") or 48)
        queued = await asyncio.to_thread(llm_news.backfill, svc.db_path,
                                        list(KEYWORDS.keys()), limit, hours)
        return {"queued": queued}

    @app.get("/api/trade/symbols", dependencies=guarded)
    async def trade_symbols() -> list[dict[str, Any]]:
        return await asyncio.to_thread(trade_or_503().symbols)

    @app.post("/api/trade/symbols", dependencies=guarded)
    async def trade_update_symbol(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                trade_or_503().update_symbol,
                str(payload.get("symbol", "")),
                bias=payload.get("bias"),
                enabled=payload.get("enabled"),
                sector=payload.get("sector"),
                note=payload.get("note"),
                tp_pct=payload.get("tp_pct"),
                sl_pct=payload.get("sl_pct"),
                fund_score=payload.get("fund_score"),
                event_soon=payload.get("event_soon"),
                earnings_date=payload.get("earnings_date"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/auto-live", dependencies=guarded)
    async def auto_live_status() -> dict[str, Any]:
        if auto_live is None:
            raise HTTPException(status_code=503, detail="未配置 Binance 执行节点")
        return await asyncio.to_thread(auto_live.snapshot)

    @app.post("/api/auto-live/arm", dependencies=guarded)
    async def auto_live_arm(payload: dict[str, Any]) -> dict[str, Any]:
        if auto_live is None:
            raise HTTPException(status_code=503, detail="未配置 Binance 执行节点")
        if not payload.get("confirm"):
            raise HTTPException(status_code=400, detail="必须显式确认开启")
        try:
            config = AutoLiveConfig(
                symbol=str(payload.get("symbol", "AMGNUSDT")).upper(),
                capital=float(payload.get("capital", 10)),
                levels=int(payload.get("levels", 4)),
                leverage=float(payload.get("leverage", 1)),
                spacing_bp=float(payload.get("spacing_bp", 100)),
                stop_dd_pct=float(payload.get("stop_dd_pct", 10)),
                max_order_notional=float(payload.get("max_order_notional", 6)),
                max_position_notional=float(payload.get("max_position_notional", 10)),
                daily_loss_limit_pct=float(payload.get("daily_loss_limit_pct", 5)),
                poll_seconds=float(payload.get("poll_seconds", 5)),
            )
            return await asyncio.to_thread(auto_live.arm, config)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/auto-live/disarm", dependencies=guarded)
    async def auto_live_disarm() -> dict[str, Any]:
        if auto_live is None:
            raise HTTPException(status_code=503, detail="未配置 Binance 执行节点")
        return await asyncio.to_thread(auto_live.disarm)

    @app.post("/api/binance/gateway", dependencies=guarded)
    async def binance_gateway(payload: dict[str, Any]) -> dict[str, Any]:
        client = node_or_503()
        return await asyncio.to_thread(node_fetch, lambda: client.gateway(payload))

    @app.get("/api/binance/health", dependencies=guarded)
    async def binance_health() -> dict[str, Any]:
        client = node_or_503()
        payload = await asyncio.to_thread(node_fetch, client.health)
        return {"ok": True, "node_url": client.base_url, "health": payload}

    @app.get("/api/binance/state", dependencies=guarded)
    async def binance_state(symbol: str | None = None) -> dict[str, Any]:
        client = node_or_503()

        def collect() -> dict[str, Any]:
            out: dict[str, Any] = {"node_url": client.base_url, "errors": {}}
            for key, fn in (
                ("health", client.health),
                ("account", client.account),
                ("positions", lambda: client.positions(symbol)),
                ("orders", lambda: client.open_orders(symbol)),
                ("fills", lambda: client.fills(symbol, limit=100)),
                ("income", lambda: client.income(symbol, limit=500)),
                ("history", lambda: client.all_orders(symbol, limit=100)),
                ("insurance", lambda: client.insurance_balance(symbol)),
                ("adl_risk", lambda: client.adl_risk(symbol or "GOOGLUSDT")),
                ("alerts", client.alerts),
            ):
                try:
                    out[key] = fn()
                except BinanceNodeError as exc:  # keep partial data
                    out["errors"][key] = exc.msg
            return out

        return await asyncio.to_thread(collect)

    @app.get("/api/risk", dependencies=guarded)
    async def risk(
        symbol: str | None = None,
        capital: float = Query(10_000, gt=0, le=10_000_000),
        spacing_bp: float = Query(120, gt=0),
        levels: int = Query(30, ge=1, le=500),
        leverage: float = Query(0.5, gt=0, le=10),
    ) -> dict[str, Any]:
        resolved = resolve_symbol(symbol)
        grid = GridParams(spacing_bp=spacing_bp, levels=levels, leverage=leverage)
        profile = await asyncio.to_thread(service.risk_profile, capital, resolved, grid)
        latest = await asyncio.to_thread(store.latest_succeeded, "replay")
        rejections: list[dict[str, Any]] = []
        if latest is not None:
            artifact = await asyncio.to_thread(store.load_artifact, latest["id"])
            rejections = ((artifact or {}).get("orders") or {}).get("rejection_reasons", [])
        return {
            "symbol": resolved,
            "capital": capital,
            "grid": asdict(grid),
            "stop_dd": 0.10,
            "kill_switch": store.get_bool("kill_switch", False),
            "rejections": rejections,
            "latest_run": latest,
            **profile,
        }

    @app.post("/api/settings/kill-switch", dependencies=guarded)
    async def set_kill_switch(payload: KillSwitchRequest) -> dict[str, Any]:
        store.set_setting("kill_switch", "1" if payload.engaged else "0")
        store.audit(
            "risk.kill_switch", "engaged" if payload.engaged else "released", actor="panel"
        )
        return {"kill_switch": payload.engaged}

    @app.get("/api/settings", dependencies=guarded)
    async def settings_view() -> dict[str, Any]:
        return {
            "version": VERSION,
            "auth": {
                "mode": "bearer",
                "token_hint": "…" + settings.token[-4:],
                "cookie": COOKIE_NAME,
            },
            "paths": {
                "data": str(settings.data_dir),
                "var": str(settings.var_dir),
                "web": str(settings.web_dir),
                "web_built": (settings.web_dir / "index.html").is_file(),
            },
            "server": {
                "host": settings.host,
                "port": settings.port,
                "cors_origins": settings.cors_origins,
                "uptime_s": round(time.time() - started_at, 1),
            },
            "symbol": resolve_symbol(None),
            "symbols": visible_symbols(),
            "intervals": list(INTERVALS),
            "modes": MODES,
            "kill_switch": store.get_bool("kill_switch", False),
        }

    @app.get("/api/admin/google", dependencies=admin_guarded)
    async def admin_google(request: Request) -> dict[str, Any]:
        config = google_store.config()
        return {
            "enabled": config.enabled,
            "configured": config.configured,
            "client_id": config.client_id,
            "secret_hint": ("…" + config.client_secret[-4:]) if config.client_secret else "",
            "web_client_id": google_store.web_config()[0],
            "web_secret_hint": ("…" + google_store.web_config()[1][-4:]) if google_store.web_config()[1] else "",
            "redirect_uri": f"{public_base(request)}/api/auth/google/callback",
            "users": await asyncio.to_thread(google_store.list_users),
            "device_flow": True,
            "web_enabled": bool(google_store.web_config()[0] and google_store.web_config()[1]),
        }

    @app.post("/api/admin/google/config", dependencies=admin_guarded)
    async def admin_google_config(payload: AdminGoogleConfig) -> dict[str, Any]:
        config = await asyncio.to_thread(
            google_store.set_config,
            client_id=payload.client_id,
            client_secret=payload.client_secret,
            enabled=payload.enabled,
            clear_secret=payload.clear_secret,
        )
        if payload.web_client_id is not None or payload.web_client_secret is not None or payload.clear_web_secret:
            await asyncio.to_thread(
                google_store.set_web_config,
                client_id=payload.web_client_id,
                client_secret=payload.web_client_secret,
                clear_secret=payload.clear_web_secret,
            )
        store.audit("admin.google_config", "updated", actor="admin")
        return {
            "enabled": config.enabled,
            "configured": config.configured,
            "client_id": config.client_id,
            "secret_hint": ("…" + config.client_secret[-4:]) if config.client_secret else "",
            "web_client_id": google_store.web_config()[0],
            "web_secret_hint": ("…" + google_store.web_config()[1][-4:]) if google_store.web_config()[1] else "",
            "web_enabled": bool(google_store.web_config()[0] and google_store.web_config()[1]),
        }

    @app.post("/api/admin/google/users", dependencies=admin_guarded)
    async def admin_google_add_user(payload: AdminGoogleUser) -> dict[str, Any]:
        try:
            user = await asyncio.to_thread(
                google_store.add_user,
                payload.email,
                payload.name,
                "admin",
                payload.is_admin,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        store.audit("admin.google_user_add", user["email"], actor="admin")
        return {"user": user}

    @app.patch("/api/admin/google/users", dependencies=admin_guarded)
    async def admin_google_set_role(payload: AdminGoogleRole) -> dict[str, Any]:
        ok = await asyncio.to_thread(google_store.set_admin, payload.email, payload.is_admin)
        if not ok:
            raise HTTPException(status_code=404, detail="账号不存在")
        store.audit(
            "admin.google_user_role",
            f"{payload.email.lower()}={'admin' if payload.is_admin else 'panel'}",
            actor="admin",
        )
        return {"ok": True, "email": payload.email.lower(), "is_admin": payload.is_admin}

    @app.delete("/api/admin/google/users", dependencies=admin_guarded)
    async def admin_google_remove_user(email: str = Query(..., min_length=3, max_length=254)) -> dict[str, Any]:
        removed = await asyncio.to_thread(google_store.remove_user, email)
        store.audit("admin.google_user_remove", email.lower(), actor="admin")
        return {"removed": removed}

    @app.get("/api/audit", dependencies=guarded)
    async def audit_log(limit: int = Query(60, ge=1, le=500)) -> dict[str, Any]:
        return {"entries": await asyncio.to_thread(store.list_audit, limit=limit)}

    # -- websocket --------------------------------------------------------

    @app.websocket("/ws")
    async def market_stream(
        websocket: WebSocket,
        token: str | None = Query(default=None),
        symbol: str | None = Query(default=None),
    ) -> None:
        supplied = token or websocket.cookies.get(COOKIE_NAME, "")
        if actor_for(supplied) is None:
            await websocket.close(code=4401)
            return
        await websocket.accept()
        available = service.symbols()
        chosen = (symbol or settings.symbol).upper()
        if chosen not in available:
            chosen = available[0] if available else settings.symbol
        try:
            while True:
                snapshot = await service.market_snapshot(chosen)
                await websocket.send_json(
                    {
                        "type": "market",
                        "symbol": chosen,
                        "data": snapshot,
                        "sent_at": datetime.now(timezone.utc)
                        .isoformat(timespec="seconds")
                        .replace("+00:00", "Z"),
                    }
                )
                await asyncio.sleep(3)
        except (WebSocketDisconnect, RuntimeError):
            return

    # -- SPA --------------------------------------------------------------

    web_root = settings.web_dir.resolve()

    @app.get("/", include_in_schema=False)
    async def root_board(request: Request) -> Response:
        """根路径：手机 UA 直接跳手机版，避免 APK WebView 先渲染桌面版再跳转。"""
        ua = (request.headers.get("user-agent") or "").lower()
        if any(k in ua for k in ("android", "iphone", "ipad", "mobile")):
            # 直接直出手机版，省掉一次 302 往返（隧道下约 1.5s）
            mob = LIVE_DIR / "m.html"
            if mob.is_file():
                return FileResponse(mob, media_type="text/html",
                                    headers={"Cache-Control": "no-store"})
            return RedirectResponse("/m.html", status_code=302,
                                    headers={"Cache-Control": "no-store"})
        board = LIVE_DIR / "dashboard.html"
        if not board.is_file():
            board = settings.web_dir / "dashboard.html"
        if board.is_file():
            return FileResponse(board, headers={"Cache-Control": "no-store"})
        index = settings.web_dir / "index.html"
        if index.is_file():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return JSONResponse({"detail": "看板尚未生成"}, status_code=503)

    # 看板类页面统一从 trading 目录直出（生成器写这里），
    # 避免 web/dist 里的历史副本在不同入口显示出不同版本。
    LIVE_DIR = pathlib.Path("/home/wmac/astrbot/data/trading")
    LIVE_PAGES = ("dashboard", "m", "candidates", "reviews", "reports")

    @app.get("/{page_name}.html", include_in_schema=False)
    async def live_page(page_name: str) -> Response:
        # 历史盈亏已迁到 React SPA（/pnl），不再直出旧静态 pnl.html。
        # 旧书签统一 302 到 SPA，避免继续命中 trading/pnl.html。
        if page_name == "pnl":
            return RedirectResponse("/pnl", status_code=302,
                                    headers={"Cache-Control": "no-store"})
        if page_name in LIVE_PAGES:
            page = LIVE_DIR / f"{page_name}.html"
            if page.is_file():
                return FileResponse(page, media_type="text/html",
                                    headers={"Cache-Control": "no-store"})
        # 其他静态 html（登录页、旧页面等）继续走 web/dist
        fallback = settings.web_dir / f"{page_name}.html"
        if fallback.is_file():
            return FileResponse(fallback, media_type="text/html",
                                headers={"Cache-Control": "no-cache"})
        raise HTTPException(status_code=404, detail="not found")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> Response:
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404, detail="not found")
        # 废弃后台：/admin 及其目录产物（web/dist/admin）不再对外暴露。
        # 这里显式 404，避免 catch-all 把目录 index.html 直接当静态页返回。
        if path == "admin" or path.startswith("admin/"):
            raise HTTPException(status_code=404, detail="not found")
        if path:
            target = (web_root / path).resolve()
            # 目录请求（如 /download/）要返回目录下的 index.html，
            # 否则会落到 SPA 首页，被前端登录守卫接管，出现「点下载跳登录」的死循环。
            if target.is_dir() and (target / "index.html").is_file():
                target = (target / "index.html").resolve()
            if target.is_file() and (target == web_root or web_root in target.parents):
                cache = (
                    "public, max-age=31536000, immutable"
                    if path.startswith("assets/")
                    else "no-cache"
                )
                return FileResponse(target, headers={"Cache-Control": cache})
        index = web_root / "index.html"
        if index.is_file():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return JSONResponse(
            {"detail": "web UI not built. Run: cd web && pnpm install && pnpm build"},
            status_code=503,
        )

    return app


app = create_app()
