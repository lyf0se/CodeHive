import { useState } from "react";
import {
  Activity,
  Boxes,
  ChevronDown,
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
/** args 既可能是参数字符串，也可能是 thinking 步骤的 {text} 对象。 */
function stepText(step: { args?: string | { text?: string }; summary?: string; tool: string }): string {
  const args = step.args;
  const text = typeof args === "string" ? args : args?.text;
  return step.summary || text || step.tool;
}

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
        className="flex w-full items-center gap-1.5 px-2.5 py-1.5 text-left transition hover:bg-[var(--surface-hover)]"
      >
        <ListChecks className="h-3 w-3 shrink-0 text-accent" />
        <span className="font-mono text-micro text-slate-500">
          {t("chat.plan")}
        </span>
        <span className="font-mono text-micro text-slate-300">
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
      <div className="h-0.5 w-full bg-[var(--surface-hover)]">
        <div
          className={cn("h-full transition-[color,background-color,border-color,transform,opacity]", done ? "bg-mint" : "bg-accent")}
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
                  item.status === "completed" ? "text-slate-500" : "text-slate-300",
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
      className="inline-flex items-center gap-0.5 rounded border border-line bg-[var(--surface-sunken)] px-1 py-0.5 font-mono text-micro text-slate-500"
    >
      <Icon className="h-2.5 w-2.5" />
      {count}
    </span>
  );
}

function summarizeRuntime(
  steps: ChatStep[],
  tests: TestRun[],
  servers: MCPServer[],
) {
  const subagents = steps.filter(
    (step) => step.tool === "run_subagent" || step.tool === "spawn_subagent",
  );
  const commands = steps.filter(
    (step) =>
      step.tool === "skill_command" ||
      step.tool === "run_command" ||
      step.tool === "pwsh" ||
      step.tool === "run_tests",
  );
  const runningTests = tests.filter(
    (test) => test.status === "queued" || test.status === "running",
  );
  const mcpServers = servers.filter((server) => server.enabled);
  const ignoredTools = new Set([
    "run_subagent",
    "spawn_subagent",
    "skill_command",
    "run_command",
    "pwsh",
    "run_tests",
    "todo_write",
    "ask_user",
    "remember",
    "thinking",
    "text",
  ]);
  const toolNames = [
    ...new Set(
      steps
        .filter((step) => step.kind !== "reasoning" && step.kind !== "text")
        .map((step) => step.tool),
    ),
  ].filter((tool) => tool && !ignoredTools.has(tool));
  return {
    subagents,
    commands,
    runningTests,
    mcpServers,
    toolNames,
    activityCount: commands.length + runningTests.length,
  };
}

function ChangeChips({
  changes,
  onOpen,
  limit = 30,
}: {
  changes: GitChange[];
  onOpen: (change: GitChange) => void;
  limit?: number;
}) {
  return (
    <div className="flex flex-wrap gap-1">
      {changes.slice(0, limit).map((change) => {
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
            className="inline-flex max-w-full items-center gap-1 rounded border border-line bg-[var(--surface-sunken)] px-1.5 py-0.5 font-mono text-micro text-slate-500 transition hover:border-accent/30 hover:text-accent-soft"
          >
            <span className={cn("shrink-0", tone)}>{status}</span>
            <span className="truncate">{change.path}</span>
          </button>
        );
      })}
      {changes.length > limit ? (
        <span className="shrink-0 px-1 py-0.5 font-mono text-micro text-slate-600">
          +{changes.length - limit}
        </span>
      ) : null}
    </div>
  );
}

/**
 * AI 面板标题栏“状态”按钮打开的卡片：工作区改动与运行上下文。
 * 两段默认展开，分别可折叠；文件 chip 点击直接打开 diff。
 */
