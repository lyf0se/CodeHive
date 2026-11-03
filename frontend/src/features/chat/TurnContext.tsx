import {
  Activity,
  ChevronRight,
  FileDiff,
  ListChecks,
  Loader2,
  Terminal,
  Users,
  Wrench,
} from "lucide-react";

import { useI18n } from "@/i18n";
import type { ChatStep, ChatTodoItem } from "@/lib/api";
import type { GitChange, MCPServer, TestRun } from "@/lib/types";
import { cn } from "@/lib/utils";

/** 找到最近一条带 todo 的助手消息；旧消息里的计划只在历史里保留。 */
export function latestTodos(
  messages: { todos?: ChatTodoItem[] }[],
): { index: number; todos: ChatTodoItem[] } {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const todos = messages[index].todos;
    if (todos?.length) return { index, todos };
  }
  return { index: -1, todos: [] };
}

/** 最近一条带工具步骤的助手消息，用于运行上下文条。 */
export function latestSteps(
  messages: { steps?: ChatStep[] }[],
): ChatStep[] {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const steps = messages[index].steps;
    if (steps?.length) return steps;
  }
  return [];
}

function todoTone(status: ChatTodoItem["status"]) {
  if (status === "completed") return "border-mint bg-mint";
  if (status === "in_progress") return "border-accent bg-accent/40";
  return "border-slate-600";
}

