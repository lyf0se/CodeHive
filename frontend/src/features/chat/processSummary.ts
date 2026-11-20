/**
 * 过程摘要（对照 DeepSeek Harness 的 step-process 设计移植）。
 *
 * 一个回合里的工具调用按"活动类型"归并（读文件/搜代码/写文件/跑测试…），
 * 过程行只显示人类可读的汇总标题，细节展开才看；
 * 参考实现：dsh 的 `ui-chat/src/client/chat/step-process.ts`
 * 与 `locale.ts` 里的 `message.stepProcess.done.*` 词表。
 */
import type { ChatStep } from "@/lib/api";

export type ProcessKind =
  | "thinking"
  | "read"
  | "write"
  | "search"
  | "edit"
  | "commands"
  | "code"
  | "memory"
  | "subagents"
  | "plan"
  | "tools";

/** 工具名 → 活动类型。未登记的工具归入 tools（仍会显示工具名）。 */
const TOOL_KINDS: Record<string, ProcessKind> = {
  read_file: "read",
  read_files: "read",
  list_dir: "read",
  list_files: "read",
  file_tree: "read",
  open_file: "read",
  web_fetch: "read",
  search_code: "search",
  grep: "search",
  glob: "search",
  kb_search: "search",
  explore_code: "search",
  lsp_definition: "search",
  lsp_references: "search",
  repo_map: "search",
  impact_analysis: "search",
  find_references: "search",
  write_file: "write",
  apply_patch: "edit",
  patch: "edit",
  edit_file: "edit",
  run_command: "commands",
  pwsh: "commands",
  shell: "commands",
  skill_command: "commands",
  interjection: "commands",
  run_tests: "code",
  find_affected_tests: "code",
  run_python: "code",
  get_memory: "memory",
  remember: "memory",
  memory_search: "memory",
  search_memory: "memory",
  consolidate_memory: "memory",
  spawn_subagent: "subagents",
  run_subagent: "subagents",
  subagent: "subagents",
  update_todos: "plan",
  todo_write: "plan",
  ask_user: "tools",
};

export function kindOf(tool: string): ProcessKind {
  return TOOL_KINDS[tool] ?? "tools";
}

export interface ProcessSummary {
  /** 按出现次数降序的活动类型统计。 */
  counts: { kind: ProcessKind; count: number; tools: string[] }[];
  /** 正在运行的活动类型（没有则在跑思考）。 */
  running: ProcessKind | null;
  total: number;
  /** 执行失败的步骤数。 */
  errorCount: number;
}

/** 汇总一个回合的步骤（thinking 步骤单独由 reasoning 文本展示，不计入）。 */
export function summarizeSteps(steps: ChatStep[] | undefined, thinking: boolean): ProcessSummary {
  const buckets = new Map<ProcessKind, { kind: ProcessKind; count: number; tools: string[] }>();
  let running: ProcessKind | null = null;
  let total = 0;
  let errorCount = 0;
  for (const step of steps ?? []) {
    if (step.tool === "thinking") continue;
    const kind = kindOf(step.tool);
    const bucket = buckets.get(kind) ?? { kind, count: 0, tools: [] };
    bucket.count += 1;
    if (!bucket.tools.includes(step.tool)) bucket.tools.push(step.tool);
    buckets.set(kind, bucket);
    total += 1;
    if (step.status === "running") running = kind;
    if (step.status === "error") errorCount += 1;
  }
  const counts = [...buckets.values()].sort(
    (a, b) => b.count - a.count || a.kind.localeCompare(b.kind),
  );
  if (!running && thinking && total === 0) running = "thinking";
  return { counts, running, total, errorCount };
}

/**
 * 合成过程行标题：取前三个活动类型的本地化短语，超过三个补 "+N"。
 * 与 dsh 的 processTitle 行为一致（串接用顿号、首字母小写化交给中文文案）。
 */
export function processTitle(
  summary: ProcessSummary,
  labels: Record<ProcessKind, string>,
  labelsRunning: Record<ProcessKind, string>,
  more: (rest: number) => string,
  failedLabel?: (count: number) => string,
  join = "、",
): string {
  if (summary.running) {
    return labelsRunning[summary.running] ?? labels[summary.running] ?? labels.thinking;
  }
  const picked = summary.counts.slice(0, 3).map((item) => labels[item.kind]);
  if (picked.length === 0) return labels.thinking;
  const rest = summary.counts.length - picked.length;
  let title = picked.join(join);
  if (rest > 0) {
    title = `${title}${more(rest)}`;
  }
  if (summary.errorCount > 0 && failedLabel) {
    title = `${title} ${failedLabel(summary.errorCount)}`;
  }
  return title;
}
