import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  Copy,
  ExternalLink,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Smartphone,
  X,
} from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { Input, Label } from "@/components/ui/Field";
import { useI18n, type Locale } from "@/i18n";
import { api } from "@/lib/api";
import type {
  OAuthDeviceStart,
  OAuthPkceStart,
  OAuthProviderView,
} from "@/lib/api";
import { cn, formatDateTime } from "@/lib/utils";

/** Device Code 会话阶段：中间态继续轮询，终态停止。 */
type DevicePhase =
  | "awaiting"
  | "polling"
  | "slow_down"
  | "authorized"
  | "expired"
  | "denied"
  | "timeout"
  | "error";

interface DeviceSession {
  providerId: string;
  start: OAuthDeviceStart;
  phase: DevicePhase;
  /** 当前轮询间隔（秒）。 */
  interval: number;
  /** 本地超时时间（毫秒时间戳）。 */
  deadline: number;
  detail?: string;
}

interface PkceSession {
  providerId: string;
  start: OAuthPkceStart;
  authorized: boolean;
  /** 兑换失败后后端已一次性消费 state，会话不可复用，必须重新发起。 */
  invalidated: boolean;
}

/** Device Code 发起/轮询与 PKCE 发起/兑换的统一请求变量：携带会话纪元用于竞态守卫。 */
interface SessionMutationVars {
  providerId: string;
  /** 发起请求时捕获的会话纪元；切供应商/重置后旧回调据此丢弃。 */
  epoch: number;
}

interface ExchangeMutationVars extends SessionMutationVars {
  code: string;
  codeVerifier: string;
  redirectUri: string;
  state: string;
}

const OAUTH_STATUS_QUERY_KEY = ["oauth-status"];
/** 登录成功后需要一并失效的相关查询：供应商注册表、健康状态与 AI 配置。 */
const AUTH_RELATED_QUERY_KEYS = [["ai-registry"], ["health"], ["ai-config"]];
/** 令牌状态轻量轮询间隔：保持到期时间与自动刷新能力的最新展示。 */
const STATUS_REFRESH_MS = 30_000;

/** 轮询间隔兜底：后端未给出合法值时使用 5 秒。 */
function normalizeInterval(value: number | null | undefined, fallback = 5): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

/** 将秒级时间戳格式化为本地可读时间。 */
function formatExpiry(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "";
  return formatDateTime(new Date(seconds * 1000).toISOString());
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error ?? "");
}

/**
 * 外部链接白名单：仅允许 http/https。
 * 远端返回的授权地址在用于 window.open / <a href> 前必须经过此校验，
 * 非法协议（javascript:、data: 等）或无法解析时返回 null。
 */
function safeExternalUrl(value: string | null | undefined): string | null {
  const raw = (value ?? "").trim();
  if (!raw) return null;
  try {
    const parsed = new URL(raw);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? raw : null;
  } catch {
    return null;
  }
}

/** PKCE 授权码输入在本地解析失败的原因。 */
type PkceCodeErrorReason = "invalidUrl" | "missingCode" | "stateMismatch";

/**
 * 本地解析错误文案。
 * 本次收口仅允许改动本组件文件，无法在 i18n 资源中新增键，
 * 因此按当前语言在这里给出可读提示，避免直接把解析异常抛给用户。
 */
const PKCE_CODE_ERROR_TEXT: Record<Locale, Record<PkceCodeErrorReason, string>> = {
  zh: {
    invalidUrl: "回调地址无法解析，请粘贴完整的回调页地址或直接粘贴授权码",
    missingCode: "回调地址中缺少 code 参数，请确认复制的是完整的回调页地址",
    stateMismatch: "回调地址中的 state 与当前登录会话不匹配，请重新发起登录",
  },
  en: {
    invalidUrl:
      "The callback URL could not be parsed. Paste the full callback page URL or the authorization code directly.",
    missingCode:
      "The callback URL does not contain a code parameter. Make sure you copied the complete callback page URL.",
    stateMismatch:
      "The state in the callback URL does not match this sign-in session. Start a new sign-in.",
  },
};

/** 判断输入是否形如带 scheme 的绝对 URL。 */
function looksLikeAbsoluteUrl(value: string): boolean {
  return /^[a-z][a-z0-9+.-]*:\/\//i.test(value);
}

/**
 * 解析 PKCE 授权码输入：
 * - 纯授权码原样返回；
 * - 完整回调 URL（http/https）提取 `code`，若 URL 携带 `state`
 *   则与本次登录会话的 state 校验，避免把其他会话的回调误交上来。
 */
