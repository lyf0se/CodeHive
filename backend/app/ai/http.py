"""进程级共享的出站 HTTP 客户端（审计后 CR-08）。

LLM 网关与 embedder 每次调用都新建 AsyncClient，等于每次请求都
重新 TCP+TLS 握手；多轮工具调用下延迟叠加。这里收敛为一个模块级单例，
连接数有上限，main.py 的 lifespan 关闭时释放。
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
from collections.abc import AsyncIterator, Mapping
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

_client: httpx.AsyncClient | None = None
_lock = asyncio.Lock()

_DEFAULT_TIMEOUT = 120.0
DEFAULT_MAX_RETRY_DELAY_S = 60.0

# 匹配 URL userinfo 段（scheme:// 与 @ 之间的账密）；用户名允许为空
# （如 ``http://:pass@host``），统一替换为 ``***@`` 保留主机可读性。
# 仅在同 authority 字符集内贪婪匹配至最后一个 ``@``，防止密码含未编码 ``@``
# （如 ``user:p@ss@host``）时部分外泄，且不跨 ``/ ? # " ' < >`` 误吞后续内容。
URL_USERINFO_RE = re.compile(r"(?<=://)[^/\s?#\"'<>]+@")
_URL_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:token|access_token|refresh_token|id_token|code|api_key|apikey|key|secret|password)=)[^&\s#\"'<>]+"
)
_VALID_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})

# Anthropic 1h 缓存断点对应的官方 beta 标记；第三方兼容代理可能因未知 beta 报错，
# 只允许在官方端点且请求确实下发 ttl="1h" 时合并。
ANTHROPIC_EXTENDED_CACHE_TTL_BETA = "extended-cache-ttl-2025-04-11"


def redact_url_credentials(value: Any) -> str:
    """脱敏文本中的 URL 账密与查询参数密钥（代理密码、?key= 等不得进入日志或错误消息）。

    security.redact_secrets 与 stream 的错误文案共用本函数，确保三方口径一致。
    """
    masked = URL_USERINFO_RE.sub("***@", str(value))
    return _URL_QUERY_SECRET_RE.sub(r"\1[REDACTED]", masked)


def is_official_anthropic_endpoint(base_url: Any) -> bool:
    """是否为 Anthropic 官方 API 端点（1h 缓存与对应 beta 仅官方支持）。"""
    parsed = urlsplit(str(base_url or "").strip())
    return (
        parsed.scheme.lower() == "https"
        and (parsed.hostname or "").lower() == "api.anthropic.com"
        and parsed.port in (None, 443)
    )


def resolve_anthropic_cache_ttl(
    *,
    retention: str | None,
    base_url: Any,
    prompt_cache_ttl_long_s: int | None,
) -> str | None:
    """统一 1h 缓存开关：长保留档 + 官方端点 + 模型声明 1h TTL 同时成立才启用。

    第三方兼容代理即使配置 ``long`` 也不得收到 ``ttl="1h"``，否则会因未知
    beta/字段直接报 400；预热调度同样以本函数结果判定是否按 1h 排程。
    """
    if str(retention or "short").strip().lower() != "long":
        return None
    if not is_official_anthropic_endpoint(base_url):
        return None
    try:
        long_ttl = int(prompt_cache_ttl_long_s or 0)
    except (TypeError, ValueError):
        return None
    return "1h" if long_ttl > 0 else None


def payload_uses_cache_ttl(payload: Any, ttl: str = "1h") -> bool:
    """递归检查请求载荷是否真的下发了指定 TTL 的缓存断点。

    没有实际断点时（例如 use_cache=False 或所有消息都没有 cache_breakpoint）
    不应追加 1h beta 头，避免向未使用该特性的请求发送无意义的 beta 标记。
    """
    if isinstance(payload, dict):
        control = payload.get("cache_control")
        if isinstance(control, dict) and control.get("ttl") == ttl:
            return True
        return any(payload_uses_cache_ttl(value, ttl) for value in payload.values())
    if isinstance(payload, (list, tuple)):
        return any(payload_uses_cache_ttl(value, ttl) for value in payload)
    return False


def append_anthropic_beta(headers: dict[str, str], beta: str) -> dict[str, str]:
    """追加 Anthropic beta 标记，逗号合并并保留用户已配置的其他 beta。"""
    existing_key = next((key for key in headers if key.lower() == "anthropic-beta"), None)
    existing = str(headers.get(existing_key, "")) if existing_key else ""
    values = [item.strip() for item in existing.split(",") if item.strip()]
    if beta not in values:
        values.append(beta)
    merged = {key: value for key, value in headers.items() if key.lower() != "anthropic-beta"}
    merged["anthropic-beta"] = ",".join(values)
    return merged


def apply_auth_headers(
    headers: dict[str, str], auth_headers: dict[str, str] | None
) -> dict[str, str]:
    """统一鉴权头合并语义（三种协议与两种请求构建器共用）。

    - ``None``：凭证提供器未表态，保留调用方已有请求头；
    - ``{}``：显式无鉴权（如 ``NoAuthProvider``），清除冲突的
      ``authorization`` / ``x-api-key`` 头，避免残留旧凭证或空鉴权头；
    - 非空字典：先清除冲突头，再按大小写不敏感语义合并真实凭证。
    """
    if auth_headers is None:
        return dict(headers)
    stripped = {
        key: value
        for key, value in headers.items()
        if key.lower() not in {"authorization", "x-api-key", "x-goog-api-key", "api-key"}
    }
    return merge_headers(stripped, auth_headers)


def _validated_proxy_url(raw: Any) -> str | None:
    """校验显式代理 URL；非法值返回 ``None`` 并记录脱敏告警，而不是让启动崩溃。"""
    value = str(raw or "").strip()
    if not value:
        return None
    try:
        parsed = httpx.URL(value)
    except (httpx.InvalidURL, ValueError, TypeError):
        logger.warning("忽略非法代理 URL：%s", redact_url_credentials(value))
        return None
    if parsed.scheme.lower() not in _VALID_PROXY_SCHEMES or not parsed.host:
        logger.warning("忽略非法代理 URL：%s", redact_url_credentials(value))
        return None
    return value


def _client_timeout() -> float:
    """共享客户端的单次操作超时（可由 ``LLM_HTTP_TIMEOUT_S`` 配置）。"""
    try:
        configured = float(getattr(settings, "llm_http_timeout_s", _DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        configured = _DEFAULT_TIMEOUT
    return max(0.01, configured if configured > 0 else _DEFAULT_TIMEOUT)


def _new_http_client() -> httpx.AsyncClient:
    """构造共享客户端：显式代理优先生效，trust_env 控制是否沿用环境变量代理。

    非法代理 URL 或代理依赖缺失时回退为直连，避免一个配置笔误让整个进程
    在首次出站请求时崩溃；回退日志中的 URL 账密已脱敏。
    """
    proxy = _validated_proxy_url(getattr(settings, "llm_proxy_url", ""))
    trust_env = bool(getattr(settings, "llm_trust_env_proxy", True))
    try:
        return httpx.AsyncClient(
            timeout=_client_timeout(),
            proxy=proxy,
            trust_env=trust_env,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
    except (httpx.InvalidURL, ImportError, TypeError, ValueError) as exc:
        logger.warning(
            "创建带代理的 HTTP 客户端失败，已回退直连：%s",
            redact_url_credentials(exc),
        )
        # 回退直连时必须忽略环境变量代理：构造失败往往正是非法 env 代理导致，
        # 若继续 trust_env=True，下一次出站请求仍会因同一代理配置报 500。
        return httpx.AsyncClient(
            timeout=_client_timeout(),
            trust_env=False,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )


def get_http_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = _new_http_client()
    elif not isinstance(_client, httpx.AsyncClient):
        # 测试注入的假客户端：按原样返回（由测试负责替换/还原）。
        return _client
    elif _client.is_closed:
        _client = _new_http_client()
    return _client


async def close_http_client() -> None:
    global _client
    async with _lock:
        if _client is not None and not _client.is_closed:
            await _client.aclose()
        _client = None


def merge_headers(*mappings: Mapping[str, str] | None) -> dict[str, str]:
    """按参数顺序合并请求头，后者覆盖前者（键名大小写不敏感）。

    HTTP 头名大小写不敏感，直接 ``dict.update`` 会留下
    ``Authorization`` / ``authorization`` 两份互相冲突的头；这里统一按小写
    去重，保留最后一次出现的键名与值。
    """
    merged: dict[str, str] = {}
    index: dict[str, str] = {}
    for mapping in mappings:
        if not mapping:
            continue
        for key, value in mapping.items():
            if not isinstance(key, str) or not isinstance(value, str):
                continue
            lowered = key.lower()
            previous = index.get(lowered)
            if previous is not None:
                merged.pop(previous, None)
            index[lowered] = key
            merged[key] = value
    return merged


def resolve_custom_headers(config: Any) -> dict[str, str]:
    """合并全局与 provider/profile 级用户自定义请求头（后两者优先级更高）。

    provider 级配置以 profile id 或 provider id 为键；同一键两个都配置时
    profile 级更具体，先合并 provider，再用 profile 覆盖。除 env 解析路径
    外，直接构造的 ``AIConfig`` 也必须逐项走同一套请求头合规校验，避免
    注入非法头名/换行值或被 httpx 管理的逐跳头。
    """
    from app.ai.runtime import normalize_custom_headers

    merged: dict[str, str] = normalize_custom_headers(
        getattr(config, "llm_custom_headers", None) or {}
    )
    scoped = getattr(config, "llm_provider_headers", None)
    if isinstance(scoped, Mapping):
        for key in (
            str(getattr(config, "llm_provider", "") or ""),
            str(getattr(config, "llm_profile_id", "") or ""),
        ):
            headers = scoped.get(key) if key else None
            if isinstance(headers, Mapping):
                merged = merge_headers(merged, normalize_custom_headers(dict(headers)))
    return merged


async def iter_sse_lines(
    response: Any,
    *,
    idle_timeout_s: float = 0.0,
) -> AsyncIterator[str]:
    """逐行读取 SSE 响应，并在两次数据之间施加空闲超时。

    上游只发心跳但长期不产出有效数据时，httpx 的读超时不会触发；这里用
    逐行等待的超时看门狗把“流空闲”归类为可重试的 ``httpx.ReadTimeout``。
    """
    timeout = max(0.0, float(idle_timeout_s or 0.0))
    line_iter = response.aiter_lines()
    try:
        while True:
            try:
                if timeout > 0:
                    line = await asyncio.wait_for(line_iter.__anext__(), timeout=timeout)
                else:
                    line = await line_iter.__anext__()
            except StopAsyncIteration:
                return
            except TimeoutError as exc:
                # 超时统一交由 finally 关闭行迭代器，及时释放底层连接/缓冲。
                raise httpx.ReadTimeout(
                    f"LLM stream idle for more than {timeout:g}s without data"
                ) from exc
            yield line
    finally:
        # 无论正常结束、空闲超时、解析异常还是调用方取消，都必须关闭行迭代器，
        # 避免底层连接与解析状态悬挂；关闭失败不能掩盖原始异常。
        aclose = getattr(line_iter, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception:  # noqa: BLE001 - 清理失败不覆盖原始错误
                pass


def sanitize_lone_surrogates(text: str) -> str:
    """清理孤立 UTF-16 代理对（lone surrogate），输出可编码为 UTF-8 的文本。

    JSON 序列化允许孤立代理对，但上游按 UTF-8 解码时会直接 400。这里把
    未配对的代理项替换为 U+FFFD，并把合法的代理对合并为对应 Unicode 码点。
    """
    if not text:
        return text
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        pass
    else:
        return text
    out: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        code = ord(char)
        if 0xD800 <= code <= 0xDBFF:
            following = ord(text[index + 1]) if index + 1 < length else -1
            if 0xDC00 <= following <= 0xDFFF:
                out.append(chr(0x10000 + ((code - 0xD800) << 10) + (following - 0xDC00)))
                index += 2
                continue
            out.append("�")
            index += 1
            continue
        if 0xDC00 <= code <= 0xDFFF:
            out.append("�")
            index += 1
            continue
        out.append(char)
        index += 1
    return "".join(out)


def ascii_safe_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """把请求头压成 httpx 可编码的 ASCII。

    httpx 用 ASCII 编码请求头键与值：孤立代理对经 ``sanitize_outbound_text``
    替换成 U+FFFD 后仍非 ASCII，同样会触发 ``UnicodeEncodeError``。这里做最终
    兜底，把不可编码字符统一替换为 ``?``，保证请求不会在传输层直接崩溃。
    """
    return {
        str(key).encode("ascii", "replace").decode("ascii"): (
            str(value).encode("ascii", "replace").decode("ascii")
        )
        for key, value in headers.items()
    }


def sanitize_outbound_text(value: Any) -> Any:
    """递归清洗出站载荷中的字符串（dict 键与值、list/tuple 元素）。"""
    if isinstance(value, str):
        return sanitize_lone_surrogates(value)
    if isinstance(value, dict):
        return {
            sanitize_lone_surrogates(key) if isinstance(key, str) else key: sanitize_outbound_text(
                item
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [sanitize_outbound_text(item) for item in value]
    if isinstance(value, tuple):
        return tuple(sanitize_outbound_text(item) for item in value)
    return value


def parse_retry_after_s(
    response: httpx.Response,
    cap: float = DEFAULT_MAX_RETRY_DELAY_S,
) -> float:
    """解析上游重试提示为秒数，优先 ``Retry-After-Ms``。

    支持秒数、HTTP-date 与毫秒头；非法或缺失返回 0，超过 ``cap``（默认 60s）
    时钳制到上限。用于会话级自动重试的可中断退避。
    """
    raw_ms = (
        response.headers.get("Retry-After-Ms")
        or response.headers.get("Retry-After_ms")
        or response.headers.get("X-Retry-After-Ms")
        or ""
    )
    if raw_ms:
        try:
            return max(0.0, min(float(raw_ms) / 1000.0, cap))
        except (TypeError, ValueError):
            pass
    raw = response.headers.get("Retry-After", "")
    if not raw:
        return 0.0
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        try:
            when = parsedate_to_datetime(raw)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            seconds = (when - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return 0.0
    return max(0.0, min(seconds, cap))


def parse_retry_after(response: httpx.Response, cap: float = 5.0) -> float:
    """兼容旧调用：429/Retry-After 秒数（默认 5s 上限）。"""
    return parse_retry_after_s(response, cap=cap)


def retry_delay_seconds(
    attempt: int,
    retry_after_s: float = 0.0,
    *,
    cap_s: float = DEFAULT_MAX_RETRY_DELAY_S,
) -> float:
    """计算第 ``attempt`` 次自动重试的退避秒数。

    上游给出 Retry-After 时按其提示（受 60s 上限约束）；否则使用指数退避
    ``0.5 * 2^(attempt-1)``（单次最多 8s）并额外减去至多 25% 的抖动，避免
    大批请求同时苏醒。``attempt`` 从 1 开始。
    """
    cap = max(0.0, float(cap_s))
    if retry_after_s > 0:
        return min(float(retry_after_s), cap)
    base = min(0.5 * (2 ** max(0, int(attempt) - 1)), 8.0)
    jittered = base * (1.0 - random.random() * 0.25)
    return max(0.0, min(jittered, cap))
