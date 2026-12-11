"""内置无头浏览器会话管理与安全路由（基于 Playwright，优先复用本机 Chrome/Edge）。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from app.core.config import settings
from app.core.security import (
    PathEscapeError,
    is_link,
    is_repo_exec_config_trusted,
    is_sensitive_relative_path,
    resolve_within,
)

logger = logging.getLogger(__name__)

VIEWPORT_PRESETS: dict[str, dict[str, int]] = {
    "desktop": {"width": 1280, "height": 800},
    "mobile": {"width": 390, "height": 844},
}

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_DANGEROUS_SCHEMES = frozenset(
    {"javascript", "vbscript", "chrome", "chrome-extension", "edge", "about", "data", "blob"}
)
_MAX_CONSOLE_BUFFER = 200
_MAX_EVAL_RESULT_CHARS = 12_000
_CDN_SUBRESOURCE_TYPES = frozenset({"script", "stylesheet", "font", "fetch", "xhr", "other"})


def _allowed_cdn_hosts() -> frozenset[str]:
    """解析允许只读加载的公共前端静态 CDN 域名列表。"""
    raw = str(getattr(settings, "browser_allowed_cdn_hosts", "") or "")
    return frozenset(h.strip().lower() for h in re.split(r"[,;\s]+", raw) if h.strip())


@dataclass(frozen=True, slots=True)
class BrowserConsoleEntry:
    """浏览器控制台输出或未捕获异常条目。"""

    level: str
    text: str
    location: str = ""
    timestamp_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "text": self.text,
            "location": self.location,
            "timestamp_ms": self.timestamp_ms,
        }


@dataclass
class BrowserSession:
    """按会话隔离的无头浏览器上下文与页面状态。"""

    session_id: str
    workspace_root: Path
    trusted: bool
    context: Any
    page: Any
    console_logs: deque[BrowserConsoleEntry] = field(
        default_factory=lambda: deque(maxlen=_MAX_CONSOLE_BUFFER)
    )
    page_errors: deque[BrowserConsoleEntry] = field(
        default_factory=lambda: deque(maxlen=_MAX_CONSOLE_BUFFER)
    )
    blocked_urls: deque[str] = field(default_factory=lambda: deque(maxlen=30))
    last_used: float = field(default_factory=time.monotonic)
    current_url: str = ""
    viewport: dict[str, int] = field(default_factory=lambda: dict(VIEWPORT_PRESETS["desktop"]))
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _is_loopback_host(host: str) -> bool:
    return host.strip().lower().strip("[]") in _LOOPBACK_HOSTS


def _file_uri_to_path(uri: str) -> Path:
    parsed = urlsplit(uri)
    raw_path = urllib.request.url2pathname(unquote(parsed.path or ""))
    return Path(raw_path)


def _validate_local_file(workspace_root: Path, candidate: Path | str) -> Path:
    root = workspace_root.expanduser().resolve()
    try:
        resolved = resolve_within(root, candidate)
    except PathEscapeError as exc:
        raise ValueError(f"path escapes workspace root: {candidate}") from exc
    if is_link(resolved):
        raise ValueError(f"symlink is not allowed: {candidate}")
    if not resolved.exists():
        raise FileNotFoundError(f"file not found: {candidate}")
    if not resolved.is_file():
        raise ValueError(f"target is not a file: {candidate}")
    rel = resolved.relative_to(root).as_posix()
    if is_sensitive_relative_path(rel):
        raise ValueError(f"sensitive path is forbidden: {rel}")
    return resolved


def resolve_browser_target(
    raw_target: str,
    *,
    workspace_root: Path,
    trusted: bool,
    allow_external: bool = False,
) -> tuple[str, str]:
    """校验并规范化浏览器目标地址，返回 ``(normalized_url, target_kind)``。"""
    target = str(raw_target or "").strip()
    if not target:
        raise ValueError("target is required")

    parsed = urlsplit(target)
    scheme = parsed.scheme.lower()

    # Windows 盘符路径（如 D:\...）会被 urlsplit 解析为单字母 scheme，需排除盘符误判。
    has_explicit_scheme = bool(scheme) and (len(scheme) > 1 or target.lower().startswith("file:"))
    if has_explicit_scheme:
        if scheme in _DANGEROUS_SCHEMES:
            raise ValueError(f"disallowed URL scheme: {scheme}")
        if scheme in {"http", "https"}:
            host = (parsed.hostname or "").strip().lower()
            if not host:
                raise ValueError("URL host is required")
            if _is_loopback_host(host):
                if not trusted:
                    raise ValueError(
                        "未信任工作区禁止访问宿主机回环服务，请先在设置中开启「信任工作区」"
                    )
                return target, "url"
            if not (trusted and allow_external):
                raise ValueError(
                    "外部网络 URL 已被安全策略拦截（仅受信任工作区且开启 browser_allow_external_urls 时允许）"
                )
            return target, "url"
        if scheme == "file":
            local_path = _file_uri_to_path(target)
            resolved = _validate_local_file(workspace_root, local_path)
            return resolved.as_uri(), "local_file"
        raise ValueError(f"unsupported URL scheme: {scheme}")

    resolved = _validate_local_file(workspace_root, target)
    return resolved.as_uri(), "local_file"


def _resolve_viewport(
    preset: str | None = None,
    width: int | None = None,
    height: int | None = None,
) -> dict[str, int]:
    if preset:
        key = preset.strip().lower()
        if key not in VIEWPORT_PRESETS:
            raise ValueError(f"unknown viewport preset: {preset} (expected desktop or mobile)")
        return dict(VIEWPORT_PRESETS[key])
    if width is not None or height is not None:
        w = int(width if width is not None else VIEWPORT_PRESETS["desktop"]["width"])
        h = int(height if height is not None else VIEWPORT_PRESETS["desktop"]["height"])
        if not (200 <= w <= 3840 and 200 <= h <= 3840):
            raise ValueError("viewport width and height must be between 200 and 3840")
        return {"width": w, "height": h}
    return dict(VIEWPORT_PRESETS["desktop"])


class BrowserSessionManager:
    """管理基于 Playwright 的无头浏览器实例与按会话隔离页面。"""

    def __init__(self, *, idle_timeout_s: float | None = None) -> None:
        self._idle_timeout_s = float(
            idle_timeout_s if idle_timeout_s is not None else settings.browser_idle_timeout_s
        )
        self._playwright: Any = None
        self._browser: Any = None
        self._browser_channel: str = ""
        self._sessions: dict[str, BrowserSession] = {}
        self._manager_lock = asyncio.Lock()

    async def _ensure_browser(self) -> Any:
        if self._browser is not None:
            try:
                if self._browser.is_connected():
                    return self._browser
            except Exception:
                pass
            await self._close_browser_process()

        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError(
                "playwright 未安装，无法启动内置无头浏览器（请在 backend 执行 uv sync）"
            ) from exc

        self._playwright = await async_playwright().start()
        launch_args = [
            "--enable-webgl",
            "--ignore-gpu-blocklist",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        custom_exe = str(getattr(settings, "browser_executable_path", "") or "").strip()
        if custom_exe:
            self._browser = await self._playwright.chromium.launch(
                executable_path=custom_exe,
                headless=True,
                args=launch_args,
            )
            self._browser_channel = f"custom:{custom_exe}"
            return self._browser

        last_err: Exception | None = None
        for channel in ("chrome", "msedge", None):
            try:
                kwargs: dict[str, Any] = {"headless": True, "args": launch_args}
                if channel is not None:
                    kwargs["channel"] = channel
                self._browser = await self._playwright.chromium.launch(**kwargs)
                self._browser_channel = channel or "chromium"
                return self._browser
            except Exception as exc:
                last_err = exc
                logger.debug("launch headless browser channel=%s failed: %s", channel, exc)

        await self._close_browser_process()
        raise RuntimeError(f"未能启动无头浏览器（Chrome/Edge/Chromium 均不可用）：{last_err}")

    async def _close_browser_process(self) -> None:
        browser = self._browser
        pw = self._playwright
        self._browser = None
        self._playwright = None
        self._browser_channel = ""
        if browser is not None:
            try:
                await browser.close()
            except Exception:
                pass
        if pw is not None:
            try:
                await pw.stop()
            except Exception:
                pass

    async def _evict_idle_locked(self) -> None:
        if self._idle_timeout_s <= 0:
            return
        now = time.monotonic()
        expired = [
            sid
            for sid, sess in self._sessions.items()
            if (now - sess.last_used) > self._idle_timeout_s
        ]
        for sid in expired:
            sess = self._sessions.pop(sid, None)
            if sess is not None:
                try:
                    await sess.context.close()
                except Exception:
                    pass

    def _build_route_handler(
        self,
        workspace_root: Path,
        trusted: bool,
        allow_external: bool,
        blocked_urls: deque[str] | None = None,
    ):
        root_resolved = workspace_root.expanduser().resolve()

        def _record_blocked(url: str) -> None:
            if blocked_urls is not None and url and url not in blocked_urls:
                blocked_urls.append(url)

        async def _route_handler(route: Any) -> None:
            req = route.request
            req_url = str(req.url or "")
            parsed = urlsplit(req_url)
            scheme = parsed.scheme.lower()
            if scheme in {"data", "blob", "about"}:
                await route.continue_()
                return
            if scheme == "file":
                try:
                    local_path = _file_uri_to_path(req_url)
                    _validate_local_file(root_resolved, local_path)
                    await route.continue_()
                except Exception:
                    _record_blocked(req_url)
                    await route.abort("blockedbyclient")
                return
            if scheme in {"http", "https"}:
                host = (parsed.hostname or "").strip().lower()
                if _is_loopback_host(host) and trusted:
                    await route.continue_()
                    return
                if trusted and allow_external:
                    await route.continue_()
                    return
                # 仅放行公共前端静态 CDN 的只读 GET 子资源，严防顶层导航与写请求外泄。
                is_cdn_allowed = bool(getattr(settings, "browser_allow_cdn_subresources", True))
                method = str(getattr(req, "method", "GET") or "GET").upper()
                res_type = str(getattr(req, "resource_type", "other") or "other").lower()
                try:
                    is_nav = bool(req.is_navigation_request())
                except Exception:
                    is_nav = False
                if (
                    scheme == "https"
                    and is_cdn_allowed
                    and method == "GET"
                    and not is_nav
                    and res_type in _CDN_SUBRESOURCE_TYPES
                    and host in _allowed_cdn_hosts()
                ):
                    await route.continue_()
                    return
                _record_blocked(req_url)
                await route.abort("blockedbyclient")
                return
            _record_blocked(req_url)
            await route.abort("blockedbyclient")

        return _route_handler

    async def _get_or_create_session(
        self,
        session_id: str,
        *,
        workspace_root: Path,
        trusted: bool,
        viewport: dict[str, int],
    ) -> BrowserSession:
        allow_external = bool(getattr(settings, "browser_allow_external_urls", False))
        async with self._manager_lock:
            await self._evict_idle_locked()
            existing = self._sessions.get(session_id)
            if existing is not None:
                # 若工作区信任状态或根目录发生变更，重建隔离上下文以保证路由规则立即生效。
                if (
                    existing.workspace_root == workspace_root.resolve()
                    and existing.trusted == trusted
                ):
                    existing.last_used = time.monotonic()
                    return existing
                self._sessions.pop(session_id, None)
                try:
                    await existing.context.close()
                except Exception:
                    pass

            browser = await self._ensure_browser()
            context = await browser.new_context(viewport=viewport)
            blocked_urls: deque[str] = deque(maxlen=30)
            await context.route(
                "**/*",
                self._build_route_handler(workspace_root, trusted, allow_external, blocked_urls),
            )
            page = await context.new_page()
            sess = BrowserSession(
                session_id=session_id,
                workspace_root=workspace_root.resolve(),
                trusted=trusted,
                context=context,
                page=page,
                blocked_urls=blocked_urls,
                viewport=dict(viewport),
            )

            def _on_console(msg: Any) -> None:
                try:
                    loc = msg.location or {}
                    loc_str = ""
                    if isinstance(loc, dict) and loc.get("url"):
                        loc_str = f"{loc.get('url')}:{loc.get('lineNumber', 0)}"
                    sess.console_logs.append(
                        BrowserConsoleEntry(
                            level=str(getattr(msg, "type", "log") or "log").lower(),
                            text=str(getattr(msg, "text", "") or ""),
                            location=loc_str,
                            timestamp_ms=int(time.time() * 1000),
                        )
                    )
                except Exception:
                    pass

            def _on_pageerror(err: Any) -> None:
                try:
                    sess.page_errors.append(
                        BrowserConsoleEntry(
                            level="pageerror",
                            text=str(err),
                            timestamp_ms=int(time.time() * 1000),
                        )
                    )
                except Exception:
                    pass

            page.on("console", _on_console)
            page.on("pageerror", _on_pageerror)
            self._sessions[session_id] = sess
            return sess

    async def _require_session(self, session_id: str) -> BrowserSession:
        async with self._manager_lock:
            await self._evict_idle_locked()
            sess = self._sessions.get(session_id)
            if sess is None:
                raise RuntimeError("当前会话尚未打开浏览器页面，请先调用 browser_open")
            sess.last_used = time.monotonic()
            return sess

    @staticmethod
    def _blocked_payload(sess: BrowserSession) -> dict[str, Any]:
        if not sess.blocked_urls:
            return {}
        return {
            "blocked_external_urls": list(sess.blocked_urls),
            "blocked_external_hint": (
                "以上外域请求被内置无头浏览器安全策略拦截（并非用户真实浏览器断网）。"
                "若需加载 Three.js 等标准前端库，请改用受支持的公共静态 CDN"
                "（如 cdn.jsdelivr.net / unpkg.com / cdnjs.cloudflare.com / esm.sh），"
                "严禁因此从零手写山寨 Three.js 替代引擎。"
            ),
        }

    @staticmethod
    def _error_summary(sess: BrowserSession) -> tuple[int, int, list[dict[str, Any]]]:
        console_errors = [item for item in sess.console_logs if item.level == "error"]
        page_errs = list(sess.page_errors)
        recent = [item.to_dict() for item in (page_errs[-5:] + console_errors[-5:])[-8:]]
        return len(console_errors), len(page_errs), recent

    async def open(
        self,
        session_id: str,
        *,
        target: str,
        workspace_root: Path,
        trust_root: Path | None = None,
        viewport_preset: str | None = None,
        width: int | None = None,
        height: int | None = None,
        wait_ms: int = 300,
        timeout_ms: int = 15000,
    ) -> dict[str, Any]:
        """在会话隔离的无头浏览器中打开工作区文件或本地 URL。"""
        ws_resolved = Path(workspace_root).expanduser().resolve()
        trust_resolved = Path(trust_root or ws_resolved).expanduser().resolve()
        trusted = is_repo_exec_config_trusted(trust_resolved)
        allow_external = bool(getattr(settings, "browser_allow_external_urls", False))

        resolved_url, target_kind = resolve_browser_target(
            target,
            workspace_root=ws_resolved,
            trusted=trusted,
            allow_external=allow_external,
        )
        vp = _resolve_viewport(viewport_preset, width, height)
        sess = await self._get_or_create_session(
            session_id,
            workspace_root=ws_resolved,
            trusted=trusted,
            viewport=vp,
        )
        async with sess.lock:
            sess.console_logs.clear()
            sess.page_errors.clear()
            sess.blocked_urls.clear()
            if sess.viewport != vp:
                await sess.page.set_viewport_size(vp)
                sess.viewport = dict(vp)
            await sess.page.goto(
                resolved_url,
                wait_until="domcontentloaded",
                timeout=max(1000, min(int(timeout_ms), 60000)),
            )
            if wait_ms > 0:
                await sess.page.wait_for_timeout(min(int(wait_ms), 10000))
            sess.current_url = str(sess.page.url or resolved_url)
            sess.last_used = time.monotonic()
            title = await sess.page.title()
            c_err_cnt, p_err_cnt, recent = self._error_summary(sess)
            return {
                "ok": True,
                "url": sess.current_url,
                "target_kind": target_kind,
                "title": title,
                "viewport": dict(sess.viewport),
                "browser_channel": self._browser_channel or "chromium",
                "console_count": len(sess.console_logs),
                "console_error_count": c_err_cnt,
                "page_error_count": p_err_cnt,
                "error_count": c_err_cnt + p_err_cnt,
                "recent_errors": recent,
                **self._blocked_payload(sess),
            }

    async def screenshot(
        self,
        session_id: str,
        *,
        full_page: bool = False,
        region: dict[str, Any] | None = None,
        wait_ms: int = 0,
    ) -> tuple[bytes, dict[str, Any]]:
        """截取当前无头页面图像并返回 PNG 字节与状态摘要。"""
        sess = await self._require_session(session_id)
        async with sess.lock:
            if wait_ms > 0:
                await sess.page.wait_for_timeout(min(int(wait_ms), 10000))
            kwargs: dict[str, Any] = {"type": "png", "full_page": bool(full_page)}
            norm_region: dict[str, float] | None = None
            if isinstance(region, dict):
                rx = max(0.0, float(region.get("x", 0)))
                ry = max(0.0, float(region.get("y", 0)))
                rw = max(1.0, float(region.get("width", 200)))
                rh = max(1.0, float(region.get("height", 200)))
                norm_region = {"x": rx, "y": ry, "width": rw, "height": rh}
                kwargs["clip"] = norm_region
                kwargs["full_page"] = False
            png_bytes = await sess.page.screenshot(**kwargs)
            sess.last_used = time.monotonic()
            c_err_cnt, p_err_cnt, recent = self._error_summary(sess)
            meta = {
                "ok": True,
                "url": str(sess.page.url or sess.current_url),
                "viewport": dict(sess.viewport),
                "full_page": bool(kwargs["full_page"]),
                "region": norm_region,
                "console_error_count": c_err_cnt,
                "page_error_count": p_err_cnt,
                "error_count": c_err_cnt + p_err_cnt,
                "recent_errors": recent,
                **self._blocked_payload(sess),
            }
            return png_bytes, meta

    async def console(
        self,
        session_id: str,
        *,
        only_errors: bool = False,
        limit: int = 50,
        clear: bool = False,
    ) -> dict[str, Any]:
        """读取当前页面积累的控制台日志与未捕获脚本异常。"""
        sess = await self._require_session(session_id)
        async with sess.lock:
            bound = max(1, min(int(limit), 200))
            logs = list(sess.console_logs)
            if only_errors:
                logs = [item for item in logs if item.level in {"error", "warning", "assert"}]
            page_errs = list(sess.page_errors)
            c_err_cnt, p_err_cnt, _ = self._error_summary(sess)
            result = {
                "ok": True,
                "url": str(sess.page.url or sess.current_url),
                "console_logs": [item.to_dict() for item in logs[-bound:]],
                "page_errors": [item.to_dict() for item in page_errs[-bound:]],
                "console_count": len(sess.console_logs),
                "console_error_count": c_err_cnt,
                "page_error_count": p_err_cnt,
                "error_count": c_err_cnt + p_err_cnt,
                **self._blocked_payload(sess),
            }
            if clear:
                sess.console_logs.clear()
                sess.page_errors.clear()
            sess.last_used = time.monotonic()
            return result

    async def eval_js(
        self,
        session_id: str,
        *,
        script: str,
        timeout_ms: int = 10000,
    ) -> dict[str, Any]:
        """在页面上下文执行 JS 探针或检查脚本并安全序列化返回值。"""
        code = str(script or "").strip()
        if not code:
            raise ValueError("script is required")
        sess = await self._require_session(session_id)
        async with sess.lock:
            timeout_s = max(0.5, min(float(timeout_ms) / 1000.0, 30.0))
            value = await asyncio.wait_for(sess.page.evaluate(code), timeout=timeout_s)
            sess.last_used = time.monotonic()
            try:
                encoded = json.dumps(value, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                encoded = json.dumps(str(value), ensure_ascii=False)
            truncated = len(encoded) > _MAX_EVAL_RESULT_CHARS
            if truncated:
                result_out: Any = encoded[:_MAX_EVAL_RESULT_CHARS]
            else:
                result_out = value
            c_err_cnt, p_err_cnt, recent = self._error_summary(sess)
            return {
                "ok": True,
                "url": str(sess.page.url or sess.current_url),
                "result": result_out,
                "truncated": truncated,
                "console_error_count": c_err_cnt,
                "page_error_count": p_err_cnt,
                "error_count": c_err_cnt + p_err_cnt,
                "recent_errors": recent,
            }

    async def _perform_single_action(
        self,
        page: Any,
        *,
        action: str,
        selector: str | None = None,
        x: float | None = None,
        y: float | None = None,
        to_x: float | None = None,
        to_y: float | None = None,
        text: str | None = None,
        key: str | None = None,
        delta_x: float | None = None,
        delta_y: float | None = None,
        wait_ms: int = 200,
        steps: int = 12,
    ) -> dict[str, Any]:
        """在指定 page 上执行单个真实交互动作（含新增的 wheel 滚轮）。"""
        act = str(action or "").strip().lower()
        if not act:
            raise ValueError("action is required")

        summary: dict[str, Any] = {"action": act}
        if act == "click":
            if selector:
                await page.locator(selector).first.click(timeout=10000)
            elif x is not None and y is not None:
                await page.mouse.click(float(x), float(y))
            else:
                raise ValueError("click requires selector or (x, y)")
        elif act == "hover":
            if selector:
                await page.locator(selector).first.hover(timeout=10000)
            elif x is not None and y is not None:
                await page.mouse.move(float(x), float(y))
            else:
                raise ValueError("hover requires selector or (x, y)")
        elif act == "drag":
            if to_x is None or to_y is None:
                raise ValueError("drag requires to_x and to_y")
            start_x, start_y = x, y
            if (start_x is None or start_y is None) and selector:
                box = await page.locator(selector).first.bounding_box(timeout=10000)
                if not box:
                    raise ValueError(f"cannot locate bounding box for selector: {selector}")
                start_x = float(box["x"] + box["width"] / 2.0)
                start_y = float(box["y"] + box["height"] / 2.0)
            if start_x is None or start_y is None:
                raise ValueError("drag requires (x, y) or selector")
            await page.mouse.move(float(start_x), float(start_y))
            await page.mouse.down()
            await page.mouse.move(float(to_x), float(to_y), steps=max(2, min(int(steps), 60)))
            await page.mouse.up()
        elif act == "fill":
            if not selector:
                raise ValueError("fill requires selector")
            await page.locator(selector).first.fill(str(text or ""), timeout=10000)
        elif act == "select":
            if not selector:
                raise ValueError("select requires selector")
            await page.locator(selector).first.select_option(str(text or ""), timeout=10000)
        elif act == "press":
            if not key:
                raise ValueError("press requires key")
            if selector:
                await page.locator(selector).first.press(str(key), timeout=10000)
            else:
                await page.keyboard.press(str(key))
        elif act == "wheel":
            if selector:
                box = await page.locator(selector).first.bounding_box(timeout=10000)
                if not box:
                    raise ValueError(f"cannot locate bounding box for selector: {selector}")
                await page.mouse.move(
                    float(box["x"] + box["width"] / 2.0),
                    float(box["y"] + box["height"] / 2.0),
                )
            elif x is not None and y is not None:
                await page.mouse.move(float(x), float(y))
            dx = float(delta_x or 0.0)
            dy = float(delta_y or 0.0)
            await page.mouse.wheel(dx, dy)
            summary["delta_x"] = dx
            summary["delta_y"] = dy
        elif act == "wait":
            pass
        else:
            raise ValueError(f"unsupported interact action: {act}")

        if wait_ms > 0:
            await page.wait_for_timeout(min(int(wait_ms), 15000))
        return summary

    @staticmethod
    def _build_screenshot_kwargs(
        *,
        full_page: bool = False,
        region: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"type": "png", "full_page": bool(full_page)}
        if isinstance(region, dict):
            rx = max(0.0, float(region.get("x", 0)))
            ry = max(0.0, float(region.get("y", 0)))
            rw = max(1.0, float(region.get("width", 200)))
            rh = max(1.0, float(region.get("height", 200)))
            kwargs["clip"] = {"x": rx, "y": ry, "width": rw, "height": rh}
            kwargs["full_page"] = False
        return kwargs

    async def interact(
        self,
        session_id: str,
        *,
        action: str,
        selector: str | None = None,
        x: float | None = None,
        y: float | None = None,
        to_x: float | None = None,
        to_y: float | None = None,
        text: str | None = None,
        key: str | None = None,
        delta_x: float | None = None,
        delta_y: float | None = None,
        wait_ms: int = 200,
        steps: int = 12,
    ) -> dict[str, Any]:
        """在当前页面执行真实交互动作（click/drag/fill/press/hover/select/wheel/wait）。"""
        sess = await self._require_session(session_id)
        async with sess.lock:
            page = sess.page
            summary = await self._perform_single_action(
                page,
                action=action,
                selector=selector,
                x=x,
                y=y,
                to_x=to_x,
                to_y=to_y,
                text=text,
                key=key,
                delta_x=delta_x,
                delta_y=delta_y,
                wait_ms=wait_ms,
                steps=steps,
            )
            sess.current_url = str(page.url or sess.current_url)
            sess.last_used = time.monotonic()
            c_err_cnt, p_err_cnt, recent = self._error_summary(sess)
            return {
                "ok": True,
                **summary,
                "url": sess.current_url,
                "console_error_count": c_err_cnt,
                "page_error_count": p_err_cnt,
                "error_count": c_err_cnt + p_err_cnt,
                "recent_errors": recent,
                **self._blocked_payload(sess),
            }

    async def interact_batch(
        self,
        session_id: str,
        *,
        actions: list[dict[str, Any]],
        capture_final_screenshot: bool = False,
        full_page: bool = False,
        region: dict[str, Any] | None = None,
        max_actions: int = 15,
        max_screenshots: int = 2,
    ) -> tuple[dict[str, Any], list[tuple[str, bytes]]]:
        """在单次工具调用内按序执行一组真实交互动作，并受限收集最多 2 张关键状态截图。"""
        if not isinstance(actions, list) or not actions:
            raise ValueError("actions must be a non-empty list")
        if len(actions) > max_actions:
            raise ValueError(f"actions length {len(actions)} exceeds limit {max_actions}")

        sess = await self._require_session(session_id)
        async with sess.lock:
            page = sess.page
            step_summaries: list[dict[str, Any]] = []
            screenshots: list[tuple[str, bytes]] = []
            mid_budget = max(0, max_screenshots - (1 if capture_final_screenshot else 0))

            for idx, item in enumerate(actions):
                if not isinstance(item, dict):
                    raise ValueError(f"actions[{idx}] must be an object")
                step_wait = int(item.get("wait_ms") if item.get("wait_ms") is not None else 200)
                step_steps = int(item.get("steps") or 12)
                resolved_to_x = (
                    item.get("to_x") if item.get("to_x") is not None else item.get("end_x")
                )
                resolved_to_y = (
                    item.get("to_y") if item.get("to_y") is not None else item.get("end_y")
                )
                resolved_text = (
                    item.get("text") if item.get("text") is not None else item.get("value")
                )
                summary = await self._perform_single_action(
                    page,
                    action=str(item.get("action") or ""),
                    selector=item.get("selector"),
                    x=item.get("x"),
                    y=item.get("y"),
                    to_x=resolved_to_x,
                    to_y=resolved_to_y,
                    text=resolved_text,
                    key=item.get("key"),
                    delta_x=item.get("delta_x"),
                    delta_y=item.get("delta_y"),
                    wait_ms=step_wait,
                    steps=step_steps,
                )
                step_record: dict[str, Any] = {"index": idx, **summary}
                if bool(item.get("screenshot")) and len(screenshots) < mid_budget:
                    shot_kwargs = self._build_screenshot_kwargs(
                        full_page=full_page,
                        region=item.get("region")
                        if isinstance(item.get("region"), dict)
                        else region,
                    )
                    png_bytes = await page.screenshot(**shot_kwargs)
                    shot_name = f"interact_step_{idx}.png"
                    screenshots.append((shot_name, png_bytes))
                    step_record["screenshot"] = shot_name
                step_summaries.append(step_record)

            if capture_final_screenshot and len(screenshots) < max_screenshots:
                shot_kwargs = self._build_screenshot_kwargs(full_page=full_page, region=region)
                png_bytes = await page.screenshot(**shot_kwargs)
                screenshots.append(("interact_final.png", png_bytes))

            sess.current_url = str(page.url or sess.current_url)
            sess.last_used = time.monotonic()
            c_err_cnt, p_err_cnt, recent = self._error_summary(sess)
            payload = {
                "ok": True,
                "actions_count": len(step_summaries),
                "steps": step_summaries,
                "url": sess.current_url,
                "console_error_count": c_err_cnt,
                "page_error_count": p_err_cnt,
                "error_count": c_err_cnt + p_err_cnt,
                "recent_errors": recent,
                **self._blocked_payload(sess),
            }
            return payload, screenshots

    async def resize(
        self,
        session_id: str,
        *,
        preset: str | None = None,
        width: int | None = None,
        height: int | None = None,
        wait_ms: int = 150,
    ) -> dict[str, Any]:
        """调整当前浏览器页面视口尺寸（支持 desktop/mobile 预设或自定义宽高）。"""
        sess = await self._require_session(session_id)
        vp = _resolve_viewport(preset, width, height)
        async with sess.lock:
            await sess.page.set_viewport_size(vp)
            sess.viewport = dict(vp)
            if wait_ms > 0:
                await sess.page.wait_for_timeout(min(int(wait_ms), 10000))
            sess.last_used = time.monotonic()
            c_err_cnt, p_err_cnt, recent = self._error_summary(sess)
            return {
                "ok": True,
                "url": str(sess.page.url or sess.current_url),
                "viewport": dict(sess.viewport),
                "console_error_count": c_err_cnt,
                "page_error_count": p_err_cnt,
                "error_count": c_err_cnt + p_err_cnt,
                "recent_errors": recent,
                **self._blocked_payload(sess),
            }

    async def close_session(self, session_id: str) -> dict[str, Any]:
        """关闭指定会话的无头浏览器上下文与页面。"""
        async with self._manager_lock:
            sess = self._sessions.pop(session_id, None)
        if sess is not None:
            try:
                await sess.context.close()
            except Exception:
                pass
            return {"ok": True, "closed": True}
        return {"ok": True, "closed": False}

    async def shutdown_all(self) -> None:
        """关闭所有会话并退出后台 Playwright 浏览器进程。"""
        async with self._manager_lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for sess in sessions:
            try:
                await sess.context.close()
            except Exception:
                pass
        await self._close_browser_process()


_BROWSER_MANAGER: BrowserSessionManager | None = None


def get_browser_manager() -> BrowserSessionManager:
    """获取进程级共享无头浏览器管理器单例。"""
    global _BROWSER_MANAGER
    if _BROWSER_MANAGER is None:
        _BROWSER_MANAGER = BrowserSessionManager()
    return _BROWSER_MANAGER


async def reset_browser_manager() -> None:
    """关闭并重置全局浏览器管理器（供测试清理或应用退出调用）。"""
    global _BROWSER_MANAGER
    if _BROWSER_MANAGER is not None:
        await _BROWSER_MANAGER.shutdown_all()
        _BROWSER_MANAGER = None
