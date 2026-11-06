import type { Dispatch, RefObject, SetStateAction } from "react";
import {
  ArrowUp,
  ChevronRight,
  Clock3,
  FileCode2,
  ListTodo,
  MessageSquarePlus,
  Play,
  Plus,
  X,
} from "lucide-react";

import { Button } from "@/components/ui/Button";
import { Textarea } from "@/components/ui/Field";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import type { SendBehavior } from "@/store/sendBehavior";
import type { QueuedMessage } from "../chatQueue";
import { AddMenu, type AddMenuAction } from "../AddMenu";
import { ApprovalModeControl } from "../ApprovalModeControl";
import { ContextRing } from "../ContextRing";
import { PromptDialog } from "../PromptDialog";

/**
 * 输入框的斜杠 / @ 文件 / 命令菜单状态（原 AiPanel 内联字面量类型，随
 * seat 化一起显式导出，供编排层与 seat 共用）。
 */
export type ComposerMenu = {
  kind: "skill" | "file" | "command";
  query: string;
  scope?: "plus" | "slash";
};

/**
 * H5 第三刀 ③（docs/56）：AI 面板「输入区」区块 seat（props-only）。
 *
 * 从 AiPanel 巨石中整体迁出的 JSX（+ 菜单 / 技能与文件候选 / 排队消息 /
 * 输入框 / 底部动作条），DOM 输出与迁移前完全一致（seat 不渲染额外包裹
 * 元素）。草稿文本、菜单状态、发送行为偏好、排队消息均由编排层注入；
 * 命令执行、发送 / 插话 / 停止 / 发起 run 等涉及 API 与 store 的动作全部
 * 通过回调上抛。本组件不发请求、不订阅 store。
 */
