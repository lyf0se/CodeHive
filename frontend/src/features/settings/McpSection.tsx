import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  Check,
  Copy,
  Globe,
  KeyRound,
  Pencil,
  Plug,
  Plus,
  Search,
  ShieldAlert,
  Terminal,
  Trash2,
  Wrench,
  X,
} from "lucide-react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Input, Label } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { MCPServer } from "@/lib/types";
import { cn } from "@/lib/utils";

type TransportMode = "stdio" | "http";

interface EnvEntry {
  id: string;
  key: string;
  value: string;
}

interface McpPreset {
  id: string;
  label: string;
  name: string;
  transport: TransportMode;
  command: string;
  args: string;
  url: string;
  envKeys?: string[];
}

const MCP_PRESETS: McpPreset[] = [
  {
    id: "filesystem",
    label: "Filesystem",
    name: "filesystem",
    transport: "stdio",
    command: "npx",
    args: "-y @modelcontextprotocol/server-filesystem .",
    url: "",
  },
  {
    id: "github",
    label: "GitHub",
    name: "github",
    transport: "stdio",
    command: "npx",
    args: "-y @modelcontextprotocol/server-github",
    url: "",
    envKeys: ["GITHUB_PERSONAL_ACCESS_TOKEN"],
  },
  {
    id: "context7",
    label: "Context7",
    name: "context7",
    transport: "stdio",
    command: "npx",
    args: "-y @upstash/context7-mcp",
    url: "",
  },
  {
    id: "http",
    label: "Streamable HTTP",
    name: "remote-mcp",
    transport: "http",
    command: "",
    args: "",
    url: "https://example.com/mcp",
  },
];

