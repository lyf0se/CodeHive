import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, Plus, Trash2, X } from "lucide-react";

import { PaneHeaderButton } from "@/components/ui/PaneHeader";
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
  stderr: "text-rose-300",
  error: "text-rose-400",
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
  const [menuOpen, setMenuOpen] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const aborts = useRef(new Map<string, AbortController>());

  const workspace = useConsoleStore((store) => store.byWorkspace[workspaceId]);
  const ensureSession = useConsoleStore((store) => store.ensureSession);
  const addSession = useConsoleStore((store) => store.addSession);

  // Ctrl+` ：新建一个终端会话（快捷键由注册表派发到这里）。
  useEffect(() => {
    const handler = (event: Event) => {
      if ((event as CustomEvent<string>).detail !== "newTerminal") return;
      if (workspaceId) addSession(workspaceId);
    };
    window.addEventListener("codehive:command", handler);
    return () => window.removeEventListener("codehive:command", handler);
  }, [workspaceId, addSession]);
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
    if (!menuOpen) return;
    const close = () => setMenuOpen(false);
    window.addEventListener("click", close);
    return () => window.removeEventListener("click", close);
  }, [menuOpen]);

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
      className="flex min-h-0 shrink-0 flex-col overflow-hidden rounded-xl border border-line bg-ink-950 shadow-[inset_0_1px_0_0_var(--surface-highlight)]"
      style={{ height }}
    >
      <div className="flex h-9 shrink-0 items-center gap-2 border-b border-line bg-ink-900/60 px-2.5">
        <span className="h-1.5 w-1.5 rounded-full bg-mint/80" />
        <span className="text-meta font-semibold tracking-wide text-slate-200">
          {t("panel.terminal")}
        </span>
        <div className="flex-1" />
        {active ? (
          <PaneHeaderButton
            label={t("panel.terminalClear")}
            onClick={() => clearSession(workspaceId, active.id)}
          >
            <Trash2 className="h-3 w-3" />
          </PaneHeaderButton>
        ) : null}
        <PaneHeaderButton label={t("common.close")} onClick={onClose}>
          <X className="h-3 w-3" />
        </PaneHeaderButton>
      </div>

      <div className="relative flex h-8 shrink-0 items-center gap-1 border-b border-line px-2">
        {sessions.map((session) => {
          const isActive = session.id === activeId;
          return (
            <div
              key={session.id}
              className={cn(
                "flex h-6 items-center gap-1 rounded border px-1.5 text-micro transition",
                isActive
                  ? "border-line bg-white/[0.04] text-slate-200"
                  : "border-transparent text-slate-500 hover:text-slate-300",
              )}
            >
              <button
                type="button"
                onClick={() => setActive(workspaceId, session.id)}
                className="max-w-[120px] truncate"
              >
                {t("panel.terminalLocal")}
              </button>
              <button
                type="button"
                aria-label={t("panel.terminalClose")}
                title={t("panel.terminalClose")}
                onClick={() => close(session.id)}
                className="rounded p-0.5 text-slate-600 transition hover:text-slate-300"
              >
                <X className="h-2.5 w-2.5" />
              </button>
            </div>
          );
        })}
        <button
          type="button"
          aria-label={t("panel.terminalNew")}
          title={t("panel.terminalNew")}
          onClick={() => addSession(workspaceId)}
          className="rounded p-1 text-slate-600 transition hover:text-slate-300"
        >
          <Plus className="h-3 w-3" />
        </button>
        <div className="relative">
          <button
            type="button"
            aria-label={t("panel.terminalActions")}
            title={t("panel.terminalActions")}
            onClick={(event) => {
              event.stopPropagation();
              setMenuOpen((value) => !value);
            }}
            className="rounded p-1 text-slate-600 transition hover:text-slate-300"
          >
            <ChevronDown className="h-3 w-3" />
          </button>
          {menuOpen ? (
            <div
              className="absolute left-0 top-6 z-20 w-40 rounded-lg border border-line bg-ink-900 p-1 shadow-xl"
              onClick={(event) => event.stopPropagation()}
            >
              <button
                type="button"
                onClick={() => {
                  addSession(workspaceId);
                  setMenuOpen(false);
                }}
                className="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left text-micro text-slate-300 hover:bg-white/[0.05]"
              >
                <Plus className="h-3 w-3" />
                {t("panel.terminalNew")}
              </button>
              {active ? (
                <button
                  type="button"
                  onClick={() => {
                    clearSession(workspaceId, active.id);
                    setMenuOpen(false);
                  }}
                  className="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left text-micro text-slate-300 hover:bg-white/[0.05]"
                >
                  <Trash2 className="h-3 w-3" />
                  {t("panel.terminalClear")}
                </button>
              ) : null}
              <button
                type="button"
                onClick={() => {
                  setMenuOpen(false);
                  onClose();
                }}
                className="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left text-micro text-slate-300 hover:bg-white/[0.05]"
              >
                <X className="h-3 w-3" />
                {t("common.close")}
              </button>
            </div>
          ) : null}
        </div>
      </div>

      {active ? (
        <div
          ref={scrollRef}
          data-testid="console-output"
          onClick={() => inputRef.current?.focus()}
          className="min-h-0 flex-1 cursor-text overflow-auto bg-terminal px-3 py-2 font-mono text-micro leading-[1.7]"
        >
          {active.shell ? (
            <div className="whitespace-pre-wrap text-slate-400">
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
                  <span className="text-slate-400">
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
              className="max-w-full shrink-0 whitespace-pre-wrap break-all text-slate-300"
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
              className="ml-1 min-w-[8rem] flex-1 bg-transparent font-mono text-micro text-slate-200 placeholder:text-slate-600 focus:outline-none disabled:opacity-60"
            />
            {active.running ? (
              <button
                type="button"
                onClick={() => stopSession(active.id)}
                className="shrink-0 rounded border border-line px-1.5 py-0.5 font-mono text-tiny text-rose-300 transition hover:bg-white/[0.04]"
              >
                {t("panel.terminalStop")}
              </button>
            ) : null}
          </form>
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 bg-terminal">
          <span className="text-meta text-slate-600">{t("panel.terminalEmpty")}</span>
          <button
            type="button"
            onClick={() => addSession(workspaceId)}
            className="flex items-center gap-1 rounded border border-line px-2 py-1 text-micro text-slate-300 transition hover:bg-white/[0.04]"
          >
            <Plus className="h-3 w-3" />
            {t("panel.terminalNew")}
          </button>
        </div>
      )}
    </section>
  );
}