export function ComposerSeat({
  input,
  composerRef,
  onInputChange,
  pending,
  hasIndex,
  hasConversation,
  sendBehavior,
  queued,
  removeQueued,
  menu,
  setMenu,
  menuIndex,
  setMenuIndex,
  menuListRef,
  menuOptions,
  menuTotal,
  addMenuSkills,
  onInsertCommand,
  onPickSkill,
  onPickFile,
  onOpenSkillDetail,
  onSend,
  onSendPlain,
  onInterject,
  onStop,
  onStartRun,
  runPending,
  planMode,
  onTogglePlanMode,
  promptDialog,
  onPromptDialogChange,
  onSubmitPrompt,
  usedPct,
  modelLabel,
  onOpenContext,
  onOpenModelSettings,
}: {
  input: string;
  /** 输入框 ref（编排层持有：草稿预填焦点 / 插入命令后抢焦点都用到）。 */
  composerRef: RefObject<HTMLTextAreaElement | null>;
  /** 输入变化：编排层统一负责 setInput 与斜杠 / @ 菜单探测。 */
  onInputChange: (value: string, caret: number) => void;
  pending: boolean;
  hasIndex: boolean;
  /** 是否已有会话（插话按钮、上下文环显示都依赖它）。 */
  hasConversation: boolean;
  sendBehavior: SendBehavior;
  queued: QueuedMessage[];
  removeQueued: (id: string) => void;
  menu: ComposerMenu | null;
  setMenu: Dispatch<SetStateAction<ComposerMenu | null>>;
  menuIndex: number;
  setMenuIndex: Dispatch<SetStateAction<number>>;
  menuListRef: RefObject<HTMLDivElement | null>;
  menuOptions: Array<{ name: string; description: string } | { path: string }>;
  menuTotal: number;
  /** 「+」菜单里的技能列表（编排层已把内置项与远端技能合并好）。 */
  addMenuSkills: { name: string; description: string }[];
  onInsertCommand: (action: AddMenuAction) => void;
  onPickSkill: (name: string) => void;
  onPickFile: (path: string) => void;
  /** 打开技能详情（编排层的 skillDetail 状态与详情查询留在编排层）。 */
  onOpenSkillDetail: (name: string) => void;
  onSend: () => void;
  /** 右下角发送按钮：原实现直接调 send()，不经过斜杠命令检查。 */
  onSendPlain: () => void;
  onInterject: () => void;
  onStop: () => void;
  onStartRun: (goal: string) => void;
  runPending: boolean;
  planMode: boolean;
  onTogglePlanMode: () => void;
  promptDialog: "goal" | "feedback" | null;
  onPromptDialogChange: (next: "goal" | "feedback" | null) => void;
  onSubmitPrompt: (value: string) => void;
  usedPct: number;
  /** 当前模型名（编排层来自 ai-config 查询；空值时 seat 回退为 —）。 */
  modelLabel: string | undefined;
  onOpenContext: () => void;
  onOpenModelSettings: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="shrink-0 border-t border-line p-2">
      <div className="relative rounded-2xl border border-line bg-ink-950/60 p-2 transition focus-within:border-accent/35">
        {menu?.kind === "command" ? (
          <AddMenu
            open
            query={menu.query}
            scope={menu.scope ?? "slash"}
            skills={addMenuSkills}
            onClose={() => setMenu(null)}
            onSelect={onInsertCommand}
            onSkill={onPickSkill}
          />
        ) : null}
        {menu && menu.kind !== "command" ? (
          <div
            ref={menuListRef}
            className="absolute bottom-full left-0 right-0 z-20 mb-1.5 max-h-64 overflow-y-auto rounded-lg border border-line bg-ink-900 p-1 shadow-2xl"
          >
            <div className="px-1.5 pb-1 font-mono text-tiny uppercase tracking-[0.12em] text-slate-600">
              {t(menu.kind === "skill" ? "chat.skillMenu" : "chat.fileMenu")}
            </div>
            {menuOptions.length ? (
              menu.kind === "skill" ? (
                (menuOptions as { name: string; description: string }[]).map((skill, index) => {
                  const builtin = skill.name === "remember" || skill.name === "memory";
                  return (
                    <div
                      key={skill.name}
                      className={cn(
                        "flex items-center rounded-md transition hover:bg-white/[0.05]",
                        index === menuIndex && "bg-white/[0.06]",
                      )}
                    >
                      <button
                        type="button"
                        data-menu-index={index}
                        onClick={() => onPickSkill(skill.name)}
                        className="flex min-w-0 flex-1 items-start gap-2 px-1.5 py-1 text-left"
                      >
                        <span className="shrink-0 font-mono text-meta text-slate-200">
                          /{skill.name}
                        </span>
                        <span className="min-w-0 flex-1 truncate text-micro text-slate-500">
                          {skill.description}
                        </span>
                      </button>
                      {!builtin ? (
                        <button
                          type="button"
                          title={t("chat.skillDetail")}
                          aria-label={t("chat.skillDetail")}
                          onClick={(event) => {
                            event.stopPropagation();
                            onOpenSkillDetail(skill.name);
                            setMenu(null);
                          }}
                          className="mr-1 rounded p-0.5 text-slate-600 transition hover:text-slate-200"
                        >
                          <ChevronRight className="h-3 w-3" />
                        </button>
                      ) : null}
                    </div>
                  );
                })
              ) : (
                (menuOptions as { path: string }[]).map((file, index) => (
                  <button
                    key={file.path}
                    type="button"
                    data-menu-index={index}
                    onClick={() => onPickFile(file.path)}
                    className={cn(
                      "flex w-full items-center gap-2 rounded-md px-1.5 py-1 text-left transition hover:bg-white/[0.05]",
                      index === menuIndex && "bg-white/[0.06]",
                    )}
                  >
                    <FileCode2 className="h-3 w-3 shrink-0 text-slate-600" />
                    <span className="min-w-0 flex-1 truncate font-mono text-micro text-slate-300">
                      {file.path}
                    </span>
                  </button>
                ))
              )
            ) : (
              <p className="px-1.5 py-2 text-micro text-slate-600">
                {menu.kind === "file" && !menu.query
                  ? t("chat.fileMenuHint")
                  : t("chat.menuEmpty")}
              </p>
            )}
            {menuTotal > menuOptions.length ? (
              <p className="px-1.5 pb-0.5 pt-1 text-tiny text-slate-600">
                {t("chat.menuMore", { count: menuTotal - menuOptions.length })}
              </p>
            ) : null}
          </div>
        ) : null}
        {queued.length ? (
          <div className="mb-1 max-h-20 space-y-1 overflow-y-auto">
            {queued.map((item) => (
              <div
                key={item.id}
                data-testid="queued-message"
                className="flex items-center gap-1.5 rounded-md border border-line bg-white/[0.02] px-1.5 py-1 text-micro text-slate-400"
              >
                <Clock3 className="h-2.5 w-2.5 shrink-0 text-slate-600" />
                <span className="min-w-0 flex-1 truncate" title={item.text}>
                  {item.text}
                </span>
                <button
                  type="button"
                  onClick={() => removeQueued(item.id)}
                  aria-label={t("chat.removeQueued")}
                  title={t("chat.removeQueued")}
                  className="rounded p-0.5 text-slate-600 transition hover:text-slate-300"
                >
                  <X className="h-2.5 w-2.5" />
                </button>
              </div>
            ))}
          </div>
        ) : null}
        <Textarea
          ref={composerRef}
          value={input}
          onChange={(event) => {
            onInputChange(
              event.target.value,
              event.target.selectionStart ?? event.target.value.length,
            );
          }}
          onKeyDown={(event) => {
            if (menu) {
              if (event.key === "Escape") {
                event.preventDefault();
                setMenu(null);
                return;
              }
              if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                event.preventDefault();
                if (menuOptions.length) {
                  const step = event.key === "ArrowDown" ? 1 : -1;
                  setMenuIndex(
                    (index) => (index + step + menuOptions.length) % menuOptions.length,
                  );
                }
                return;
              }
              if (event.key === "Enter" && menuOptions.length) {
                event.preventDefault();
                const option = menuOptions[menuIndex];
                if (menu.kind === "skill") {
                  onPickSkill((option as { name: string }).name);
                } else {
                  onPickFile((option as { path: string }).path);
                }
                return;
              }
            }
            if (event.nativeEvent.isComposing) return;
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              setMenu(null);
              if (!pending) {
                onSend();
                return;
              }
              const secondary = event.ctrlKey || event.metaKey;
              const mode: SendBehavior = secondary
                ? sendBehavior === "queue"
                  ? "interject"
                  : "queue"
                : sendBehavior;
              if (mode === "queue") {
                onSend();
              } else {
                void onInterject();
              }
            }
          }}
          rows={2}
          placeholder={
            !hasIndex
              ? t("chat.placeholderNoIndex")
              : pending
                ? t("chat.queueInterjectPlaceholder")
                : t("chat.composerPlaceholder")
          }
          disabled={!hasIndex}
          className="min-h-[56px] resize-none border-0 bg-transparent px-1 py-1 text-ui focus:ring-0"
        />
        <div className="relative mt-1 flex items-center gap-1.5">
          <button
            type="button"
            data-command-trigger
            onClick={() => {
              setMenu((current) =>
                current?.kind === "command"
                  ? null
                  : { kind: "command", query: "", scope: "plus" },
              );
              composerRef.current?.focus();
            }}
            title={t("chat.addMenu")}
            aria-label={t("chat.addMenu")}
            className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-line text-slate-500 transition hover:border-line-strong hover:text-slate-200"
          >
            <Plus className="h-3.5 w-3.5" />
          </button>
          <PromptDialog
            open={promptDialog === "goal"}
            title={t("chat.add.goal")}
            hint={t("chat.add.goalHint")}
            placeholder={t("chat.goalPlaceholder")}
            onClose={() => onPromptDialogChange(null)}
            onSubmit={onSubmitPrompt}
          />
          <PromptDialog
            open={promptDialog === "feedback"}
            title={t("chat.add.feedback")}
            hint={t("chat.add.feedbackHint")}
            placeholder={t("chat.feedbackPlaceholder")}
            onClose={() => onPromptDialogChange(null)}
            onSubmit={onSubmitPrompt}
          />
          <ApprovalModeControl />
          <button
            type="button"
            onClick={onTogglePlanMode}
            aria-pressed={planMode}
            title={t("chat.planModeHint")}
            className={cn(
              "flex h-6 shrink-0 items-center gap-1 rounded-full border px-2 text-tiny transition",
              planMode
                ? "border-accent/50 bg-accent/15 text-accent"
                : "border-line text-slate-500 hover:border-line-strong hover:text-slate-200",
            )}
          >
            <ListTodo className="h-3 w-3" />
            {t("chat.planMode")}
          </button>
          <div className="ml-auto flex min-w-0 items-center gap-1.5">
            <button
              type="button"
              onClick={onOpenContext}
              title={`${t("chat.contextTitle")} · ${
                hasConversation ? `${usedPct.toFixed(1)}%` : "—"
              }`}
              aria-label={t("chat.contextTitle")}
              className="hidden shrink-0 items-center rounded p-0.5 transition hover:bg-white/[0.06] sm:inline-flex"
            >
              <ContextRing pct={hasConversation ? usedPct : 0} size={12} />
            </button>
            <button
              type="button"
              onClick={onOpenModelSettings}
              title={t("chat.modelSettings")}
              aria-label={t("chat.modelSettings")}
              className="hidden min-w-0 items-center gap-0.5 font-mono text-tiny text-slate-500 transition hover:text-slate-200 sm:flex"
            >
              <span className="max-w-[130px] truncate">
                {modelLabel || "—"}
              </span>
              <ChevronRight className="h-3 w-3 shrink-0 rotate-90 text-slate-600" />
            </button>
            {pending ? (
              <>
                <Button
                  size="sm"
                  variant="secondary"
                  className="h-6 px-2 text-micro"
                  onClick={onStop}
                >
                  {t("chat.stop")}
                </Button>
                <Button
                  size="sm"
                  variant={sendBehavior === "queue" ? "primary" : "secondary"}
                  className="h-6 px-2 text-micro"
                  onClick={onSend}
                  disabled={!input.trim()}
                  title={t("chat.queueAction")}
                  aria-label={t("chat.queueAction")}
                >
                  <Clock3 className="h-2.5 w-2.5" />
                </Button>
                <Button
                  size="sm"
                  variant={sendBehavior === "interject" ? "primary" : "secondary"}
                  className="h-6 px-2 text-micro"
                  onClick={() => void onInterject()}
                  disabled={!input.trim() || !hasConversation}
                  title={t("chat.interjectHint")}
                  aria-label={t("chat.interjectAction")}
                >
                  <MessageSquarePlus className="h-2.5 w-2.5" />
                </Button>
              </>
            ) : (
              <Button
                size="sm"
                variant="secondary"
                className="h-6 px-2 text-micro"
                onClick={() => onStartRun(input.trim())}
                loading={runPending}
                disabled={!hasIndex || !input.trim() || runPending}
                title={t("chat.runHint")}
                aria-label={t("chat.runHint")}
              >
                {runPending ? null : <Play className="h-2.5 w-2.5" />}
              </Button>
            )}
            <button
              type="button"
              onClick={onSendPlain}
              disabled={!hasIndex || !input.trim() || runPending}
              title={t("chat.send")}
              aria-label={t("chat.send")}
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-accent text-ink-950 transition hover:bg-accent-soft disabled:cursor-not-allowed disabled:opacity-40"
            >
              <ArrowUp className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