function nextRowId(): string {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function isHttpTransport(server: Pick<MCPServer, "transport" | "command" | "url">): boolean {
  const mode = (server.transport || "").toLowerCase();
  return mode.includes("http") || mode === "sse" || (!server.command && Boolean(server.url));
}

/** 轻量拨动开关，复用工作室统一触感。 */
function ToggleSwitch({
  checked,
  disabled,
  label,
  onToggle,
}: {
  checked: boolean;
  disabled?: boolean;
  label: string;
  onToggle: (next: boolean) => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={(event) => {
        event.stopPropagation();
        onToggle(!checked);
      }}
      className={cn(
        "relative h-5 w-9 shrink-0 cursor-pointer rounded-full border transition-colors disabled:cursor-not-allowed disabled:opacity-50",
        checked ? "border-accent/60 bg-accent/85" : "border-line bg-[var(--surface-active)]",
      )}
    >
      <span
        className={cn(
          "absolute top-[2px] h-3.5 w-3.5 rounded-full bg-white shadow transition-[color,background-color,border-color,transform,opacity]",
          checked ? "left-[17px]" : "left-[2px]",
        )}
      />
    </button>
  );
}

/** MCP 连接器中心：总览画廊、快速模板启动板与传输方式自适应表单。 */
export function McpSection({
  workspaceId,
  servers,
  loading,
}: {
  workspaceId: string;
  servers: MCPServer[];
  loading: boolean;
}) {
  const { t } = useI18n();
  const queryClient = useQueryClient();

  const [view, setView] = useState<"overview" | "editor">("overview");
  const [transportFilter, setTransportFilter] = useState<"all" | TransportMode>("all");
  const [query, setQuery] = useState("");
  const [copiedName, setCopiedName] = useState<string | null>(null);
  const [expandedTools, setExpandedTools] = useState<Record<string, boolean>>({});
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);

  const [editingServer, setEditingServer] = useState<MCPServer | null>(null);
  const [name, setName] = useState("");
  const [transport, setTransport] = useState<TransportMode>("stdio");
  const [command, setCommand] = useState("");
  const [args, setArgs] = useState("");
  const [url, setUrl] = useState("");
  const [envRows, setEnvRows] = useState<EnvEntry[]>([]);
  const [enabled, setEnabled] = useState(true);
  const [requireApproval, setRequireApproval] = useState(true);
  const [overwrite, setOverwrite] = useState(false);

  const resetForm = () => {
    setEditingServer(null);
    setName("");
    setTransport("stdio");
    setCommand("");
    setArgs("");
    setUrl("");
    setEnvRows([]);
    setEnabled(true);
    setRequireApproval(true);
    setOverwrite(false);
  };

  const openCreate = (preset?: McpPreset) => {
    resetForm();
    if (preset) {
      setName(preset.name);
      setTransport(preset.transport);
      setCommand(preset.command);
      setArgs(preset.args);
      setUrl(preset.url);
      if (preset.envKeys?.length) {
        setEnvRows(preset.envKeys.map((k) => ({ id: nextRowId(), key: k, value: "" })));
      }
    }
    setView("editor");
  };

  const openEdit = (server: MCPServer) => {
    setEditingServer(server);
    setName(server.name);
    setTransport(isHttpTransport(server) ? "http" : "stdio");
    setCommand(server.command);
    setArgs(server.args.join(" "));
    setUrl(server.url);
    setEnvRows([]);
    setEnabled(server.enabled);
    setRequireApproval(server.require_approval);
    setOverwrite(false);
    setView("editor");
  };

  const collectEnv = (): Record<string, string> => {
    const record: Record<string, string> = {};
    for (const row of envRows) {
      const k = row.key.trim();
      if (k) record[k] = row.value;
    }
    return record;
  };

  const parsedArgs = args
    .split(/\s+/)
    .map((item) => item.trim())
    .filter(Boolean);

  const create = useMutation({
    mutationFn: () =>
      api.createMcpServer(workspaceId, {
        name: name.trim(),
        command: transport === "stdio" ? command.trim() : "",
        args: transport === "stdio" ? parsedArgs : [],
        url: transport === "http" ? url.trim() : "",
        env: collectEnv(),
        enabled,
        require_approval: requireApproval,
        overwrite,
      }),
    onSuccess: () => {
      toast.success(t("set.mcpCreated"));
      resetForm();
      setView("overview");
      void queryClient.invalidateQueries({ queryKey: ["mcp", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.mcpFailed"), { description: error.message }),
  });

  const update = useMutation({
    mutationFn: () => {
      const envPayload = collectEnv();
      return api.updateMcpServer(workspaceId, editingServer!.name, {
        command: transport === "stdio" ? command.trim() : "",
        args: transport === "stdio" ? parsedArgs : [],
        url: transport === "http" ? url.trim() : "",
        enabled,
        require_approval: requireApproval,
        ...(Object.keys(envPayload).length > 0 ? { env: envPayload } : {}),
      });
    },
    onSuccess: () => {
      toast.success(t("set.mcpUpdated"));
      resetForm();
      setView("overview");
      void queryClient.invalidateQueries({ queryKey: ["mcp", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.mcpFailed"), { description: error.message }),
  });

  const toggleEnabled = useMutation({
    mutationFn: ({ serverName, nextEnabled }: { serverName: string; nextEnabled: boolean }) =>
      api.updateMcpServer(workspaceId, serverName, { enabled: nextEnabled }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["mcp", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.mcpFailed"), { description: error.message }),
  });

  const removeServer = useMutation({
    mutationFn: (serverName: string) => api.deleteMcpServer(workspaceId, serverName),
    onSuccess: () => {
      setDeleteTarget(null);
      void queryClient.invalidateQueries({ queryKey: ["mcp", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("set.mcpFailed"), { description: error.message }),
  });

  const copyEndpoint = async (serverName: string, value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedName(serverName);
      window.setTimeout(() => setCopiedName((prev) => (prev === serverName ? null : prev)), 1500);
    } catch {
      toast.error(t("common.copy"));
    }
  };

  const applyPresetInEditor = (preset: McpPreset) => {
    if (!editingServer) setName(preset.name);
    setTransport(preset.transport);
    setCommand(preset.command);
    setArgs(preset.args);
    setUrl(preset.url);
    setEnvRows(
      preset.envKeys?.length
        ? preset.envKeys.map((k) => ({ id: nextRowId(), key: k, value: "" }))
        : [],
    );
  };

  const enabledCount = servers.filter((s) => s.enabled).length;
  const totalTools = servers.reduce((acc, s) => acc + s.tools.length, 0);
  const q = query.trim().toLowerCase();
  const filteredServers = servers.filter((server) => {
    const mode: TransportMode = isHttpTransport(server) ? "http" : "stdio";
    if (transportFilter !== "all" && mode !== transportFilter) return false;
    if (!q) return true;
    const haystack = [
      server.name,
      server.command,
      server.url,
      ...server.args,
      ...server.tools.map((item) => item.name),
    ]
      .join(" ")
      .toLowerCase();
    return haystack.includes(q);
  });

  const canSubmit =
    Boolean(name.trim()) && (transport === "stdio" ? Boolean(command.trim()) : Boolean(url.trim()));

  const deleteModal = (
    <Modal
      open={Boolean(deleteTarget)}
      onOpenChange={(open) => !open && setDeleteTarget(null)}
      title={t("set.mcpDelete")}
      footer={
        <>
          <Button variant="ghost" onClick={() => setDeleteTarget(null)}>
            {t("common.cancel")}
          </Button>
          <Button
            variant="danger"
            loading={removeServer.isPending}
            onClick={() => deleteTarget && removeServer.mutate(deleteTarget)}
          >
            <Trash2 className="h-3.5 w-3.5" />
            {t("set.mcpDelete")}
          </Button>
        </>
      }
    >
      <p className="font-mono text-ui text-slate-300">{deleteTarget}</p>
    </Modal>
  );

  if (view === "editor") {
    const editing = Boolean(editingServer);
    const livePreview =
      transport === "stdio"
        ? [command.trim(), ...parsedArgs].filter(Boolean).join(" ")
        : url.trim();

    return (
      <div className="space-y-4">
        {/* 编辑顶部栏 */}
        <section className="panel flex flex-wrap items-center gap-2.5 px-4 py-3">
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              resetForm();
              setView("overview");
            }}
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            返回列表
          </Button>
          <span className="hidden h-4 w-px bg-line sm:inline-block" aria-hidden="true" />
          <span className="mono-label">{editing ? t("set.mcpEdit") : t("set.mcpAdd")}</span>
          {editing ? (
            <span className="rounded-md border border-accent/30 bg-accent/10 px-2 py-0.5 font-mono text-micro text-accent-soft">
              {editingServer?.name}
            </span>
          ) : (
            <div className="ml-auto flex flex-wrap items-center gap-1.5">
              {MCP_PRESETS.map((preset) => (
                <button
                  key={preset.id}
                  type="button"
                  onClick={() => applyPresetInEditor(preset)}
                  className="cursor-pointer rounded-md border border-line bg-[var(--surface-sunken)] px-2 py-1 font-mono text-micro text-slate-300 transition-colors hover:border-accent/40 hover:bg-accent/[0.08] hover:text-accent-soft"
                >
                  {preset.label}
                </button>
              ))}
            </div>
          )}
        </section>

        {/* 主表单卡片 */}
        <section className="panel space-y-5 p-5">
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <Label>{t("set.mcpName")}</Label>
              <Input
                value={name}
                onChange={(event) => setName(event.target.value)}
                maxLength={64}
                placeholder="github"
                disabled={editing}
                className="font-mono"
                spellCheck={false}
              />
            </div>

            <div>
              <Label>{t("set.mcpTransport")}</Label>
              <div
                role="group"
                aria-label={t("set.mcpTransport")}
                className="grid grid-cols-2 gap-1 rounded-lg border border-line bg-[var(--surface-sunken)] p-1"
              >
                <button
                  type="button"
                  onClick={() => setTransport("stdio")}
                  className={cn(
                    "flex cursor-pointer items-center justify-center gap-1.5 rounded-lg px-3 py-1.5 font-mono text-meta font-medium transition-colors",
                    transport === "stdio"
                      ? "bg-accent/18 text-accent-soft shadow-xs"
                      : "text-slate-400 hover:text-slate-200",
                  )}
                >
                  <Terminal className="h-3.5 w-3.5" />
                  stdio
                </button>
                <button
                  type="button"
                  onClick={() => setTransport("http")}
                  className={cn(
                    "flex cursor-pointer items-center justify-center gap-1.5 rounded-lg px-3 py-1.5 font-mono text-meta font-medium transition-colors",
                    transport === "http"
                      ? "bg-accent/18 text-accent-soft shadow-xs"
                      : "text-slate-400 hover:text-slate-200",
                  )}
                >
                  <Globe className="h-3.5 w-3.5" />
                  HTTP
                </button>
              </div>
            </div>
          </div>

          {/* 按传输协议自适应输入字段 */}
          <div className="space-y-3 rounded-lg border border-line bg-[var(--surface-sunken)] p-4">
            {transport === "stdio" ? (
              <div className="grid gap-3 sm:grid-cols-[180px_minmax(0,1fr)]">
                <div>
                  <Label>{t("set.mcpCommand")}</Label>
                  <Input
                    value={command}
                    onChange={(event) => setCommand(event.target.value)}
                    placeholder="npx"
                    className="font-mono"
                    spellCheck={false}
                  />
                </div>
                <div>
                  <Label>{t("set.mcpArgs")}</Label>
                  <Input
                    value={args}
                    onChange={(event) => setArgs(event.target.value)}
                    placeholder="-y @scope/server"
                    className="font-mono"
                    spellCheck={false}
                  />
                </div>
              </div>
            ) : (
              <div>
                <Label>{t("set.mcpUrl")}</Label>
                <Input
                  value={url}
                  onChange={(event) => setUrl(event.target.value)}
                  placeholder="https://example.com/mcp"
                  className="font-mono"
                  spellCheck={false}
                />
              </div>
            )}

            {livePreview ? (
              <div className="flex items-center gap-2 rounded-lg border border-line/70 bg-terminal px-3 py-1.5 font-mono text-micro text-slate-300">
                <span className="shrink-0 text-accent">{transport === "stdio" ? "$" : "→"}</span>
                <span className="min-w-0 flex-1 truncate">{livePreview}</span>
              </div>
            ) : null}
          </div>

          {/* 结构化环境变量键值对 */}
          <div className="space-y-2.5 rounded-lg border border-line bg-[var(--surface-sunken)] p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <KeyRound className="h-3.5 w-3.5 text-accent" />
                <span className="text-ui font-medium text-slate-200">
                  {t("set.mcpEnvKeys")}
                </span>
              </div>
              <Button
                size="sm"
                variant="secondary"
                onClick={() =>
                  setEnvRows((prev) => [...prev, { id: nextRowId(), key: "", value: "" }])
                }
              >
                <Plus className="h-3 w-3" />
                添加变量
              </Button>
            </div>

            {editingServer?.env_keys.length ? (
              <div className="flex flex-wrap items-center gap-1.5">
                {editingServer.env_keys.map((keyName) => (
                  <Badge key={keyName}>{keyName}</Badge>
                ))}
                <span className="text-micro text-slate-500">{t("set.mcpEnvKeep")}</span>
              </div>
            ) : null}

            {envRows.length > 0 ? (
              <div className="space-y-2 pt-1">
                {envRows.map((row) => (
                  <div key={row.id} className="flex items-center gap-2">
                    <Input
                      value={row.key}
                      placeholder="KEY"
                      spellCheck={false}
                      className="w-[42%] font-mono text-micro"
                      onChange={(event) => {
                        const nextKey = event.target.value;
                        setEnvRows((prev) =>
                          prev.map((item) =>
                            item.id === row.id ? { ...item, key: nextKey } : item,
                          ),
                        );
                      }}
                    />
                    <Input
                      value={row.value}
                      placeholder="VALUE"
                      spellCheck={false}
                      className="min-w-0 flex-1 font-mono text-micro"
                      onChange={(event) => {
                        const nextVal = event.target.value;
                        setEnvRows((prev) =>
                          prev.map((item) =>
                            item.id === row.id ? { ...item, value: nextVal } : item,
                          ),
                        );
                      }}
                    />
                    <button
                      type="button"
                      onClick={() =>
                        setEnvRows((prev) => prev.filter((item) => item.id !== row.id))
                      }
                      aria-label={t("common.remove")}
                      className="flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-lg border border-line text-slate-400 transition-colors hover:border-rose/40 hover:text-rose"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            ) : null}
          </div>

          {/* 策略开关与底部操作 */}
          <div className="flex flex-wrap items-center gap-4 border-t border-line pt-4">
            <label className="flex cursor-pointer items-center gap-2 text-meta text-slate-300">
              <ToggleSwitch
                checked={enabled}
                label={t("set.mcpEnable")}
                onToggle={setEnabled}
              />
              <span>{t("set.mcpEnable")}</span>
            </label>

            <label className="flex cursor-pointer items-center gap-2 text-meta text-slate-300">
              <ToggleSwitch
                checked={requireApproval}
                label={t("set.mcpRequireApproval")}
                onToggle={setRequireApproval}
              />
              <span>{t("set.mcpRequireApproval")}</span>
            </label>

            {!editing ? (
              <label className="flex cursor-pointer items-center gap-1.5 text-meta text-slate-400">
                <input
                  type="checkbox"
                  checked={overwrite}
                  onChange={(event) => setOverwrite(event.target.checked)}
                  className="h-3.5 w-3.5 accent-[var(--color-accent)]"
                />
                {t("set.skillOverwrite")}
              </label>
            ) : null}

            <div className="ml-auto flex items-center gap-2">
              <Button
                variant="ghost"
                onClick={() => {
                  resetForm();
                  setView("overview");
                }}
              >
                {t("common.cancel")}
              </Button>
              <Button
                variant="primary"
                loading={create.isPending || update.isPending}
                disabled={!canSubmit}
                onClick={() => (editing ? update.mutate() : create.mutate())}
              >
                {editing ? t("set.mcpSave") : t("set.mcpAdd")}
              </Button>
            </div>
          </div>
        </section>

        {deleteModal}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* 顶部控制工具栏 */}
      <section className="panel flex flex-wrap items-center gap-2.5 p-3.5">
        <div className="flex items-center gap-2">
          <Plug className="h-4 w-4 text-accent" />
          <span className="mono-label">{t("set.nav.mcp")}</span>
          <span className="rounded border border-line bg-[var(--surface-sunken)] px-1.5 py-0.5 font-mono text-micro text-slate-400">
            {servers.length}
          </span>
          {servers.length > 0 ? (
            <>
              <span className="rounded border border-mint/25 bg-mint/10 px-1.5 py-0.5 font-mono text-micro text-mint">
                {enabledCount} 启用
              </span>
              <span className="rounded border border-line bg-[var(--surface-sunken)] px-1.5 py-0.5 font-mono text-micro text-slate-400">
                {totalTools} {t("set.mcpTools")}
              </span>
            </>
          ) : null}
        </div>

        {servers.length > 0 ? (
          <>
            <div className="flex items-center rounded-lg border border-line bg-[var(--surface-sunken)] p-0.5">
              {(
                [
                  { key: "all", label: "全部" },
                  { key: "stdio", label: "stdio" },
                  { key: "http", label: "HTTP" },
                ] as const
              ).map((tab) => (
                <button
                  key={tab.key}
                  type="button"
                  onClick={() => setTransportFilter(tab.key)}
                  className={cn(
                    "cursor-pointer rounded-md px-2.5 py-1 font-mono text-micro transition-colors",
                    transportFilter === tab.key
                      ? "bg-accent/15 font-medium text-accent-soft"
                      : "text-slate-400 hover:text-slate-200",
                  )}
                >
                  {tab.label}
                </button>
              ))}
            </div>

            <div className="relative min-w-[160px] flex-1 sm:ml-auto sm:max-w-[220px]">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
              <input
                type="text"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="搜索名称或工具…"
                className="h-8 w-full rounded-lg border border-[var(--line-input)] bg-[var(--surface-input)] pl-8 pr-7 text-meta text-slate-200 placeholder:text-slate-500 focus:border-accent/50 focus:outline-none"
              />
              {query ? (
                <button
                  type="button"
                  onClick={() => setQuery("")}
                  aria-label={t("common.clear")}
                  className="absolute right-2 top-1/2 -translate-y-1/2 cursor-pointer text-slate-500 hover:text-slate-200"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              ) : null}
            </div>
          </>
        ) : (
          <div className="flex-1" />
        )}

        <Button size="sm" variant="primary" onClick={() => openCreate()}>
          <Plus className="h-3.5 w-3.5" />
          {t("set.mcpAdd")}
        </Button>
      </section>

      {loading ? (
        <PageLoading label={t("common.loading")} />
      ) : !servers.length ? (
        <div className="space-y-4">
          <EmptyState
            icon={Plug}
            title={t("set.mcpEmpty")}
            action={
              <Button size="sm" variant="primary" onClick={() => openCreate()}>
                <Plus className="h-3.5 w-3.5" />
                {t("set.mcpAdd")}
              </Button>
            }
          />

          <div className="grid gap-3 sm:grid-cols-2">
            {MCP_PRESETS.map((preset) => (
              <button
                key={preset.id}
                type="button"
                onClick={() => openCreate(preset)}
                className="group flex cursor-pointer flex-col gap-2 rounded-lg border border-line bg-[var(--surface-hover)] p-4 text-left transition-colors hover:border-accent/40 hover:bg-ink-900"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-line bg-[var(--surface-sunken)] text-accent">
                      {preset.transport === "stdio" ? (
                        <Terminal className="h-3.5 w-3.5" />
                      ) : (
                        <Globe className="h-3.5 w-3.5" />
                      )}
                    </span>
                    <span className="text-ui font-semibold text-slate-100 group-hover:text-accent-soft">
                      {preset.label}
                    </span>
                  </div>
                  <Badge>{preset.transport === "stdio" ? "stdio" : "HTTP"}</Badge>
                </div>
                <div className="truncate rounded-lg border border-line/70 bg-terminal px-2.5 py-1.5 font-mono text-micro text-slate-400">
                  {preset.transport === "stdio"
                    ? `${preset.command} ${preset.args}`
                    : preset.url}
                </div>
              </button>
            ))}
          </div>
        </div>
      ) : !filteredServers.length ? (
        <EmptyState
          icon={Search}
          title="未找到匹配的服务器"
          action={
            <Button
              size="sm"
              variant="secondary"
              onClick={() => {
                setQuery("");
                setTransportFilter("all");
              }}
            >
              重置筛选
            </Button>
          }
        />
      ) : (
        <div className="grid gap-3 md:grid-cols-2">
          {filteredServers.map((server) => {
            const endpoint = server.url || [server.command, ...server.args].join(" ");
            const isCopied = copiedName === server.name;
            const expanded = Boolean(expandedTools[server.name]);
            const visibleTools = expanded ? server.tools : server.tools.slice(0, 6);
            const hiddenToolCount = Math.max(0, server.tools.length - 6);

            return (
              <div
                key={server.name}
                className="flex flex-col rounded-lg border border-line bg-[var(--surface-hover)] p-4 transition-colors hover:border-line-strong"
              >
                {/* 头部：状态点 + 名称 + 协议 + 即时启停 + 编辑/删除 */}
                <div className="flex items-center gap-2">
                  <span
                    className={cn(
                      "h-2 w-2 shrink-0 rounded-full",
                      server.error ? "bg-rose" : server.enabled ? "bg-mint" : "bg-slate-600",
                    )}
                  />
                  <span className="min-w-0 truncate font-mono text-ui font-semibold text-slate-100">
                    {server.name}
                  </span>
                  <Badge>{isHttpTransport(server) ? "HTTP" : server.transport || "stdio"}</Badge>
                  <div className="ml-auto flex shrink-0 items-center gap-1.5">
                    <ToggleSwitch
                      checked={server.enabled}
                      disabled={toggleEnabled.isPending}
                      label={server.name}
                      onToggle={(next) =>
                        toggleEnabled.mutate({ serverName: server.name, nextEnabled: next })
                      }
                    />
                    <Button
                      size="icon"
                      variant="ghost"
                      title={t("set.mcpEdit")}
                      onClick={() => openEdit(server)}
                    >
                      <Pencil className="h-3.5 w-3.5" />
                    </Button>
                    <Button
                      size="icon"
                      variant="ghost"
                      className="hover:text-rose"
                      title={t("set.mcpDelete")}
                      onClick={() => setDeleteTarget(server.name)}
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>

                {/* 命令或 URL 条 + 一键复制 */}
                <div className="mt-2.5 flex items-center gap-1.5 rounded-lg border border-line bg-terminal px-2.5 py-1.5 font-mono text-micro text-slate-300">
                  <span className="min-w-0 flex-1 truncate" title={endpoint}>
                    {endpoint}
                  </span>
                  <button
                    type="button"
                    onClick={() => void copyEndpoint(server.name, endpoint)}
                    title={isCopied ? t("common.copied") : t("common.copy")}
                    className="shrink-0 cursor-pointer rounded p-0.5 text-slate-400 transition-colors hover:bg-[var(--surface-active)] hover:text-slate-100"
                  >
                    {isCopied ? (
                      <Check className="h-3 w-3 text-mint" />
                    ) : (
                      <Copy className="h-3 w-3" />
                    )}
                  </button>
                </div>

                {/* 策略与环境变量键标签 */}
                {server.require_approval || server.env_keys.length > 0 ? (
                  <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                    {server.require_approval ? (
                      <Badge tone="border-amber/30 bg-amber/10 text-amber">
                        <ShieldAlert className="h-2.5 w-2.5" />
                        {t("set.mcpRequireApproval")}
                      </Badge>
                    ) : null}
                    {server.env_keys.map((keyName) => (
                      <Badge key={keyName}>
                        <KeyRound className="h-2.5 w-2.5 text-slate-400" />
                        {keyName}
                      </Badge>
                    ))}
                  </div>
                ) : null}

                {/* 工具发现区 */}
                <div className="mt-2.5 border-t border-line/60 pt-2.5">
                  <div className="mb-1.5 flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1 font-mono text-micro text-slate-500">
                      <Wrench className="h-2.5 w-2.5" />
                      {t("set.mcpTools")}
                      {server.tools.length > 0 ? ` · ${server.tools.length}` : ""}
                    </span>
                    {hiddenToolCount > 0 ? (
                      <button
                        type="button"
                        onClick={() =>
                          setExpandedTools((prev) => ({
                            ...prev,
                            [server.name]: !prev[server.name],
                          }))
                        }
                        className="cursor-pointer font-mono text-micro text-accent hover:underline"
                      >
                        {expanded ? "收起" : `+${hiddenToolCount}`}
                      </button>
                    ) : null}
                  </div>
                  <div className="flex flex-wrap gap-1">
                    {visibleTools.length ? (
                      visibleTools.map((tool) => (
                        <span
                          key={tool.name}
                          title={tool.description || tool.name}
                          className="inline-flex items-center rounded-md border border-line bg-[var(--surface-sunken)] px-1.5 py-0.5 font-mono text-micro text-slate-300"
                        >
                          {tool.name}
                        </span>
                      ))
                    ) : (
                      <span className="text-micro text-slate-500">{t("set.mcpNoTools")}</span>
                    )}
                  </div>
                </div>

                {server.error ? (
                  <p className="mt-2 rounded-md border border-rose/25 bg-rose/10 px-2.5 py-1.5 text-micro text-rose">
                    {server.error}
                  </p>
                ) : null}
              </div>
            );
          })}
        </div>
      )}

      {deleteModal}
    </div>
  );
}
