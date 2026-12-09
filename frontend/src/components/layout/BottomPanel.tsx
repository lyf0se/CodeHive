import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Plus, Trash2, X } from "lucide-react";

import { PaneHeader, PaneHeaderButton } from "@/components/ui/PaneHeader";
import {
  EMPTY_CONSOLE,
  useConsoleStore,
  type ConsoleLineKind,
  type ConsoleSession,
} from "@/features/console/consoleStore";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

const LINE_CLASS: Record<ConsoleLineKind, string> = {
  command: "text-slate-200",
  stdout: "text-slate-300",
  stderr: "text-rose",
  error: "text-rose",
  info: "text-slate-500",
};

function promptFor(session: ConsoleSession | undefined): string {
  const cwd = session?.cwd ?? "";
  const prefix = session?.shell?.toLowerCase() === "powershell" ? "PS " : "";
  return cwd ? `${prefix}${cwd}>` : `${prefix}>`;
}

export function BottomPanel({
  workspaceId,
  height,
  onClose,
}: {
  workspaceId: string;
  height: number;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const [input, setInput] = useState("");
  const [historyIndex, setHistoryIndex] = useState(-1);
  const scrollRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const aborts = useRef(new Map<string, AbortController>());

  const workspace = useConsoleStore((store) => store.byWorkspace[workspaceId]);
  const ensureSession = useConsoleStore((store) => store.ensureSession);
  const addSession = useConsoleStore((store) => store.addSession);
  const closeSession = useConsoleStore((store) => store.closeSession);
  const setActive = useConsoleStore((store) => store.setActive);
  const patchSession = useConsoleStore((store) => store.patchSession);
  const appendLine = useConsoleStore((store) => store.appendLine);
  const appendOutput = useConsoleStore((store) => store.appendOutput);
  const clearSession = useConsoleStore((store) => store.clearSession);

  useEffect(() => {
    ensureSession(workspaceId);
  }, [workspaceId, ensureSession]);

  const sessions = workspace?.sessions ?? EMPTY_CONSOLE.sessions;
  const active =
    sessions.find((session) => session.id === workspace?.activeId) ?? sessions[0];
  const activeId = active?.id ?? null;

  const info = useQuery({
    queryKey: ["console-info", workspaceId],
    queryFn: () => api.consoleInfo(workspaceId),
    staleTime: Infinity,
  });

  useEffect(() => {
    if (!info.data || !activeId) return;
    patchSession(workspaceId, activeId, (session) => ({
      ...session,
      shell: session.shell ?? info.data.shell,
      version: session.version ?? info.data.version,
      cwd: session.cwd ?? info.data.cwd,
    }));
  }, [info.data, activeId, workspaceId, patchSession]);

  useEffect(() => {
    const element = scrollRef.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [active?.lines]);

  useEffect(() => {
    if (activeId) inputRef.current?.focus();
  }, [activeId]);

  useEffect(() => {
    const controllers = aborts.current;
    return () => {
      controllers.forEach((controller) => controller.abort());
      controllers.clear();
    };
  }, []);

  const stopSession = (sessionId: string) => aborts.current.get(sessionId)?.abort();

  const close = (sessionId: string) => {
    stopSession(sessionId);
    closeSession(workspaceId, sessionId);
  };

  const run = async (session: ConsoleSession, raw: string) => {
    const command = raw.trim();
    if (!command || session.running) return;
    setInput("");
    setHistoryIndex(-1);

    const controller = new AbortController();
    aborts.current.set(session.id, controller);
    patchSession(workspaceId, session.id, (current) => ({
      ...current,
      running: true,
      history: [...current.history.filter((item) => item !== command), command].slice(-100),
    }));
    appendLine(workspaceId, session.id, "command", command, promptFor(session));

    try {
      await api.consoleStream(
        workspaceId,
        { command, cwd: session.cwd ?? undefined },
        {
          signal: controller.signal,
          onMeta: (meta) =>
            patchSession(workspaceId, session.id, (current) => ({
              ...current,
              shell: meta.shell,
              version: meta.version,
              cwd: meta.cwd,
            })),
          onOutput: (text, stream) =>
            appendOutput(workspaceId, session.id, stream, text),
          onDone: (done) => {
            patchSession(workspaceId, session.id, (current) => ({
              ...current,
              running: false,
              cwd: done.cwd,
            }));
            if (done.timed_out) {
              appendLine(workspaceId, session.id, "error", t("panel.terminalTimeout"));
            }
          },
          onError: (message) => {
            patchSession(workspaceId, session.id, (current) => ({
              ...current,
              running: false,
            }));
            appendLine(workspaceId, session.id, "error", message);
          },
        },
      );
    } catch (error) {
      if (controller.signal.aborted) {
        appendLine(workspaceId, session.id, "info", t("panel.terminalStopped"));
      } else {
        appendLine(
          workspaceId,
          session.id,
          "error",
          error instanceof Error ? error.message : String(error),
        );
      }
    } finally {
      patchSession(workspaceId, session.id, (current) => ({
        ...current,
        running: false,
      }));
      aborts.current.delete(session.id);
    }
  };

  const recall = (session: ConsoleSession, direction: -1 | 1) => {
    const history = session.history;
    if (!history.length) return;
    if (direction === -1) {
      const next = Math.min(historyIndex + 1, history.length - 1);
      setHistoryIndex(next);
      setInput(history[history.length - 1 - next]);
      return;
    }
    if (historyIndex <= 0) {
      setHistoryIndex(-1);
      setInput("");
      return;
    }
    const next = historyIndex - 1;
    setHistoryIndex(next);
    setInput(history[history.length - 1 - next]);
  };

  const prompt = promptFor(active);

  return (
    <section
      className="flex min-h-0 shrink-0 flex-col overflow-hidden bg-[var(--surface-sunken)]"
      style={{ height: "var(--panel-h, 220px)" }}
    >
      {/* 标题栏与会话标签合并为一行：终端名 + 会话切换 + 操作，省掉一层 32px 高的工具条。 */}
      <PaneHeader
        title={t("panel.terminal")}
        meta={
          <div className="flex min-w-0 items-center gap-0.5 overflow-x-auto">
            {sessions.map((session) => {
              const isActive = session.id === activeId;
              return (
                <div
                  key={session.id}
                  className={cn(
                    "group relative flex h-6 shrink-0 items-center gap-1 rounded px-1.5 text-micro transition-colors duration-150",
                    isActive
                      ? "bg-[var(--surface-selected)] text-slate-100"
                      : "text-slate-500 hover:text-slate-300",
                  )}
                >
                  {/* 激活指示条：与文件树、命令面板同一套语言 */}
                  <span
                    aria-hidden="true"
                    className={cn(
                      "pointer-events-none absolute inset-x-1 bottom-0 h-[2px] origin-center rounded-full bg-accent transition-transform duration-150",
                      isActive ? "scale-x-100" : "scale-x-0",
                    )}
                  />
                  <button
                    type="button"
                    onClick={() => setActive(workspaceId, session.id)}
                    className="max-w-[120px] cursor-pointer truncate"
                  >
                    {t("panel.terminalLocal")}
                  </button>
                  <button
                    type="button"
                    aria-label={t("panel.terminalClose")}
                    title={t("panel.terminalClose")}
                    onClick={() => close(session.id)}
                    className="cursor-pointer rounded p-0.5 text-slate-500 transition-colors duration-150 hover:text-slate-200"
                  >
                    <X className="h-2.5 w-2.5" />
                  </button>
                </div>
              );
            })}
            <PaneHeaderButton
              label={t("panel.terminalNew")}
              ariaLabel={t("panel.terminalNew")}
              onClick={() => addSession(workspaceId)}
            >
              <Plus className="h-3.5 w-3.5" />
            </PaneHeaderButton>
          </div>
        }
        actions={
          <>
            {active ? (
              <PaneHeaderButton
                label={t("panel.terminalClear")}
                onClick={() => clearSession(workspaceId, active.id)}
              >
                <Trash2 className="h-3.5 w-3.5" />
              </PaneHeaderButton>
            ) : null}
            <PaneHeaderButton label={t("common.close")} onClick={onClose}>
              <X className="h-3.5 w-3.5" />
            </PaneHeaderButton>
          </>
        }
      />

      {active ? (
        <div
          ref={scrollRef}
          data-testid="console-output"
          onClick={() => inputRef.current?.focus()}
          className="min-h-0 flex-1 cursor-text overflow-auto bg-terminal px-3 py-2 font-mono text-code leading-[1.7]"
        >
          {active.shell ? (
            <div className="whitespace-pre-wrap text-slate-500">
              {active.shell}
              {active.version ? ` ${active.version}` : ""}
            </div>
          ) : null}
          {active.lines.map((line) => (
            <div
              key={line.id}
              className={cn("whitespace-pre-wrap break-words", LINE_CLASS[line.kind])}
            >
              {line.kind === "command" ? (
                <>
                  <span className="text-slate-500">
                    {line.prompt ?? promptFor(active)}
                  </span>
                  <span className="text-slate-200"> {line.text}</span>
                </>
              ) : (
                line.text
              )}
            </div>
          ))}
          <form
            className="flex flex-wrap items-baseline"
            onSubmit={(event) => {
              event.preventDefault();
              void run(active, input);
            }}
          >
            <span
              className="max-w-full shrink-0 whitespace-pre-wrap break-all text-slate-400"
              title={active.cwd ?? undefined}
            >
              {prompt}
            </span>
            <input
              ref={inputRef}
              data-testid="console-input"
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "ArrowUp") {
                  event.preventDefault();
                  recall(active, -1);
                } else if (event.key === "ArrowDown") {
                  event.preventDefault();
                  recall(active, 1);
                } else if (
                  event.key.toLowerCase() === "l" &&
                  (event.ctrlKey || event.metaKey)
                ) {
                  event.preventDefault();
                  clearSession(workspaceId, active.id);
                }
              }}
              disabled={active.running}
              placeholder={
                active.running ? t("panel.terminalRunning") : ""
              }
              autoComplete="off"
              spellCheck={false}
              className="ml-1 min-w-[8rem] flex-1 bg-transparent font-mono text-code text-slate-200 placeholder:text-slate-500 focus:outline-none focus-visible:shadow-none disabled:opacity-60"
            />
            {active.running ? (
              <button
                type="button"
                onClick={() => stopSession(active.id)}
                className="shrink-0 cursor-pointer rounded border border-line px-1.5 py-0.5 font-mono text-micro text-rose transition-colors duration-150 hover:bg-[var(--surface-hover)]"
              >
                {t("panel.terminalStop")}
              </button>
            ) : null}
          </form>
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 bg-terminal">
          <span className="text-meta text-slate-500">{t("panel.terminalEmpty")}</span>
          <button
            type="button"
            onClick={() => addSession(workspaceId)}
            className="flex cursor-pointer items-center gap-1 rounded-md border border-line px-2 py-1 text-micro text-slate-300 transition-colors duration-150 hover:bg-[var(--surface-hover)]"
          >
            <Plus className="h-3 w-3" />
            {t("panel.terminalNew")}
          </button>
        </div>
      )}
    </section>
  );
}