function parsePkceCodeInput(
  raw: string,
  expectedState: string,
): { ok: true; code: string } | { ok: false; reason: PkceCodeErrorReason } {
  const value = raw.trim();
  if (!value) return { ok: false, reason: "missingCode" };
  if (!looksLikeAbsoluteUrl(value)) return { ok: true, code: value };

  let parsed: URL;
  try {
    parsed = new URL(value);
  } catch {
    return { ok: false, reason: "invalidUrl" };
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return { ok: false, reason: "invalidUrl" };
  }
  const code = (parsed.searchParams.get("code") ?? "").trim();
  if (!code) return { ok: false, reason: "missingCode" };
  const state = parsed.searchParams.get("state");
  if (state !== null && expectedState && state !== expectedState) {
    return { ok: false, reason: "stateMismatch" };
  }
  return { ok: true, code };
}

/**
 * OAuth 登录区：展示供应商、Device Code 轮询与 PKCE 授权码两种流程，
 * 并显示后端持久化令牌的掩码状态。仅在 LLM 鉴权方式为 oauth 时挂载。
 */
export function OAuthLoginSection({ preferredProvider }: { preferredProvider?: string }) {
  const { t, locale } = useI18n();
  const queryClient = useQueryClient();

  const providersQuery = useQuery({
    queryKey: ["oauth-providers"],
    queryFn: api.oauthProviders,
    retry: false,
    staleTime: 60_000,
  });
  const statusQuery = useQuery({
    queryKey: OAUTH_STATUS_QUERY_KEY,
    queryFn: api.oauthStatus,
    retry: false,
  });
  const refetchStatus = statusQuery.refetch;

  const providers = useMemo(() => providersQuery.data ?? [], [providersQuery.data]);
  const [selectedId, setSelectedId] = useState("");
  const [device, setDevice] = useState<DeviceSession | null>(null);
  const [pkce, setPkce] = useState<PkceSession | null>(null);
  const [authCode, setAuthCode] = useState("");
  /** 授权码输入的本地解析错误（不消费 state，可修正后重试）。 */
  const [codeError, setCodeError] = useState<PkceCodeErrorReason | null>(null);
  // 发起失败的本地快照：只在错误所属纪元仍是当前纪元时写入，
  // 避免 react-query 为旧请求保留的错误状态覆盖新流程。
  const [deviceStartError, setDeviceStartError] = useState<string | null>(null);
  const [pkceStartError, setPkceStartError] = useState<string | null>(null);
  /** 到期展示的轻量时间基准，随状态轮询同步推进。 */
  const [statusNow, setStatusNow] = useState(() => Date.now());

  // 组件挂载标记与当前 Device 会话码：异步轮询回调统一以此为守卫，
  // 避免卸载、取消或切换供应商后的迟到响应写回状态。
  const mountedRef = useRef(true);
  const activeDeviceRef = useRef<string | null>(null);
  // 会话纪元：切换供应商、响应外部 preferredProvider 或重置流程时递增；
  // mutation 发起时捕获纪元，回调发现纪元已变即丢弃，避免旧供应商的结果污染新会话。
  const epochRef = useRef(0);
  // 当前选中供应商与最新翻译函数的镜像，供异步回调在不重启轮询的前提下读取。
  const selectedIdRef = useRef(selectedId);
  const tRef = useRef(t);
  // PKCE 会话镜像：兑换前校验传入的 state 仍属于当前有效会话。
  const pkceRef = useRef<PkceSession | null>(pkce);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    selectedIdRef.current = selectedId;
  }, [selectedId]);

  useEffect(() => {
    tRef.current = t;
  }, [t]);

  useEffect(() => {
    pkceRef.current = pkce;
  }, [pkce]);

  const clearDevice = useCallback(() => {
    activeDeviceRef.current = null;
    setDevice(null);
  }, []);

  /** 登录成功后的统一失效：令牌状态、供应商注册表、健康检查与 AI 配置。 */
  const invalidateAuthQueries = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: OAUTH_STATUS_QUERY_KEY });
    for (const key of AUTH_RELATED_QUERY_KEYS) {
      void queryClient.invalidateQueries({ queryKey: key });
    }
  }, [queryClient]);

  // 轻量刷新令牌状态：每 30 秒重取一次状态并推进到期基准，
  // 使“已过期”标记与自动刷新能力保持最新。
  useEffect(() => {
    const timer = window.setInterval(() => {
      setStatusNow(Date.now());
      void refetchStatus();
    }, STATUS_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [refetchStatus]);

  // 默认选中当前套餐供应商（若支持 OAuth），否则选第一个已配置供应商。
  useEffect(() => {
    if (selectedId || providers.length === 0) return;
    const preferred =
      providers.find((item) => item.id === preferredProvider && item.configured) ??
      providers.find((item) => item.configured);
    if (preferred) setSelectedId(preferred.id);
  }, [providers, preferredProvider, selectedId]);

  const startDevice = useMutation({
    mutationFn: ({ providerId }: SessionMutationVars) =>
      api.oauthDeviceStart({ provider: providerId }),
    onMutate: () => {
      setDeviceStartError(null);
    },
    onSuccess: (start, { providerId, epoch }) => {
      if (!mountedRef.current || epoch !== epochRef.current) return;
      if (providerId !== selectedIdRef.current) return;
      activeDeviceRef.current = start.device_code;
      setPkce(null);
      setAuthCode("");
      setCodeError(null);
      setDevice({
        providerId,
        start,
        phase: "awaiting",
        interval: normalizeInterval(start.interval),
        deadline: Date.now() + normalizeInterval(start.expires_in, 900) * 1000,
      });
    },
    onError: (error, { providerId, epoch }) => {
      // 过期请求的迟到错误不得写状态或提示。
      if (!mountedRef.current || epoch !== epochRef.current) return;
      if (providerId !== selectedIdRef.current) return;
      setDeviceStartError(errorText(error));
    },
  });

  const startPkce = useMutation({
    mutationFn: ({ providerId }: SessionMutationVars) =>
      api.oauthPkceStart({ provider: providerId }),
    onMutate: () => {
      setPkceStartError(null);
    },
    onSuccess: (start, { providerId, epoch }) => {
      if (!mountedRef.current || epoch !== epochRef.current) return;
      if (providerId !== selectedIdRef.current) return;
      clearDevice();
      setAuthCode("");
      setCodeError(null);
      setPkce({ providerId, start, authorized: false, invalidated: false });
      // noopener 下部分浏览器会返回 null，因此不以返回值判断弹窗是否成功；
      // 授权页未能自动打开时，用户仍可通过面板内的链接手动进入。
      // 链接必须是 http/https，非法地址不打开、由面板展示错误。
      const authorizeUrl = safeExternalUrl(start.authorize_url);
      if (authorizeUrl) {
        window.open(authorizeUrl, "_blank", "noopener,noreferrer");
      }
    },
    onError: (error, { providerId, epoch }) => {
      if (!mountedRef.current || epoch !== epochRef.current) return;
      if (providerId !== selectedIdRef.current) return;
      setPkceStartError(errorText(error));
    },
  });

  const exchangePkce = useMutation({
    mutationFn: (vars: ExchangeMutationVars) => {
      const current = pkceRef.current;
      // 防御：无会话或 state 已随失败被消费时禁止提交旧 state。
      if (!current || current.invalidated || current.start.state !== vars.state) {
        throw new Error(tRef.current("ai.oauthPkceNoSession"));
      }
      return api.oauthPkceExchange({
        provider: vars.providerId,
        code: vars.code,
        code_verifier: vars.codeVerifier,
        redirect_uri: vars.redirectUri,
        state: vars.state,
      });
    },
    onSuccess: (_result, { providerId, epoch }) => {
      if (!mountedRef.current || epoch !== epochRef.current) return;
      if (providerId !== selectedIdRef.current) return;
      setPkce((prev) =>
        prev && prev.providerId === providerId ? { ...prev, authorized: true } : prev,
      );
      invalidateAuthQueries();
      toast.success(tRef.current("ai.oauthAuthorized"));
    },
    onError: (_error, { providerId, epoch }) => {
      if (!mountedRef.current || epoch !== epochRef.current) return;
      if (providerId !== selectedIdRef.current) return;
      // 后端在兑换前已消费 state，失败后同一 state 不可重放：标记会话失效。
      setPkce((prev) =>
        prev && prev.providerId === providerId ? { ...prev, invalidated: true } : prev,
      );
    },
  });

  const resetStartDevice = startDevice.reset;
  const resetStartPkce = startPkce.reset;
  const resetExchangePkce = exchangePkce.reset;

  const resetFlows = useCallback(() => {
    epochRef.current += 1;
    activeDeviceRef.current = null;
    setDevice(null);
    setPkce(null);
    setAuthCode("");
    setCodeError(null);
    setDeviceStartError(null);
    setPkceStartError(null);
    resetStartDevice();
    resetStartPkce();
    resetExchangePkce();
  }, [resetStartDevice, resetStartPkce, resetExchangePkce]);

  /** 清空 PKCE 会话与授权码输入；取消、关闭与重试共用。 */
  const clearPkce = useCallback(() => {
    setPkce(null);
    setAuthCode("");
    setCodeError(null);
    setPkceStartError(null);
    resetExchangePkce();
  }, [resetExchangePkce]);

  /** 取消/关闭 Device 流程：递增纪元，使在途发起请求与迟到错误全部失效。 */
  const cancelDevice = useCallback(() => {
    epochRef.current += 1;
    activeDeviceRef.current = null;
    setDevice(null);
    setDeviceStartError(null);
    resetStartDevice();
  }, [resetStartDevice]);

  /** 取消/关闭 PKCE 流程：递增纪元，迟到的兑换回调不得写回新会话。 */
  const cancelPkce = useCallback(() => {
    epochRef.current += 1;
    clearPkce();
    resetStartPkce();
  }, [clearPkce, resetStartPkce]);

  // 响应外部 preferredProvider 变化：指向已配置且不同于当前选中的供应商时切换并重置流程。
  // 初始挂载由上方默认选中逻辑处理，这里只处理挂载后的外部变更。
  const prevPreferredRef = useRef(preferredProvider);
  useEffect(() => {
    if (preferredProvider === prevPreferredRef.current) return;
    prevPreferredRef.current = preferredProvider;
    if (!preferredProvider || providers.length === 0) return;
    const next = providers.find((item) => item.id === preferredProvider && item.configured);
    if (!next || next.id === selectedId) return;
    resetFlows();
    setSelectedId(next.id);
  }, [preferredProvider, providers, selectedId, resetFlows]);

  // Device Code 轮询：每次状态变化后按当前间隔调度下一次请求；
  // 所有异步回调先经过 isCurrent 守卫（未卸载 + 会话码未变化），
  // 取消/切换/卸载后迟到的响应不会写回状态。
  // 注意：翻译函数通过 tRef 读取，避免语言切换重置轮询倒计时。
  useEffect(() => {
    if (!device) return;
    if (device.phase !== "awaiting" && device.phase !== "polling" && device.phase !== "slow_down") {
      return;
    }

    let disposed = false;
    const sessionCode = device.start.device_code;
    const isCurrent = () =>
      !disposed && mountedRef.current && activeDeviceRef.current === sessionCode;

    if (Date.now() >= device.deadline) {
      if (isCurrent()) {
        setDevice((prev) => (prev ? { ...prev, phase: "timeout" } : prev));
      }
      return;
    }

    const timer = window.setTimeout(async () => {
      if (!isCurrent()) return;
      if (Date.now() >= device.deadline) {
        setDevice((prev) => (prev ? { ...prev, phase: "timeout" } : prev));
        return;
      }
      try {
        const result = await api.oauthDevicePoll({
          provider: device.providerId,
          device_code: sessionCode,
        });
        if (!isCurrent()) return;
        if (result.status === "authorized") {
          setDevice((prev) =>
            prev ? { ...prev, phase: "authorized", detail: result.detail } : prev,
          );
          invalidateAuthQueries();
          toast.success(tRef.current("ai.oauthAuthorized"));
          return;
        }
        if (result.status === "expired") {
          setDevice((prev) =>
            prev ? { ...prev, phase: "expired", detail: result.detail } : prev,
          );
          return;
        }
        if (result.status === "denied") {
          setDevice((prev) => (prev ? { ...prev, phase: "denied", detail: result.detail } : prev));
          return;
        }
        if (result.status === "slow_down") {
          setDevice((prev) =>
            prev
              ? {
                  ...prev,
                  phase: "slow_down",
                  interval: Math.max(prev.interval + 5, normalizeInterval(result.interval, 0)),
                  detail: result.detail,
                }
              : prev,
          );
          return;
        }
        // pending：保持原间隔继续轮询。
        setDevice((prev) => (prev ? { ...prev, phase: "polling", detail: result.detail } : prev));
      } catch (error) {
        if (!isCurrent()) return;
        setDevice((prev) =>
          prev ? { ...prev, phase: "error", detail: errorText(error) } : prev,
        );
      }
    }, Math.max(1, device.interval) * 1000);

    return () => {
      disposed = true;
      window.clearTimeout(timer);
    };
  }, [device, queryClient, invalidateAuthQueries]);

  const selected = providers.find((item) => item.id === selectedId) ?? null;

  const selectProvider = (provider: OAuthProviderView) => {
    if (provider.id === selectedId) return;
    resetFlows();
    setSelectedId(provider.id);
  };

  const copyToClipboard = async (value: string) => {
    if (!navigator.clipboard?.writeText) {
      toast.error(t("ai.oauthCopyFailed"));
      return;
    }
    try {
      await navigator.clipboard.writeText(value);
      toast.success(t("common.copied"));
    } catch {
      toast.error(t("ai.oauthCopyFailed"));
    }
  };

  const status = statusQuery.data;
  // 以本地轻量时间基准判断到期，定时器每 30 秒推进一次。
  const statusExpired =
    status?.expires_at !== null &&
    status?.expires_at !== undefined &&
    status.expires_at * 1000 <= statusNow;

  const statusProviderLabel =
    providers.find((item) => item.id === status?.provider)?.label || status?.provider || "";

  // mutation 的 error 状态本身不受纪元守卫控制，发起失败统一写入经纪元过滤的本地状态，
  // 避免取消/关闭/重试后旧请求的迟到失败覆盖新流程。
  /** 提交授权码：先本地解析完整回调 URL，再以当前会话 state 兑换令牌。 */
  const submitPkceCode = () => {
    if (!pkce || exchangePkce.isPending) return;
    const parsed = parsePkceCodeInput(authCode, pkce.start.state);
    if (!parsed.ok) {
      setCodeError(parsed.reason);
      return;
    }
    setCodeError(null);
    exchangePkce.mutate({
      providerId: pkce.providerId,
      epoch: epochRef.current,
      code: parsed.code,
      codeVerifier: pkce.start.code_verifier,
      redirectUri: pkce.start.redirect_uri,
      state: pkce.start.state,
    });
  };

  const renderDevicePanel = (provider: OAuthProviderView) => {
    if (!device || device.providerId !== provider.id) {
      return (
        <div className="space-y-2">
          <Button
            data-testid="oauth-device-start-btn"
            size="sm"
            variant="primary"
            loading={startDevice.isPending}
            onClick={() =>
              startDevice.mutate({ providerId: provider.id, epoch: epochRef.current })
            }
          >
            <Smartphone className="h-3.5 w-3.5" />
            {startDevice.isPending ? t("ai.oauthDeviceStarting") : t("ai.oauthDeviceStart")}
          </Button>
          {deviceStartError ? (
            <p data-testid="oauth-device-start-error" className="text-meta text-rose">
              {t("ai.oauthDeviceStartFailed")} · {deviceStartError}
            </p>
          ) : null}
        </div>
      );
    }

    const active =
      device.phase === "awaiting" ||
      device.phase === "polling" ||
      device.phase === "slow_down";
    const retryable =
      device.phase === "expired" ||
      device.phase === "denied" ||
      device.phase === "timeout" ||
      device.phase === "error";
    // 远端返回的验证地址必须先通过 http/https 白名单；非法时不渲染链接。
    // complete 地址非法时回退到基础验证地址，两者都非法才展示错误。
    const verificationUrl =
      safeExternalUrl(device.start.verification_uri_complete) ??
      safeExternalUrl(device.start.verification_uri);

    return (
      <div data-testid="oauth-device-panel" className="space-y-2.5">
        <div className="rounded-lg border border-line bg-[var(--surface-hover)] p-3">
          <div className="mono-label text-micro">{t("ai.oauthDeviceCodeLabel")}</div>
          <div className="mt-1 flex flex-wrap items-center gap-2">
            <span
              data-testid="oauth-user-code"
              className="font-mono text-lg font-semibold tracking-[0.2em] text-accent-soft"
            >
              {device.start.user_code}
            </span>
            <button
              type="button"
              data-testid="oauth-copy-code-btn"
              onClick={() => void copyToClipboard(device.start.user_code)}
              className="inline-flex cursor-pointer items-center gap-1 rounded-md border border-line bg-[var(--surface-hover)] px-2 py-1 text-micro text-slate-300 transition-colors hover:border-accent/40 hover:text-accent"
            >
              <Copy className="h-3 w-3" />
              {t("common.copy")}
            </button>
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <span className="max-w-full truncate font-mono text-micro text-slate-400">
              {device.start.verification_uri}
            </span>
            <button
              type="button"
              data-testid="oauth-copy-uri-btn"
              onClick={() => void copyToClipboard(device.start.verification_uri)}
              className="inline-flex cursor-pointer items-center gap-1 rounded-md border border-line bg-[var(--surface-hover)] px-2 py-0.5 text-micro text-slate-300 transition-colors hover:border-accent/40 hover:text-accent"
            >
              <Copy className="h-2.5 w-2.5" />
              {t("common.copy")}
            </button>
            {verificationUrl ? (
              <a
                data-testid="oauth-open-link"
                href={verificationUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-meta font-medium text-accent transition-colors hover:text-accent-soft"
              >
                {t("ai.oauthVerificationLink")}
                <ExternalLink className="h-3 w-3" />
              </a>
            ) : (
              <span data-testid="oauth-device-invalid-link" className="text-meta text-rose">
                {t("ai.oauthInvalidLink")}
              </span>
            )}
            <span className="text-micro text-slate-500">
              {t("ai.oauthDeviceExpiresIn", {
                minutes: Math.max(1, Math.round(normalizeInterval(device.start.expires_in, 900) / 60)),
              })}
            </span>
          </div>
        </div>

        {active ? (
          <div className="flex items-center gap-2 text-meta text-slate-400">
            <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-accent" />
            <span>
              {device.phase === "slow_down"
                ? t("ai.oauthDeviceSlowDown")
                : t("ai.oauthDeviceWaiting")}
            </span>
          </div>
        ) : null}

        {device.phase === "authorized" ? (
          <p
            data-testid="oauth-device-authorized"
            className="inline-flex items-center gap-1.5 text-meta font-medium text-mint"
          >
            <Check className="h-3.5 w-3.5" />
            {t("ai.oauthAuthorized")}
          </p>
        ) : null}
        {device.phase === "expired" ? (
          <p data-testid="oauth-device-expired" className="text-meta text-rose">
            {t("ai.oauthDeviceExpired")}
            {device.detail ? ` · ${device.detail}` : ""}
          </p>
        ) : null}
        {device.phase === "denied" ? (
          <p data-testid="oauth-device-denied" className="text-meta text-rose">
            {t("ai.oauthDeviceDenied")}
            {device.detail ? ` · ${device.detail}` : ""}
          </p>
        ) : null}
        {device.phase === "timeout" ? (
          <p data-testid="oauth-device-timeout" className="text-meta text-amber">
            {t("ai.oauthDeviceTimeout")}
          </p>
        ) : null}
        {device.phase === "error" ? (
          <p data-testid="oauth-device-poll-error" className="text-meta text-rose">
            {t("ai.oauthPollFailed")}
            {device.detail ? ` · ${device.detail}` : ""}
          </p>
        ) : null}

        <div className="flex flex-wrap items-center gap-2">
          {active ? (
            <Button
              data-testid="oauth-device-cancel-btn"
              size="sm"
              variant="secondary"
              onClick={() => cancelDevice()}
            >
              <X className="h-3.5 w-3.5" />
              {t("ai.oauthCancel")}
            </Button>
          ) : null}
          {retryable ? (
            <Button
              data-testid="oauth-device-retry-btn"
              size="sm"
              variant="secondary"
              loading={startDevice.isPending}
              onClick={() => {
                // 重试视为全新会话：先递增纪元并清空旧流程，再以新纪元发起，
                // 旧请求的迟到响应与错误一律被守卫丢弃。
                cancelDevice();
                startDevice.mutate({ providerId: provider.id, epoch: epochRef.current });
              }}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              {t("ai.oauthRetry")}
            </Button>
          ) : null}
          {!active && device.phase !== "authorized" ? (
            <Button
              data-testid="oauth-device-close-btn"
              size="sm"
              variant="ghost"
              onClick={() => cancelDevice()}
            >
              {t("common.close")}
            </Button>
          ) : null}
        </div>
        {deviceStartError ? (
          <p data-testid="oauth-device-start-error" className="text-meta text-rose">
            {t("ai.oauthDeviceStartFailed")} · {deviceStartError}
          </p>
        ) : null}
      </div>
    );
  };

  const renderPkcePanel = (provider: OAuthProviderView) => {
    if (!pkce || pkce.providerId !== provider.id) {
      return (
        <div className="space-y-2">
          <Button
            data-testid="oauth-pkce-start-btn"
            size="sm"
            variant="primary"
            loading={startPkce.isPending}
            onClick={() =>
              startPkce.mutate({ providerId: provider.id, epoch: epochRef.current })
            }
          >
            <ShieldCheck className="h-3.5 w-3.5" />
            {startPkce.isPending ? t("ai.oauthPkceStarting") : t("ai.oauthPkceStart")}
          </Button>
          {pkceStartError ? (
            <p data-testid="oauth-pkce-start-error" className="text-meta text-rose">
              {t("ai.oauthPkceStartFailed")} · {pkceStartError}
            </p>
          ) : null}
        </div>
      );
    }

    // 授权地址同样只允许 http/https；非法时不渲染链接，展示错误。
    const authorizeUrl = safeExternalUrl(pkce.start.authorize_url);

    return (
      <div data-testid="oauth-pkce-panel" className="space-y-2.5">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          {authorizeUrl ? (
            <a
              data-testid="oauth-pkce-authorize-link"
              href={authorizeUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 text-meta font-medium text-accent transition-colors hover:text-accent-soft"
            >
              {t("ai.oauthPkceOpenAuthorize")}
              <ExternalLink className="h-3 w-3" />
            </a>
          ) : (
            <span data-testid="oauth-pkce-invalid-link" className="text-meta text-rose">
              {t("ai.oauthInvalidLink")}
            </span>
          )}
          <span className="text-micro text-slate-500">
            {t("ai.oauthPkceExpiresIn", {
              minutes: Math.max(1, Math.round(normalizeInterval(pkce.start.expires_in, 600) / 60)),
            })}
          </span>
        </div>
        {/* 提示中的“上方链接”指向正上方的授权链接，故链接先于提示渲染。 */}
        <p className="text-meta leading-relaxed text-slate-500">{t("ai.oauthPkceHint")}</p>

        {pkce.authorized ? (
          <div className="flex flex-wrap items-center gap-2">
            <p
              data-testid="oauth-pkce-authorized"
              className="inline-flex items-center gap-1.5 text-meta font-medium text-mint"
            >
              <Check className="h-3.5 w-3.5" />
              {t("ai.oauthAuthorized")}
            </p>
            <Button
              data-testid="oauth-pkce-close-btn"
              size="sm"
              variant="ghost"
              onClick={() => cancelPkce()}
            >
              {t("common.close")}
            </Button>
          </div>
        ) : pkce.invalidated ? (
          <div className="space-y-2">
            <p data-testid="oauth-pkce-invalidated" className="text-meta text-rose">
              {t("ai.oauthPkceExchangeFailed")}
              {exchangePkce.error ? ` · ${errorText(exchangePkce.error)}` : ""}
            </p>
            <p className="text-meta leading-relaxed text-slate-500">
              {t("ai.oauthPkceStateConsumed")}
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                data-testid="oauth-pkce-retry-btn"
                size="sm"
                variant="primary"
                loading={startPkce.isPending}
                onClick={() => {
                  // 旧 state 已被消费：清空会话并递增纪元后再重新发起，
                  // 旧兑换请求的迟到回调不会污染新会话。
                  clearPkce();
                  epochRef.current += 1;
                  startPkce.mutate({ providerId: provider.id, epoch: epochRef.current });
                }}
              >
                <RefreshCw className="h-3.5 w-3.5" />
                {t("ai.oauthRetry")}
              </Button>
              <Button
                data-testid="oauth-pkce-close-btn"
                size="sm"
                variant="ghost"
                onClick={() => cancelPkce()}
              >
                {t("common.close")}
              </Button>
            </div>
          </div>
        ) : (
          <>
            <div>
              <Label>{t("ai.oauthPkceCodeLabel")}</Label>
              <Input
                data-testid="oauth-pkce-code-input"
                aria-label={t("ai.oauthPkceCodeLabel")}
                value={authCode}
                onChange={(event) => {
                  setAuthCode(event.target.value);
                  if (codeError) setCodeError(null);
                }}
                placeholder={t("ai.oauthPkceCodePlaceholder")}
                className="font-mono text-ui"
                autoComplete="off"
                spellCheck={false}
              />
              {codeError ? (
                <p
                  data-testid="oauth-pkce-code-error"
                  role="alert"
                  className="mt-1 text-meta text-rose"
                >
                  {PKCE_CODE_ERROR_TEXT[locale][codeError]}
                </p>
              ) : null}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                data-testid="oauth-pkce-exchange-btn"
                size="sm"
                variant="primary"
                disabled={!authCode.trim()}
                loading={exchangePkce.isPending}
                onClick={submitPkceCode}
              >
                <Check className="h-3.5 w-3.5" />
                {exchangePkce.isPending ? t("ai.oauthPkceExchanging") : t("ai.oauthPkceExchange")}
              </Button>
              <Button
                data-testid="oauth-pkce-cancel-btn"
                size="sm"
                variant="secondary"
                onClick={() => cancelPkce()}
              >
                {t("ai.oauthCancel")}
              </Button>
            </div>
          </>
        )}
      </div>
    );
  };

  return (
    <section
      data-testid="oauth-login-section"
      className="space-y-3 rounded-lg border border-accent/20 bg-accent/[0.035] p-3.5"
    >
      <div className="flex items-start gap-2">
        <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-lg border border-accent/25 bg-accent/12 text-accent">
          <ShieldCheck className="h-3.5 w-3.5" />
        </span>
        <div className="min-w-0">
          <div className="text-ui font-semibold text-slate-100">
            {t("ai.oauthLoginTitle")}
          </div>
          <p className="mt-0.5 text-meta leading-relaxed text-slate-500">
            {t("ai.oauthLoginHint")}
          </p>
        </div>
      </div>

      {/* 当前连接状态：只展示 token_hint，不展示明文令牌 */}
      <div
        data-testid="oauth-status"
        className="rounded-lg border border-line bg-[var(--surface-sunken)] px-3 py-2.5"
      >
        <div className="mb-1.5 flex items-center justify-between gap-2">
          <span className="mono-label text-micro">{t("ai.oauthStatusTitle")}</span>
          <button
            type="button"
            data-testid="oauth-status-refresh-btn"
            onClick={() => void statusQuery.refetch()}
            title={t("common.refresh")}
            aria-label={t("common.refresh")}
            className="cursor-pointer rounded p-0.5 text-slate-500 transition-colors hover:text-accent"
          >
            <RefreshCw className={cn("h-3 w-3", statusQuery.isFetching && "animate-spin")} />
          </button>
        </div>
        {statusQuery.isLoading ? (
          <span className="text-meta text-slate-500">{t("ai.oauthStatusLoading")}</span>
        ) : statusQuery.isError ? (
          <span className="text-meta text-rose">
            {t("ai.oauthStatusFailed")} · {errorText(statusQuery.error)}
          </span>
        ) : status ? (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-meta text-slate-400">
            <span
              data-testid="oauth-status-state"
              className={cn(
                "inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 font-medium",
                status.has_token
                  ? "border-mint/30 bg-mint/10 text-mint"
                  : "border-amber/30 bg-amber/10 text-amber",
              )}
            >
              {status.has_token ? (
                <Check className="h-3 w-3" />
              ) : (
                <X className="h-3 w-3" />
              )}
              {status.has_token ? t("ai.oauthConnected") : t("ai.oauthDisconnected")}
            </span>
            {statusProviderLabel ? (
              <span>
                {t("ai.oauthStatusProvider")}: {statusProviderLabel}
              </span>
            ) : null}
            {status.token_hint ? (
              <span data-testid="oauth-token-hint" className="font-mono text-slate-300">
                {t("ai.oauthTokenHint")}: {status.token_hint}
              </span>
            ) : null}
            {formatExpiry(status.expires_at) ? (
              <span
                data-testid="oauth-expiry"
                className={cn(statusExpired && "text-amber")}
              >
                {t("ai.oauthExpiresAt")}: {formatExpiry(status.expires_at)}
                {statusExpired ? ` · ${t("ai.oauthExpired")}` : ""}
              </span>
            ) : null}
            {status.scope ? (
              <span className="max-w-full truncate font-mono">
                {t("ai.oauthScopeLabel")}: {status.scope}
              </span>
            ) : null}
            <span>
              {t("ai.oauthRefresher")}:{" "}
              {status.refresher_available
                ? t("ai.oauthRefresherAvailable")
                : t("ai.oauthRefresherUnavailable")}
            </span>
          </div>
        ) : null}
      </div>

      {/* 供应商选择：未配置 client_id 的置灰并提示 */}
      {providersQuery.isLoading ? (
        <div className="skeleton h-10 rounded-lg" />
      ) : providersQuery.isError ? (
        <div className="flex flex-wrap items-center gap-2 text-meta text-rose">
          <span>
            {t("ai.oauthProvidersFailed")} · {errorText(providersQuery.error)}
          </span>
          <Button size="sm" variant="secondary" onClick={() => void providersQuery.refetch()}>
            {t("common.retry")}
          </Button>
        </div>
      ) : providers.length === 0 ? (
        <p className="text-meta text-slate-500">{t("ai.oauthNoProviders")}</p>
      ) : (
        <div
          role="group"
          aria-label={t("ai.oauthLoginTitle")}
          className="grid gap-2 sm:grid-cols-2"
        >
          {providers.map((provider) => {
            const active = provider.id === selectedId;
            return (
              <button
                key={provider.id}
                type="button"
                data-testid={`oauth-provider-${provider.id}`}
                aria-pressed={active}
                disabled={!provider.configured}
                title={
                  provider.configured ? provider.label : t("ai.oauthProviderUnconfigured")
                }
                onClick={() => selectProvider(provider)}
                className={cn(
                  "flex cursor-pointer flex-col items-start gap-1 rounded-lg border px-3 py-2 text-left transition-colors",
                  active
                    ? "border-accent/55 bg-accent/12 text-slate-100"
                    : "border-line bg-[var(--surface-sunken)] text-slate-300 hover:border-line-strong hover:bg-[var(--surface-hover)]",
                  !provider.configured &&
                    "cursor-not-allowed opacity-45 hover:border-line hover:bg-[var(--surface-sunken)]",
                )}
              >
                <span className="flex w-full items-center justify-between gap-1.5">
                  <span className="truncate text-ui font-semibold">{provider.label}</span>
                  {provider.configured ? (
                    active ? (
                      <Check className="h-3.5 w-3.5 shrink-0 text-accent" />
                    ) : null
                  ) : (
                    <span className="shrink-0 rounded border border-amber/30 bg-amber/10 px-1 py-0.5 text-micro text-amber">
                      {t("common.notConfigured")}
                    </span>
                  )}
                </span>
                <span className="font-mono text-micro text-slate-500">
                  {provider.flow === "device_code"
                    ? t("ai.oauthFlowDevice")
                    : t("ai.oauthFlowPkce")}
                </span>
                {!provider.configured ? (
                  <span className="text-micro text-amber">
                    {t("ai.oauthProviderUnconfigured")}
                  </span>
                ) : null}
              </button>
            );
          })}
        </div>
      )}

      {selected ? (
        <div className="space-y-3 rounded-lg border border-line bg-[var(--surface-sunken)] p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-ui font-medium text-slate-200">{selected.label}</span>
            <span className="rounded border border-line bg-[var(--surface-hover)] px-1.5 py-0.5 font-mono text-micro text-slate-400">
              {selected.flow === "device_code" ? t("ai.oauthFlowDevice") : t("ai.oauthFlowPkce")}
            </span>
          </div>
          {selected.scopes.length > 0 ? (
            <p className="font-mono text-micro text-slate-500">
              {t("ai.oauthScopes", { scopes: selected.scopes.join(", ") })}
            </p>
          ) : null}
          {selected.flow === "device_code"
            ? renderDevicePanel(selected)
            : renderPkcePanel(selected)}
        </div>
      ) : null}
    </section>
  );
}