export function StatusPopover({
  changes,
  branch,
  steps,
  tests,
  servers,
  onOpenChange,
  onOpenTests,
}: {
  changes: GitChange[];
  branch?: string;
  steps: ChatStep[];
  tests: TestRun[];
  servers: MCPServer[];
  onOpenChange: (change: GitChange) => void;
  onOpenTests: () => void;
}) {
  const { t } = useI18n();
  const runtime = summarizeRuntime(steps, tests, servers);
  const hasRuntime =
    runtime.subagents.length > 0 ||
    runtime.activityCount > 0 ||
    runtime.mcpServers.length > 0 ||
    runtime.toolNames.length > 0;
  // 有数据才默认展开：空态区块展开只会占掉面板上方三分之一的高度，
  // 把对话内容挤下去，而它此时只说了一句「没有」。
  const [changesOpen, setChangesOpen] = useState(changes.length > 0);
  const [runtimeOpen, setRuntimeOpen] = useState(hasRuntime);

  return (
    <div
      data-testid="status-popover"
      className="float-surface popover-enter absolute inset-x-2 top-9 z-20 max-h-[min(60vh,400px)] overflow-y-auto rounded-lg border border-line-strong p-1.5"
    >
      <section className="rounded-lg border border-line bg-[var(--surface-sunken)]">
        <button
          type="button"
          aria-expanded={changesOpen}
          aria-label={t("chat.workspaceChanges", { count: changes.length })}
          onClick={() => setChangesOpen((value) => !value)}
          className="flex w-full items-center gap-2 px-2.5 py-1.5 text-left"
        >
          <FileDiff className="h-3.5 w-3.5 shrink-0 text-amber" />
          <span className="text-micro font-medium text-slate-200">
            {t("chat.workspaceChanges", { count: changes.length })}
          </span>
          {branch ? (
            <span className="ml-auto min-w-0 truncate font-mono text-micro text-slate-500">
              {branch}
            </span>
          ) : null}
          <ChevronDown
            className={cn(
              "h-3 w-3 shrink-0 text-slate-500 transition-transform",
              !changesOpen && "-rotate-90",
            )}
          />
        </button>
        {changesOpen ? (
          <div className="border-t border-line p-1.5">
            {changes.length ? (
              <ChangeChips changes={changes} onOpen={onOpenChange} />
            ) : (
              <p className="px-1 py-1 text-micro text-slate-500">
                {t("chat.noChanges")}
              </p>
            )}
          </div>
        ) : null}
      </section>

      <section className="mt-1.5 rounded-lg border border-line bg-[var(--surface-sunken)]">
        <button
          type="button"
          aria-expanded={runtimeOpen}
          aria-label={t("runtime.title")}
          onClick={() => setRuntimeOpen((value) => !value)}
          className="flex w-full items-center gap-2 px-2.5 py-1.5 text-left"
        >
          <Activity className="h-3.5 w-3.5 shrink-0 text-accent" />
          <span className="text-micro font-medium text-slate-200">
            {t("runtime.title")}
          </span>
          <span className="flex min-w-0 items-center gap-1">
            {runtime.subagents.length ? (
              <RuntimeChip
                icon={Users}
                count={runtime.subagents.length}
                label={t("runtime.subagents")}
              />
            ) : null}
            {runtime.activityCount ? (
              <RuntimeChip
                icon={Terminal}
                count={runtime.activityCount}
                label={t("runtime.commands")}
              />
            ) : null}
            {runtime.mcpServers.length ? (
              <RuntimeChip
                icon={Wrench}
                count={runtime.mcpServers.length}
                label={t("runtime.mcp")}
              />
            ) : null}
            {runtime.toolNames.length ? (
              <RuntimeChip
                icon={Boxes}
                count={runtime.toolNames.length}
                label={t("runtime.tools")}
              />
            ) : null}
          </span>
          <ChevronDown
            className={cn(
              "ml-auto h-3 w-3 shrink-0 text-slate-500 transition-transform",
              !runtimeOpen && "-rotate-90",
            )}
          />
        </button>
        {runtimeOpen ? (
          <div className="max-h-56 space-y-2 overflow-y-auto border-t border-line px-2.5 py-2">
            {runtime.subagents.length ? (
              <section>
                <div className="mono-label pb-1">{t("runtime.subagents")}</div>
                {runtime.subagents.map((step) => (
                  <div
                    key={step.id}
                    className="flex items-center gap-1.5 text-micro text-slate-300"
                    title={stepText(step)}
                  >
                    {step.status === "running" ? (
                      <Loader2 className="h-2.5 w-2.5 shrink-0 animate-spin text-accent" />
                    ) : (
                      <Users className="h-2.5 w-2.5 shrink-0 text-slate-500" />
                    )}
                    <span className="min-w-0 flex-1 truncate">
                      {stepText(step)}
                    </span>
                    <span className="shrink-0 font-mono text-micro text-slate-500">
                      {step.status}
                    </span>
                  </div>
                ))}
              </section>
            ) : null}

            {runtime.activityCount ? (
              <section>
                <div className="mono-label pb-1">{t("runtime.commands")}</div>
                {runtime.commands.map((step) => (
                  <div
                    key={step.id}
                    className="flex items-center gap-1.5 text-micro text-slate-300"
                    title={stepText(step)}
                  >
                    {step.status === "running" ? (
                      <Loader2 className="h-2.5 w-2.5 shrink-0 animate-spin text-accent" />
                    ) : (
                      <Terminal className="h-2.5 w-2.5 shrink-0 text-slate-500" />
                    )}
                    <span className="min-w-0 flex-1 truncate">
                      {stepText(step)}
                    </span>
                    <span className="shrink-0 font-mono text-micro text-slate-500">
                      {step.status}
                    </span>
                  </div>
                ))}
                {runtime.runningTests.map((test) => (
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
                    <span className="shrink-0 font-mono text-micro text-slate-500">
                      {test.status}
                    </span>
                  </button>
                ))}
              </section>
            ) : null}

            {runtime.mcpServers.length ? (
              <section>
                <div className="mono-label pb-1">{t("runtime.mcp")}</div>
                {runtime.mcpServers.map((server) => (
                  <div
                    key={server.name}
                    className="flex items-center gap-1.5 text-micro text-slate-300"
                  >
                    <Wrench className="h-2.5 w-2.5 shrink-0 text-slate-500" />
                    <span className="min-w-0 flex-1 truncate">{server.name}</span>
                    <span className="shrink-0 font-mono text-micro tabular-nums text-slate-500">
                      {server.tools.length}
                    </span>
                  </div>
                ))}
              </section>
            ) : null}

            {runtime.toolNames.length ? (
              <section>
                <div className="mono-label pb-1">{t("runtime.tools")}</div>
                <div className="flex flex-wrap gap-1">
                  {runtime.toolNames.map((tool) => (
                    <span
                      key={tool}
                      className="rounded border border-line bg-[var(--surface-sunken)] px-1 py-0.5 font-mono text-micro text-slate-500"
                    >
                      {tool}
                    </span>
                  ))}
                </div>
              </section>
            ) : null}

            {!hasRuntime ? (
              <p className="px-1 py-1 text-micro text-slate-500">
                {t("runtime.empty")}
              </p>
            ) : null}
          </div>
        ) : null}
      </section>
    </div>
  );
}
