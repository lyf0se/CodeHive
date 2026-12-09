"""外部网页抓取服务（免费直连 + Jina Reader 回退 + 可选自定义 API，带 SSRF 防护与密钥脱敏）。"""

from __future__ import annotations

import ipaddress
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from app.core.security import redact_secrets

_DIRECT_MIN_CONTENT_CHARS = 80
_MAX_REDIRECTS = 5
_DIRECT_USER_AGENT = "Mozilla/5.0 (compatible; CodeHive/1.0; +https://github.com/lyf0se/CodeHive)"
_JINA_READER_PREFIX = "https://r.jina.ai/"
_SKIP_HTML_TAGS = frozenset(
    {"script", "style", "noscript", "svg", "iframe", "template", "nav", "footer"}
)
_BLOCK_HTML_TAGS = frozenset({"p", "div", "section", "article", "blockquote", "tr", "ul", "ol"})
_HEADING_TAGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


def _validate_web_fetch_target_url(raw_url: str) -> tuple[bool, str]:
    """校验待抓取的目标网页 URL，阻断内网、环回及私有地址 SSRF。"""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return False, "url is required"
    if len(cleaned) > 8192:
        return False, "url exceeds maximum length of 8192 characters"
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        return False, "url must be a valid http or https URL with a host"
    if parsed.username or parsed.password:
        return False, "url must not contain embedded username or password"
    host = parsed.hostname.rstrip(".").lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return False, f"url host '{host}' is not allowed (local/private address)"
    try:
        ip = ipaddress.ip_address(host)
        if (
            not ip.is_global
            or ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_reserved
        ):
            return False, f"url target IP '{ip}' is not allowed (non-public address)"
    except ValueError:
        pass
    return True, cleaned


