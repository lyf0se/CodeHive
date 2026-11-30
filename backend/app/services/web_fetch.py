"""外部网页抓取服务（带 SSRF 防护与密钥脱敏）。"""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlparse

import httpx

from app.core.security import redact_secrets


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


async def execute_web_fetch(
    url: str,
    *,
    config: Any | None = None,
    max_chars: int = 12000,
    timeout_s: float = 25.0,
) -> dict[str, Any]:
    """调用配置的网页抓取接口并返回脱敏后的 Markdown 正文。"""
    from app.ai.runtime import current as current_ai_config

    ok_url, validated_or_err = _validate_web_fetch_target_url(url)
    if not ok_url:
        return {"ok": False, "url": url, "error": validated_or_err}
    clean_url = validated_or_err

    active_cfg = config if config is not None else current_ai_config()
    endpoint = active_cfg.effective_web_fetch_url
    api_key = active_cfg.effective_web_fetch_api_key
    if not api_key:
        return {
            "ok": False,
            "url": clean_url,
            "error": (
                "web_fetch API key is not configured; please configure Web Fetch API Key in "
                "Settings -> Models -> Web Fetch (or set WEB_FETCH_API_KEY / DEEPSEEK_API_KEY)."
            ),
        }

    safe_max_chars = min(max(int(max_chars or 12000), 500), 30000)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            resp = await client.post(endpoint, headers=headers, json={"url": clean_url})
    except httpx.TimeoutException:
        return {
            "ok": False,
            "url": clean_url,
            "error": f"web_fetch timed out after {timeout_s}s",
        }
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "url": clean_url,
            "error": f"web_fetch network error: {exc}",
        }

    if resp.status_code != 200:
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
        return {
            "ok": False,
            "url": clean_url,
            "status_code": resp.status_code,
            "error": f"web_fetch failed (HTTP {resp.status_code}): {err_detail}",
        }

    try:
        payload = resp.json()
    except ValueError as exc:
        return {
            "ok": False,
            "url": clean_url,
            "error": f"web_fetch returned invalid JSON: {exc}",
        }

    if not isinstance(payload, dict):
        return {
            "ok": False,
            "url": clean_url,
            "error": "web_fetch response must be a JSON object",
        }

    title = redact_secrets(str(payload.get("title") or "").strip())
    raw_content = redact_secrets(str(payload.get("content") or ""))
    total_chars = len(raw_content)
    truncated = total_chars > safe_max_chars
    content = raw_content[:safe_max_chars]
    return {
        "ok": True,
        "url": clean_url,
        "title": title,
        "content": content,
        "truncated": truncated,
        "total_chars": total_chars,
    }