/** AI 面板顶部的计划条：默认一行，点开后显示完整清单。 */
export function PlanStrip({
  todos,
  open,
  onToggle,
}: {
  todos: ChatTodoItem[];
  open: boolean;
  onToggle: () => void;
}) {
  const { t } = useI18n();
  if (!todos.length) return null;

  const completed = todos.filter((item) => item.status === "completed").length;
  const active =
    todos.find((item) => item.status === "in_progress") ??
    todos.find((item) => item.status === "pending");
  const percent = (completed / todos.length) * 100;
  const done = completed === todos.length;

  return (
    <div className="shrink-0 border-b border-line">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        aria-label={t("chat.planToggle")}
        className="flex w-full items-center gap-1.5 px-2.5 py-1.5 text-left transition hover:bg-white/[0.03]"
      >
        <ListChecks className="h-3 w-3 shrink-0 text-accent" />
        <span className="font-mono text-tiny uppercase tracking-[0.12em] text-slate-500">
          {t("chat.plan")}
        </span>
        <span className="font-mono text-tiny text-slate-300">
          {completed}/{todos.length}
        </span>
        <span className="min-w-0 flex-1 truncate text-micro text-slate-500">
          {active?.content ?? t("chat.planDone")}
        </span>
        <ChevronRight
          className={cn(
            "h-3 w-3 shrink-0 text-slate-600 transition-transform",
            open && "rotate-90",
          )}
        />
      </button>
      <div className="h-0.5 w-full bg-white/[0.04]">
        <div
          className={cn("h-full transition-all", done ? "bg-mint" : "bg-accent")}
          style={{ width: `${percent}%` }}
        />
      </div>
      {open ? (
        <div className="max-h-40 space-y-1 overflow-y-auto border-t border-line px-2.5 py-2">
          {todos.map((item, index) => (
            <div
              key={`${index}-${item.content}`}
              className="flex items-start gap-1.5 text-micro leading-relaxed"
            >
              <span
                className={cn(
                  "mt-0.5 h-2 w-2 shrink-0 rounded-full border",
                  todoTone(item.status),
                )}
              />
              <span
                className={cn(
                  item.status === "completed"
                    ? "text-slate-600 line-through"
                    : "text-slate-300",
                )}
              >
                {item.content}
              </span>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/** AI 面板顶部的工作区改动条；点击文件直接打开 main 区的 diff。 */
export function ChangesStrip({
  changes,
  branch,
  onOpen,
}: {
  changes: GitChange[];
  branch?: string;
  onOpen: (change: GitChange) => void;
}) {
  const { t } = useI18n();
  if (!changes.length) return null;

  return (
    <div className="shrink-0 border-b border-line px-2 py-1.5">
      <div className="flex items-center gap-1.5">
        <FileDiff className="h-3 w-3 shrink-0 text-amber" />
        <span className="font-mono text-tiny uppercase tracking-[0.12em] text-slate-500">
          {t("chat.workspaceChanges", { count: changes.length })}
        </span>
        {branch ? (
          <span className="ml-auto truncate font-mono text-tiny text-slate-600">
            {branch}
          </span>
        ) : null}
      </div>
      <div className="mt-1 flex gap-1 overflow-x-auto pb-0.5">
        {changes.slice(0, 20).map((change) => {
          const status = change.status.trim() || "??";
          const tone = status.includes("D")
            ? "text-rose"
            : status.includes("A") || status === "??"
              ? "text-mint"
              : "text-amber";
          return (
            <button
              key={`${change.status}-${change.path}`}
              type="button"
              title={`${status} · ${change.path}`}
              onClick={() => onOpen(change)}
              className="inline-flex max-w-[160px] shrink-0 items-center gap-1 rounded border border-line bg-white/[0.02] px-1.5 py-0.5 font-mono text-tiny text-slate-500 transition hover:border-accent/30 hover:text-accent-soft"
            >
              <span className={cn("shrink-0", tone)}>{status}</span>
              <span className="truncate">{change.path.split("/").pop()}</span>
            </button>
          );
        })}
        {changes.length > 20 ? (
          <span className="shrink-0 px-1 py-0.5 font-mono text-tiny text-slate-600">
            +{changes.length - 20}
          </span>
        ) : null}
      </div>
    </div>
  );
}

function RuntimeChip({
  icon: Icon,
  count,
  label,
}: {
  icon: typeof Users;
  count: number;
  label: string;
}) {
  return (
    <span
      title={label}
      className="inline-flex items-center gap-0.5 rounded border border-line bg-white/[0.02] px-1 py-0.5 font-mono text-tiny text-slate-500"
    >
      <Icon className="h-2.5 w-2.5" />
      {count}
    </span>
  );
}

/** 运行上下文条：子代理、后台命令/测试、MCP 与工具调用摘要。 */
export function RuntimeStrip({
  steps,
  tests,
  servers,
  open,
  onToggle,
  onOpenTests,
}: {
  steps: ChatStep[];
  tests: TestRun[];
  servers: MCPServer[];
  open: boolean;
  onToggle: () => void;
  onOpenTests: () => void;
}) {
  const { t } = useI18n();
  const subagents = steps.filter(
    (step) => step.tool === "run_subagent" || step.tool === "spawn_subagent",
  );
  const commands = steps.filter((step) => step.tool === "skill_command");
  const runningTests = tests.filter(
    (test) => test.status === "queued" || test.status === "running",
  );
  const mcpServers = servers.filter((server) => server.enabled);
  const ignoredTools = new Set([
    "run_subagent",
    "spawn_subagent",
    "skill_command",
    "todo_write",
    "ask_user",
    "remember",
  ]);
  const toolNames = [...new Set(steps.map((step) => step.tool))].filter(
    (tool) => !ignoredTools.has(tool),
  );

  if (
    !subagents.length &&
    !commands.length &&
    !runningTests.length &&
    !mcpServers.length
  ) {
    return null;
  }

  const activityCount = commands.length + runningTests.length;

  return (
    <div className="shrink-0 border-b border-line">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        aria-label={t("runtime.title")}
        className="flex w-full items-center gap-1.5 px-2.5 py-1.5 text-left transition hover:bg-white/[0.03]"
      >
        <Activity className="h-3 w-3 shrink-0 text-accent" />
        <span className="font-mono text-tiny uppercase tracking-[0.12em] text-slate-500">
          {t("runtime.title")}
        </span>
        {subagents.length ? (
          <RuntimeChip
            icon={Users}
            count={subagents.length}
            label={t("runtime.subagents")}
          />
        ) : null}
        {activityCount ? (
          <RuntimeChip
            icon={Terminal}
            count={activityCount}
            label={t("runtime.commands")}
          />
        ) : null}
        {mcpServers.length ? (
          <RuntimeChip
            icon={Wrench}
            count={mcpServers.length}
            label={t("runtime.mcp")}
          />
        ) : null}
        {toolNames.length ? (
          <RuntimeChip
            icon={Wrench}
            count={toolNames.length}
            label={t("runtime.tools")}
          />
        ) : null}
        <ChevronRight
          className={cn(
            "ml-auto h-3 w-3 shrink-0 text-slate-600 transition-transform",
            open && "rotate-90",
          )}
        />
      </button>

      {open ? (
        <div className="max-h-44 space-y-2 overflow-y-auto border-t border-line px-2.5 py-2">
          {subagents.length ? (
            <section>
              <div className="mono-label pb-1">{t("runtime.subagents")}</div>
              {subagents.map((step) => (
                <div
                  key={step.id}
                  className="flex items-center gap-1.5 text-micro text-slate-300"
                  title={step.args}
                >
                  {step.status === "running" ? (
                    <Loader2 className="h-2.5 w-2.5 shrink-0 animate-spin text-accent" />
                  ) : (
                    <Users className="h-2.5 w-2.5 shrink-0 text-slate-500" />
                  )}
                  <span className="min-w-0 flex-1 truncate">
                    {step.summary || step.args || step.tool}
                  </span>
                  <span className="shrink-0 font-mono text-tiny text-slate-600">
                    {step.status}
                  </span>
                </div>
              ))}
            </section>
          ) : null}

          {activityCount ? (
            <section>
              <div className="mono-label pb-1">{t("runtime.commands")}</div>
              {commands.map((step) => (
                <div
                  key={step.id}
                  className="flex items-center gap-1.5 text-micro text-slate-300"
                  title={step.args}
                >
                  {step.status === "running" ? (
                    <Loader2 className="h-2.5 w-2.5 shrink-0 animate-spin text-accent" />
                  ) : (
                    <Terminal className="h-2.5 w-2.5 shrink-0 text-slate-500" />
                  )}
                  <span className="min-w-0 flex-1 truncate">
                    {step.summary || step.args || step.tool}
                  </span>
                  <span className="shrink-0 font-mono text-tiny text-slate-600">
                    {step.status}
                  </span>
                </div>
              ))}
              {runningTests.map((test) => (
                <button
                  key={test.id}
                  type="button"
                  onClick={onOpenTests}
                  className="flex w-full items-center gap-1.5 rounded text-left text-micro text-slate-300 transition hover:text-accent-soft"
                >
                  {test.status === "running" ? (
                    <Loader2 className="h-2.5 w-2.5 shrink-0 animate-spin text-accent" />
                  ) : (
                    <Terminal className="h-2.5 w-2.5 shrink-0 text-slate-500" />
                  )}
                  <span className="min-w-0 flex-1 truncate">
                    {test.command || t("nav.tests")}
                  </span>
                  <span className="shrink-0 font-mono text-tiny text-slate-600">
                    {test.status}
                  </span>
                </button>
              ))}
            </section>
          ) : null}

          {mcpServers.length ? (
            <section>
              <div className="mono-label pb-1">{t("runtime.mcp")}</div>
              {mcpServers.map((server) => (
                <div
                  key={server.name}
                  className="flex items-center gap-1.5 text-micro text-slate-300"
                >
                  <Wrench className="h-2.5 w-2.5 shrink-0 text-slate-500" />
                  <span className="min-w-0 flex-1 truncate">{server.name}</span>
                  <span className="shrink-0 font-mono text-tiny text-slate-600">
                    {server.tools.length}
                  </span>
                </div>
              ))}
            </section>
          ) : null}

          {toolNames.length ? (
            <section>
              <div className="mono-label pb-1">{t("runtime.tools")}</div>
              <div className="flex flex-wrap gap-1">
                {toolNames.map((tool) => (
                  <span
                    key={tool}
                    className="rounded border border-line bg-white/[0.02] px-1 py-0.5 font-mono text-tiny text-slate-500"
                  >
                    {tool}
                  </span>
                ))}
              </div>
            </section>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