class _HTMLToMarkdownParser(HTMLParser):
    """轻量 HTML 转 Markdown 解析器，过滤脚本与导航等非正文噪音。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._in_pre = False
        self._title_parts: list[str] = []
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in _SKIP_HTML_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if lower == "title":
            self._in_title = True
            return
        if lower in _HEADING_TAGS:
            self._chunks.append(f"\n\n{'#' * _HEADING_TAGS[lower]} ")
        elif lower == "br":
            self._chunks.append("\n")
        elif lower == "li":
            self._chunks.append("\n- ")
        elif lower == "pre":
            self._in_pre = True
            self._chunks.append("\n```\n")
        elif lower == "code" and not self._in_pre:
            self._chunks.append("`")
        elif lower in _BLOCK_HTML_TAGS:
            self._chunks.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _SKIP_HTML_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if lower == "title":
            self._in_title = False
            return
        if self._skip_depth > 0:
            return
        if lower in _HEADING_TAGS or lower in _BLOCK_HTML_TAGS:
            self._chunks.append("\n\n")
        elif lower == "pre":
            self._in_pre = False
            self._chunks.append("\n```\n\n")
        elif lower == "code" and not self._in_pre:
            self._chunks.append("`")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if self._skip_depth > 0 or lower in _SKIP_HTML_TAGS:
            return
        if lower == "br":
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self._title_parts.append(data)
            return
        if self._in_pre:
            self._chunks.append(data)
            return
        collapsed = re.sub(r"[ \t\r\n]+", " ", data)
        if collapsed.strip():
            self._chunks.append(collapsed)
        elif self._chunks and not self._chunks[-1].endswith((" ", "\n")):
            self._chunks.append(" ")

    def result(self) -> tuple[str, str]:
        title = re.sub(r"\s+", " ", "".join(self._title_parts)).strip()
        raw = "".join(self._chunks)
        lines = [line.rstrip() for line in raw.splitlines()]
        cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
        return title, cleaned


def _html_to_markdown(html_text: str) -> tuple[str, str]:
    parser = _HTMLToMarkdownParser()
    parser.feed(html_text)
    parser.close()
    return parser.result()


def _parse_jina_output(raw_text: str) -> tuple[str, str]:
    text = (raw_text or "").strip()
    if not text:
        return "", ""
    title = ""
    title_match = re.search(r"^Title:\s*(.+)$", text, flags=re.MULTILINE)
    if title_match:
        title = title_match.group(1).strip()
    marker = "Markdown Content:"
    if marker in text:
        body = text.split(marker, 1)[1].strip()
    else:
        body = text
    return title, body


def _extract_http_error(resp: httpx.Response) -> str:
    err_detail = ""
    try:
        err_json = resp.json()
        if isinstance(err_json, dict):
            err_obj = err_json.get("error")
            if isinstance(err_obj, dict) and err_obj.get("message"):
                err_detail = str(err_obj["message"])
            elif err_json.get("message"):
                err_detail = str(err_json["message"])
    except Exception:
        err_detail = ""
    if not err_detail:
        err_detail = (resp.text or "").strip()[:240] or f"HTTP {resp.status_code}"
    return err_detail


async def _fetch_via_custom_api(
    endpoint: str,
    api_key: str,
    clean_url: str,
    *,
    timeout_s: float,
) -> tuple[bool, str, str, int | None, str]:
    """调用用户显式配置的外部抓取 API（例如 DeepSeek Fetch API）。"""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            resp = await client.post(endpoint, headers=headers, json={"url": clean_url})
    except httpx.TimeoutException:
        return False, "", "", None, f"web_fetch timed out after {timeout_s}s"
    except httpx.HTTPError as exc:
        return False, "", "", None, f"web_fetch network error: {exc}"

    if resp.status_code != 200:
        err_detail = _extract_http_error(resp)
        return (
            False,
            "",
            "",
            resp.status_code,
            f"web_fetch failed (HTTP {resp.status_code}): {err_detail}",
        )

    try:
        payload = resp.json()
    except ValueError as exc:
        return False, "", "", None, f"web_fetch returned invalid JSON: {exc}"

    if not isinstance(payload, dict):
        return False, "", "", None, "web_fetch response must be a JSON object"

    return True, str(payload.get("title") or "").strip(), str(payload.get("content") or ""), 200, ""


async def _fetch_direct(
    clean_url: str, *, timeout_s: float
) -> tuple[bool, str, str, int | None, str]:
    """内置免费直连抓取：逐跳校验重定向 SSRF 并将 HTML 转为 Markdown/纯文本。"""
    headers = {
        "User-Agent": _DIRECT_USER_AGENT,
        "Accept": "text/markdown, text/html, text/plain;q=0.9",
    }
    current_url = clean_url
    try:
        async with httpx.AsyncClient(timeout=timeout_s, follow_redirects=False) as client:
            resp: httpx.Response | None = None
            for _ in range(_MAX_REDIRECTS + 1):
                resp = await client.get(current_url, headers=headers)
                if 300 <= resp.status_code < 400:
                    location = resp.headers.get("location") or ""
                    if not location:
                        return False, "", "", resp.status_code, "redirect without Location header"
                    next_url = urljoin(current_url, location)
                    ok_next, reason_or_url = _validate_web_fetch_target_url(next_url)
                    if not ok_next:
                        return False, "", "", None, f"blocked redirect target: {reason_or_url}"
                    current_url = reason_or_url
                    continue
                break
            else:
                return False, "", "", None, f"too many redirects (>{_MAX_REDIRECTS})"
    except httpx.TimeoutException:
        return False, "", "", None, f"direct fetch timed out after {timeout_s}s"
    except httpx.HTTPError as exc:
        return False, "", "", None, f"direct fetch network error: {exc}"

    if resp is None or resp.status_code != 200:
        code = resp.status_code if resp is not None else None
        return False, "", "", code, f"direct fetch failed (HTTP {code})"

    content_type = (resp.headers.get("content-type") or "").lower()
    raw_text = resp.text or ""
    if "html" in content_type or "<html" in raw_text[:512].lower():
        title, content = _html_to_markdown(raw_text)
        return True, title, content, 200, ""
    return True, "", raw_text.strip(), 200, ""


async def _fetch_via_jina(clean_url: str, *, timeout_s: float) -> tuple[bool, str, str, str]:
    """通过免费的 Jina Reader（免 API Key）提取 Markdown 正文作为 SPA/反爬回退。"""
    reader_url = f"{_JINA_READER_PREFIX}{clean_url}"
    headers = {
        "User-Agent": _DIRECT_USER_AGENT,
        "Accept": "text/plain, text/markdown;q=0.9",
        "X-Return-Format": "markdown",
    }
    try:
        async with httpx.AsyncClient(timeout=timeout_s, follow_redirects=True) as client:
            resp = await client.get(reader_url, headers=headers)
    except httpx.TimeoutException:
        return False, "", "", f"jina reader timed out after {timeout_s}s"
    except httpx.HTTPError as exc:
        return False, "", "", f"jina reader network error: {exc}"

    if resp.status_code != 200:
        return False, "", "", f"jina reader failed (HTTP {resp.status_code})"

    title, content = _parse_jina_output(resp.text or "")
    if not content:
        return False, "", "", "jina reader returned empty content"
    return True, title, content, ""


def _build_success_payload(
    *,
    clean_url: str,
    raw_title: str,
    raw_content: str,
    safe_max_chars: int,
    source: str,
) -> dict[str, Any]:
    title = redact_secrets(raw_title.strip())
    content_clean = redact_secrets(raw_content)
    total_chars = len(content_clean)
    truncated = total_chars > safe_max_chars
    return {
        "ok": True,
        "source": source,
        "url": clean_url,
        "title": title,
        "content": content_clean[:safe_max_chars],
        "truncated": truncated,
        "total_chars": total_chars,
    }


async def execute_web_fetch(
    url: str,
    *,
    config: Any | None = None,
    max_chars: int = 12000,
    timeout_s: float = 25.0,
) -> dict[str, Any]:
    """抓取网页正文：配了自定义 API 时优先使用并失败降级，否则默认内置免费直连并回退 Jina Reader。"""
    from app.ai.runtime import current as current_ai_config

    ok_url, validated_or_err = _validate_web_fetch_target_url(url)
    if not ok_url:
        return {"ok": False, "url": url, "error": validated_or_err}
    clean_url = validated_or_err

    safe_max_chars = min(max(int(max_chars or 12000), 500), 30000)
    active_cfg = config if config is not None else current_ai_config()
    endpoint = str(getattr(active_cfg, "effective_web_fetch_url", "") or "").strip()
    api_key = str(getattr(active_cfg, "effective_web_fetch_api_key", "") or "").strip()

    errors: list[str] = []
    if api_key and endpoint:
        ok_api, title, content, _code, err = await _fetch_via_custom_api(
            endpoint, api_key, clean_url, timeout_s=timeout_s
        )
        if ok_api:
            return _build_success_payload(
                clean_url=clean_url,
                raw_title=title,
                raw_content=content,
                safe_max_chars=safe_max_chars,
                source="api",
            )
        errors.append(err)

    ok_direct, direct_title, direct_content, _dcode, direct_err = await _fetch_direct(
        clean_url, timeout_s=timeout_s
    )
    if ok_direct and len(direct_content.strip()) >= _DIRECT_MIN_CONTENT_CHARS:
        return _build_success_payload(
            clean_url=clean_url,
            raw_title=direct_title,
            raw_content=direct_content,
            safe_max_chars=safe_max_chars,
            source="direct",
        )
    if not ok_direct and direct_err:
        errors.append(direct_err)
        # 若重定向目标被 SSRF 拦截，不再经由外网 Jina Reader 绕过策略。
        if direct_err.startswith("blocked redirect target:"):
            return {"ok": False, "url": clean_url, "error": direct_err}

    ok_jina, jina_title, jina_content, jina_err = await _fetch_via_jina(
        clean_url, timeout_s=timeout_s
    )
    if ok_jina:
        return _build_success_payload(
            clean_url=clean_url,
            raw_title=jina_title or direct_title,
            raw_content=jina_content,
            safe_max_chars=safe_max_chars,
            source="jina_reader",
        )
    if jina_err:
        errors.append(jina_err)

    if ok_direct and direct_content.strip():
        return _build_success_payload(
            clean_url=clean_url,
            raw_title=direct_title,
            raw_content=direct_content,
            safe_max_chars=safe_max_chars,
            source="direct",
        )

    return {
        "ok": False,
        "url": clean_url,
        "error": "; ".join(errors) or "web_fetch failed",
    }
