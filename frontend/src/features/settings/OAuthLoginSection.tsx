import { useEffect, useMemo, useRef, useState } from "react";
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
import { useI18n } from "@/i18n";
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
}

const OAUTH_STATUS_QUERY_KEY = ["oauth-status"];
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
 * OAuth 登录区：展示供应商、Device Code 轮询与 PKCE 授权码两种流程，
 * 并显示后端持久化令牌的掩码状态。仅在 LLM 鉴权方式为 oauth 时挂载。
 */
export function OAuthLoginSection({ preferredProvider }: { preferredProvider?: string }) {
  const { t } = useI18n();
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
  /** 到期展示的轻量时间基准，随状态轮询同步推进。 */
  const [statusNow, setStatusNow] = useState(() => Date.now());

  // 组件挂载标记与当前 Device 会话码：异步轮询回调统一以此为守卫，
  // 避免卸载、取消或切换供应商后的迟到响应写回状态。
  const mountedRef = useRef(true);
  const activeDeviceRef = useRef<string | null>(null);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const clearDevice = () => {
    activeDeviceRef.current = null;
    setDevice(null);
  };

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
    mutationFn: (providerId: string) => api.oauthDeviceStart({ provider: providerId }),
    onSuccess: (start, providerId) => {
      if (!mountedRef.current) return;
      activeDeviceRef.current = start.device_code;
      setPkce(null);
      setAuthCode("");
      setDevice({
        providerId,
        start,
        phase: "awaiting",
        interval: normalizeInterval(start.interval),
        deadline: Date.now() + normalizeInterval(start.expires_in, 900) * 1000,
      });
    },
  });

  const startPkce = useMutation({
    mutationFn: (providerId: string) => api.oauthPkceStart({ provider: providerId }),
    onSuccess: (start, providerId) => {
      if (!mountedRef.current) return;
      clearDevice();
      setAuthCode("");
      setPkce({ providerId, start, authorized: false });
      // noopener 下部分浏览器会返回 null，因此不以返回值判断弹窗是否成功；
      // 授权页未能自动打开时，用户仍可通过面板内的链接手动进入。
      window.open(start.authorize_url, "_blank", "noopener,noreferrer");
    },
  });

  const exchangePkce = useMutation({
    mutationFn: () => {
      if (!pkce) throw new Error("no active PKCE session");
      return api.oauthPkceExchange({
        provider: pkce.providerId,
        code: authCode.trim(),
        code_verifier: pkce.start.code_verifier,
        redirect_uri: pkce.start.redirect_uri,
        state: pkce.start.state,
      });
    },
    onSuccess: () => {
      if (!mountedRef.current) return;
      setPkce((prev) => (prev ? { ...prev, authorized: true } : prev));
      void queryClient.invalidateQueries({ queryKey: OAUTH_STATUS_QUERY_KEY });
      toast.success(t("ai.oauthAuthorized"));
    },
  });

  // Device Code 轮询：每次状态变化后按当前间隔调度下一次请求；
  // 所有异步回调先经过 isCurrent 守卫（未卸载 + 会话码未变化），
  // 取消/切换/卸载后迟到的响应不会写回状态。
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
          void queryClient.invalidateQueries({ queryKey: OAUTH_STATUS_QUERY_KEY });
          toast.success(t("ai.oauthAuthorized"));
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
  }, [device, queryClient, t]);

  const selected = providers.find((item) => item.id === selectedId) ?? null;

  const resetFlows = () => {
    clearDevice();
    setPkce(null);
    setAuthCode("");
    startDevice.reset();
    startPkce.reset();
    exchangePkce.reset();
  };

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

  const renderDevicePanel = (provider: OAuthProviderView) => {
    if (!device || device.providerId !== provider.id) {
      return (
        <div className="space-y-2">
          <Button
            data-testid="oauth-device-start-btn"
            size="sm"
            variant="primary"
            loading={startDevice.isPending}
            onClick={() => startDevice.mutate(provider.id)}
          >
            <Smartphone className="h-3.5 w-3.5" />
            {startDevice.isPending ? t("ai.oauthDeviceStarting") : t("ai.oauthDeviceStart")}
          </Button>
          {startDevice.error ? (
            <p data-testid="oauth-device-start-error" className="text-[11.5px] text-rose">
              {t("ai.oauthDeviceStartFailed")} · {errorText(startDevice.error)}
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

    return (
      <div data-testid="oauth-device-panel" className="space-y-2.5">
        <div className="rounded-xl border border-line bg-ink-900/55 p-3">
          <div className="mono-label text-[10px]">{t("ai.oauthDeviceCodeLabel")}</div>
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
              className="inline-flex cursor-pointer items-center gap-1 rounded-md border border-line bg-white/[0.04] px-2 py-1 text-[11px] text-slate-300 transition hover:border-accent/40 hover:text-accent"
            >
              <Copy className="h-3 w-3" />
              {t("common.copy")}
            </button>
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <span className="max-w-full truncate font-mono text-[10.5px] text-slate-400">
              {device.start.verification_uri}
            </span>
            <button
              type="button"
              data-testid="oauth-copy-uri-btn"
              onClick={() => void copyToClipboard(device.start.verification_uri)}
              className="inline-flex cursor-pointer items-center gap-1 rounded-md border border-line bg-white/[0.04] px-2 py-0.5 text-[10.5px] text-slate-300 transition hover:border-accent/40 hover:text-accent"
            >
              <Copy className="h-2.5 w-2.5" />
              {t("common.copy")}
            </button>
            <a
              data-testid="oauth-open-link"
              href={device.start.verification_uri_complete || device.start.verification_uri}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 text-[11.5px] font-medium text-accent transition hover:text-accent-soft"
            >
              {t("ai.oauthVerificationLink")}
              <ExternalLink className="h-3 w-3" />
            </a>
            <span className="text-[10.5px] text-slate-500">
              {t("ai.oauthDeviceExpiresIn", {
                minutes: Math.max(1, Math.round(normalizeInterval(device.start.expires_in, 900) / 60)),
              })}
            </span>
          </div>
        </div>

        {active ? (
          <div className="flex items-center gap-2 text-[12px] text-slate-400">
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
            className="inline-flex items-center gap-1.5 text-[12px] font-medium text-mint"
          >
            <Check className="h-3.5 w-3.5" />
            {t("ai.oauthAuthorized")}
          </p>
        ) : null}
        {device.phase === "expired" ? (
          <p data-testid="oauth-device-expired" className="text-[11.5px] text-rose">
            {t("ai.oauthDeviceExpired")}
            {device.detail ? ` · ${device.detail}` : ""}
          </p>
        ) : null}
        {device.phase === "denied" ? (
          <p data-testid="oauth-device-denied" className="text-[11.5px] text-rose">
            {t("ai.oauthDeviceDenied")}
            {device.detail ? ` · ${device.detail}` : ""}
          </p>
        ) : null}
        {device.phase === "timeout" ? (
          <p data-testid="oauth-device-timeout" className="text-[11.5px] text-amber">
            {t("ai.oauthDeviceTimeout")}
          </p>
        ) : null}
        {device.phase === "error" ? (
          <p data-testid="oauth-device-poll-error" className="text-[11.5px] text-rose">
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
              onClick={() => clearDevice()}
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
                startDevice.reset();
                startDevice.mutate(provider.id);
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
              onClick={() => clearDevice()}
            >
              {t("common.close")}
            </Button>
          ) : null}
        </div>
        {startDevice.error ? (
          <p data-testid="oauth-device-start-error" className="text-[11.5px] text-rose">
            {t("ai.oauthDeviceStartFailed")} · {errorText(startDevice.error)}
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
            onClick={() => startPkce.mutate(provider.id)}
          >
            <ShieldCheck className="h-3.5 w-3.5" />
            {startPkce.isPending ? t("ai.oauthPkceStarting") : t("ai.oauthPkceStart")}
          </Button>
          {startPkce.error ? (
            <p data-testid="oauth-pkce-start-error" className="text-[11.5px] text-rose">
              {t("ai.oauthPkceStartFailed")} · {errorText(startPkce.error)}
            </p>
          ) : null}
        </div>
      );
    }

    return (
      <div data-testid="oauth-pkce-panel" className="space-y-2.5">
        <p className="text-[11.5px] leading-relaxed text-slate-500">{t("ai.oauthPkceHint")}</p>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <a
            data-testid="oauth-pkce-authorize-link"
            href={pkce.start.authorize_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 text-[11.5px] font-medium text-accent transition hover:text-accent-soft"
          >
            {t("ai.oauthPkceOpenAuthorize")}
            <ExternalLink className="h-3 w-3" />
          </a>
          <span className="text-[10.5px] text-slate-500">
            {t("ai.oauthPkceExpiresIn", {
              minutes: Math.max(1, Math.round(normalizeInterval(pkce.start.expires_in, 600) / 60)),
            })}
          </span>
        </div>

        {pkce.authorized ? (
          <div className="flex flex-wrap items-center gap-2">
            <p
              data-testid="oauth-pkce-authorized"
              className="inline-flex items-center gap-1.5 text-[12px] font-medium text-mint"
            >
              <Check className="h-3.5 w-3.5" />
              {t("ai.oauthAuthorized")}
            </p>
            <Button
              data-testid="oauth-pkce-close-btn"
              size="sm"
              variant="ghost"
              onClick={() => {
                setPkce(null);
                setAuthCode("");
              }}
            >
              {t("common.close")}
            </Button>
          </div>
        ) : (
          <>
            <div>
              <Label>{t("ai.oauthPkceCodeLabel")}</Label>
              <Input
                data-testid="oauth-pkce-code-input"
                aria-label={t("ai.oauthPkceCodeLabel")}
                value={authCode}
                onChange={(event) => setAuthCode(event.target.value)}
                placeholder={t("ai.oauthPkceCodePlaceholder")}
                className="font-mono text-[13px]"
                autoComplete="off"
                spellCheck={false}
              />
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                data-testid="oauth-pkce-exchange-btn"
                size="sm"
                variant="primary"
                disabled={!authCode.trim()}
                loading={exchangePkce.isPending}
                onClick={() => exchangePkce.mutate()}
              >
                <Check className="h-3.5 w-3.5" />
                {exchangePkce.isPending ? t("ai.oauthPkceExchanging") : t("ai.oauthPkceExchange")}
              </Button>
              <Button
                data-testid="oauth-pkce-cancel-btn"
                size="sm"
                variant="secondary"
                onClick={() => {
                  setPkce(null);
                  setAuthCode("");
                  exchangePkce.reset();
                }}
              >
                {t("ai.oauthCancel")}
              </Button>
            </div>
            {exchangePkce.error ? (
              <p data-testid="oauth-pkce-exchange-error" className="text-[11.5px] text-rose">
                {t("ai.oauthPkceExchangeFailed")} · {errorText(exchangePkce.error)}
              </p>
            ) : null}
          </>
        )}
      </div>
    );
  };

  return (
    <section
      data-testid="oauth-login-section"
      className="space-y-3 rounded-xl border border-accent/20 bg-accent/[0.035] p-3.5"
    >
      <div className="flex items-start gap-2">
        <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-lg border border-accent/25 bg-accent/12 text-accent">
          <ShieldCheck className="h-3.5 w-3.5" />
        </span>
        <div className="min-w-0">
          <div className="text-[13px] font-semibold text-slate-100">
            {t("ai.oauthLoginTitle")}
          </div>
          <p className="mt-0.5 text-[11.5px] leading-relaxed text-slate-500">
            {t("ai.oauthLoginHint")}
          </p>
        </div>
      </div>

      {/* 当前连接状态：只展示 token_hint，不展示明文令牌 */}
      <div
        data-testid="oauth-status"
        className="rounded-xl border border-line bg-ink-950/45 px-3 py-2.5"
      >
        <div className="mb-1.5 flex items-center justify-between gap-2">
          <span className="mono-label text-[10px]">{t("ai.oauthStatusTitle")}</span>
          <button
            type="button"
            data-testid="oauth-status-refresh-btn"
            onClick={() => void statusQuery.refetch()}
            title={t("common.refresh")}
            aria-label={t("common.refresh")}
            className="cursor-pointer rounded p-0.5 text-slate-500 transition hover:text-accent"
          >
            <RefreshCw className={cn("h-3 w-3", statusQuery.isFetching && "animate-spin")} />
          </button>
        </div>
        {statusQuery.isLoading ? (
          <span className="text-[11.5px] text-slate-500">{t("ai.oauthStatusLoading")}</span>
        ) : statusQuery.isError ? (
          <span className="text-[11.5px] text-rose">
            {t("ai.oauthStatusFailed")} · {errorText(statusQuery.error)}
          </span>
        ) : status ? (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[11.5px] text-slate-400">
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
        <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-rose">
          <span>
            {t("ai.oauthProvidersFailed")} · {errorText(providersQuery.error)}
          </span>
          <Button size="sm" variant="secondary" onClick={() => void providersQuery.refetch()}>
            {t("common.retry")}
          </Button>
        </div>
      ) : providers.length === 0 ? (
        <p className="text-[11.5px] text-slate-500">{t("ai.oauthNoProviders")}</p>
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
                  "flex cursor-pointer flex-col items-start gap-1 rounded-xl border px-3 py-2 text-left transition",
                  active
                    ? "border-accent/55 bg-accent/12 text-slate-100"
                    : "border-line bg-ink-900/45 text-slate-300 hover:border-line-strong hover:bg-white/[0.04]",
                  !provider.configured &&
                    "cursor-not-allowed opacity-45 hover:border-line hover:bg-ink-900/45",
                )}
              >
                <span className="flex w-full items-center justify-between gap-1.5">
                  <span className="truncate text-[12.5px] font-semibold">{provider.label}</span>
                  {provider.configured ? (
                    active ? (
                      <Check className="h-3.5 w-3.5 shrink-0 text-accent" />
                    ) : null
                  ) : (
                    <span className="shrink-0 rounded border border-amber/30 bg-amber/10 px-1 py-0.5 text-[9.5px] text-amber">
                      {t("common.notConfigured")}
                    </span>
                  )}
                </span>
                <span className="font-mono text-[10px] text-slate-500">
                  {provider.flow === "device_code"
                    ? t("ai.oauthFlowDevice")
                    : t("ai.oauthFlowPkce")}
                </span>
                {!provider.configured ? (
                  <span className="text-[10px] text-amber">
                    {t("ai.oauthProviderUnconfigured")}
                  </span>
                ) : null}
              </button>
            );
          })}
        </div>
      )}

      {selected ? (
        <div className="space-y-3 rounded-xl border border-line bg-ink-950/45 p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-[12.5px] font-medium text-slate-200">{selected.label}</span>
            <span className="rounded border border-line bg-white/[0.04] px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
              {selected.flow === "device_code" ? t("ai.oauthFlowDevice") : t("ai.oauthFlowPkce")}
            </span>
          </div>
          {selected.scopes.length > 0 ? (
            <p className="font-mono text-[10.5px] text-slate-500">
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
