import { Check, Cpu, Keyboard, Monitor, Moon, Palette, Sun, Terminal } from "lucide-react";

import { APPROVAL_MODES, useApprovalMode } from "@/store/approvalMode";
import { useShortcutsDialog } from "@/store/shortcutsDialog";
import { useI18n, useLocaleStore } from "@/i18n";
import { SEND_BEHAVIORS, useSendBehavior } from "@/store/sendBehavior";
import {
  CHAT_FONT_MAX,
  CHAT_FONT_MIN,
  type TerminalShellMode,
  useUiPrefs,
} from "@/store/uiPrefs";
import { useThemeStore, type ThemeMode } from "@/store/theme";
import {
  CODE_FONT_MAX,
  CODE_FONT_MIN,
  TYPE_SCALES,
  presetCodeFont,
  useTypeScaleStore,
} from "@/store/typeScale";
import { cn } from "@/lib/utils";

/** 通用设置单行布局：左侧标题与说明，右侧紧凑控件。 */
function SectionRow({
  title,
  hint,
  children,
  last,
}: {
  title: string;
  hint?: string;
  children: React.ReactNode;
  last?: boolean;
}) {
  return (
    <div
      className={cn(
        "flex flex-wrap items-center justify-between gap-4 py-3.5",
        !last && "border-b border-line/60",
      )}
    >
      <div className="min-w-0 flex-1">
        <div className="text-[13.5px] font-medium leading-[20px] text-slate-100">{title}</div>
        {hint ? <div className="mt-0.5 text-[12px] leading-[18px] text-slate-400">{hint}</div> : null}
      </div>
      <div className="shrink-0">{children}</div>
    </div>
  );
}

/** 统一精致下拉控件。 */
function Dropdown({
  value,
  onChange,
  options,
  width = "min-w-[9.5rem]",
  ariaLabel,
  testId,
}: {
  value: string;
  onChange: (value: string) => void;
  options: { value: string; label: string }[];
  width?: string;
  ariaLabel?: string;
  testId?: string;
}) {
  return (
    <div className="relative">
      <select
        value={value}
        aria-label={ariaLabel}
        data-testid={testId}
        onChange={(event) => onChange(event.target.value)}
        className={cn(
          "h-8.5 cursor-pointer appearance-none rounded-lg border border-line bg-ink-950/75 pl-3 pr-8 text-[12.5px] text-slate-200 outline-none transition hover:border-line-strong focus:border-accent/55",
          width,
        )}
      >
        {options.map((option) => (
          <option key={option.value} value={option.value} className="bg-ink-850">
            {option.label}
          </option>
        ))}
      </select>
      <svg
        viewBox="0 0 12 12"
        aria-hidden
        className="pointer-events-none absolute right-2.5 top-1/2 h-2.5 w-2.5 -translate-y-1/2 text-slate-500"
      >
        <path d="M2 4.5 6 8.5 10 4.5" fill="none" stroke="currentColor" strokeWidth="1.4" />
      </svg>
    </div>
  );
}

/** 迷你 IDE 主题预览示意图，让主题切换所见即所得。 */
function ThemePreviewArtwork({ mode }: { mode: ThemeMode }) {
  if (mode === "light") {
    return (
      <div className="h-14 w-full overflow-hidden rounded-lg border border-slate-200 bg-white p-1.5 shadow-xs">
        <div className="flex h-full gap-1">
          <div className="w-4 rounded bg-slate-100 p-0.5 space-y-0.5">
            <div className="h-1 w-2.5 rounded-full bg-sky-500/70" />
            <div className="h-1 w-2 rounded-full bg-slate-300" />
            <div className="h-1 w-2.5 rounded-full bg-slate-300" />
          </div>
          <div className="flex-1 rounded bg-slate-50 p-1 space-y-1">
            <div className="h-1 w-10 rounded-full bg-slate-400" />
            <div className="h-1 w-7 rounded-full bg-sky-500/70" />
            <div className="h-1 w-12 rounded-full bg-slate-300" />
          </div>
        </div>
      </div>
    );
  }
  if (mode === "dark") {
    return (
      <div className="h-14 w-full overflow-hidden rounded-lg border border-slate-800 bg-[#090c12] p-1.5">
        <div className="flex h-full gap-1">
          <div className="w-4 rounded bg-[#0e121a] p-0.5 space-y-0.5">
            <div className="h-1 w-2.5 rounded-full bg-sky-400/80" />
            <div className="h-1 w-2 rounded-full bg-slate-700" />
            <div className="h-1 w-2.5 rounded-full bg-slate-700" />
          </div>
          <div className="flex-1 rounded bg-[#131823] p-1 space-y-1">
            <div className="h-1 w-10 rounded-full bg-slate-500" />
            <div className="h-1 w-7 rounded-full bg-sky-400/80" />
            <div className="h-1 w-12 rounded-full bg-slate-700" />
          </div>
        </div>
      </div>
    );
  }
  return (
    <div className="relative h-14 w-full overflow-hidden rounded-lg border border-line bg-[#090c12]">
      <div className="grid h-full grid-cols-2">
        <div className="bg-white p-1.5 space-y-1">
          <div className="h-1 w-6 rounded-full bg-slate-400" />
          <div className="h-1 w-4 rounded-full bg-sky-500/80" />
          <div className="h-1 w-5 rounded-full bg-slate-300" />
        </div>
        <div className="bg-[#090c12] p-1.5 space-y-1">
          <div className="h-1 w-6 rounded-full bg-slate-500" />
          <div className="h-1 w-4 rounded-full bg-sky-400/80" />
          <div className="h-1 w-5 rounded-full bg-slate-700" />
        </div>
      </div>
    </div>
  );
}

const THEME_CUBES: { mode: ThemeMode; icon: typeof Sun }[] = [
  { mode: "light", icon: Sun },
  { mode: "dark", icon: Moon },
  { mode: "system", icon: Monitor },
];

/** 通用设置页：拆分为外观排版、智能体协作、研发环境 3 张清晰分组卡片。 */
export function AppSettingsRows() {
  const { t, locale } = useI18n();
  const setLocale = useLocaleStore((state) => state.setLocale);
  const themeMode = useThemeStore((state) => state.mode);
  const setThemeMode = useThemeStore((state) => state.setMode);
  const prefs = useUiPrefs();
  const approvalMode = useApprovalMode((state) => state.mode);
  const setApprovalMode = useApprovalMode((state) => state.setMode);
  const sendBehavior = useSendBehavior((state) => state.behavior);
  const setSendBehavior = useSendBehavior((state) => state.setBehavior);
  const typeScale = useTypeScaleStore((state) => state.scale);
  const setTypeScale = useTypeScaleStore((state) => state.setScale);
  const codeFontSize = useTypeScaleStore((state) => state.codeFontSize);
  const setCodeFontSize = useTypeScaleStore((state) => state.setCodeFontSize);
  const followCodeFont = codeFontSize === null;
  const effectiveCodeFont = codeFontSize ?? presetCodeFont(typeScale);

  const fontOptions = [];
  for (let size = CHAT_FONT_MIN; size <= CHAT_FONT_MAX; size += 1) {
    fontOptions.push({ value: String(size), label: String(size) });
  }

  return (
    <div className="space-y-4">
      {/* 卡片 1：外观与排版 */}
      <section className="panel px-5 py-1">
        <div className="flex items-center gap-2 py-3.5">
          <span className="flex h-6 w-6 items-center justify-center rounded-md border border-accent/25 bg-accent/10 text-accent">
            <Palette className="h-3.5 w-3.5" />
          </span>
          <span className="mono-label">{t("set.appearance")} · 排版</span>
        </div>

        <div className="border-t border-line/60">
          <div className="border-b border-line/60 py-4">
            <div className="text-[13.5px] font-medium text-slate-100">{t("set.appearance")}</div>
            <div className="mt-2.5 grid gap-2.5 sm:grid-cols-3">
              {THEME_CUBES.map(({ mode, icon: Icon }) => {
                const active = themeMode === mode;
                return (
                  <button
                    key={mode}
                    type="button"
                    onClick={() => setThemeMode(mode)}
                    aria-pressed={active}
                    className={cn(
                      "group relative flex cursor-pointer flex-col gap-2.5 rounded-xl border p-3 text-left transition",
                      active
                        ? "border-accent/55 bg-accent/[0.08] shadow-[inset_0_1px_0_0_var(--surface-highlight)]"
                        : "border-line bg-ink-950/35 hover:border-line-strong hover:bg-white/[0.03]",
                    )}
                  >
                    <ThemePreviewArtwork mode={mode} />
                    <div className="flex items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1.5 text-[12.5px] font-medium text-slate-200">
                        <Icon className={cn("h-3.5 w-3.5", active ? "text-accent" : "text-slate-400")} />
                        {t(`theme.${mode}`)}
                      </span>
                      {active ? (
                        <span className="flex h-4 w-4 items-center justify-center rounded-full bg-accent text-ink-950">
                          <Check className="h-2.5 w-2.5" />
                        </span>
                      ) : null}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>

          <SectionRow title={t("set.typeScale")} hint={t("set.typeScaleHint")}>
            <div className="inline-flex rounded-xl border border-line bg-ink-950/60 p-0.5">
              {TYPE_SCALES.map((option) => {
                const active = typeScale === option.value;
                return (
                  <button
                    key={option.value}
                    type="button"
                    onClick={() => setTypeScale(option.value)}
                    aria-pressed={active}
                    data-testid={`type-scale-option-${option.value}`}
                    className={cn(
                      "cursor-pointer rounded-lg px-3 py-1 text-[12.5px] font-medium transition",
                      active
                        ? "bg-accent/18 text-accent-soft shadow-xs"
                        : "text-slate-400 hover:text-slate-200",
                    )}
                  >
                    {t(option.labelKey)}
                  </button>
                );
              })}
            </div>
          </SectionRow>

          <SectionRow title={t("set.codeFont")} hint={t("set.codeFontHint")}>
            <div className="flex flex-col items-end gap-2">
              <div className="flex flex-wrap items-center justify-end gap-3">
                <input
                  type="range"
                  min={CODE_FONT_MIN}
                  max={CODE_FONT_MAX}
                  step={0.5}
                  value={effectiveCodeFont}
                  onChange={(event) => setCodeFontSize(Number(event.target.value))}
                  disabled={followCodeFont}
                  aria-label={t("set.codeFont")}
                  data-testid="code-font-slider"
                  className="h-1.5 w-40 cursor-pointer accent-[var(--color-accent)] disabled:cursor-not-allowed disabled:opacity-40"
                />
                <span className="w-12 text-right font-mono text-[12.5px] text-slate-300">
                  {effectiveCodeFont}px
                </span>
                <label className="flex cursor-pointer items-center gap-1.5 text-[12.5px] text-slate-400">
                  <input
                    type="checkbox"
                    checked={followCodeFont}
                    onChange={(event) =>
                      setCodeFontSize(event.target.checked ? null : effectiveCodeFont)
                    }
                    data-testid="code-font-follow"
                    className="h-3.5 w-3.5 accent-[var(--color-accent)]"
                  />
                  {t("set.codeFontFollow")}
                </label>
              </div>
              <div
                data-testid="code-font-preview"
                className="w-[21rem] max-w-full rounded-xl border border-line bg-terminal px-3.5 py-2.5 font-mono text-slate-300 shadow-[inset_0_1px_0_0_var(--surface-highlight)]"
                style={{ fontSize: `${effectiveCodeFont}px`, lineHeight: 1.68 }}
              >
                <span className="text-slate-600 select-none mr-3">1</span>
                <span className="text-accent-soft">const</span> answer ={" "}
                <span className="text-amber">42</span>;
              </div>
            </div>
          </SectionRow>

          <SectionRow title={t("set.fontSize")} hint={t("set.fontSizeHint")} last>
            <div className="flex items-center gap-2">
              <Dropdown
                value={String(prefs.chatFontSize)}
                onChange={(value) => prefs.setChatFontSize(Number(value))}
                options={fontOptions}
                width="min-w-[4.5rem]"
              />
              <span className="font-mono text-[12.5px] text-slate-500">px</span>
            </div>
          </SectionRow>
        </div>
      </section>

      {/* 卡片 2：智能体协作与展示 */}
      <section className="panel px-5 py-1">
        <div className="flex items-center gap-2 py-3.5">
          <span className="flex h-6 w-6 items-center justify-center rounded-md border border-accent/25 bg-accent/10 text-accent">
            <Cpu className="h-3.5 w-3.5" />
          </span>
          <span className="mono-label">智能体协作与输出偏好</span>
        </div>

        <div className="border-t border-line/60">
          <SectionRow title={t("set.permission")} hint={t("set.permissionHint")}>
            <Dropdown
              value={approvalMode}
              onChange={(value) => setApprovalMode(value as "ask" | "auto" | "full")}
              options={APPROVAL_MODES.map((item) => ({
                value: item.value,
                label: t(item.labelKey),
              }))}
            />
          </SectionRow>

          <SectionRow title={t("set.sendBehavior")} hint={t("set.sendBehaviorHint")}>
            <div className="flex flex-col items-end gap-1">
              <Dropdown
                value={sendBehavior}
                onChange={(value) => setSendBehavior(value as "queue" | "interject")}
                options={SEND_BEHAVIORS.map((item) => ({
                  value: item.value,
                  label: t(item.labelKey),
                }))}
              />
              <span className="text-micro text-slate-500">{t("set.sendShortcutHint")}</span>
            </div>
          </SectionRow>

          <SectionRow title={t("set.workSteps")} hint={t("set.workStepsHint")}>
            <Dropdown
              value={prefs.workSteps}
              onChange={(value) => prefs.setWorkSteps(value as "concise" | "standard" | "detailed")}
              options={[
                { value: "concise", label: t("set.workStepsConcise") },
                { value: "standard", label: t("set.workStepsStandard") },
                { value: "detailed", label: t("set.workStepsDetailed") },
              ]}
            />
          </SectionRow>

          <SectionRow title={t("set.collapseTiming")} hint={t("set.collapseTimingHint")}>
            <Dropdown
              value={prefs.collapseTiming}
              onChange={(value) => prefs.setCollapseTiming(value as "afterAnswer" | "manual")}
              options={[
                { value: "afterAnswer", label: t("set.collapseAfterAnswer") },
                { value: "manual", label: t("set.collapseManual") },
              ]}
            />
          </SectionRow>

          <SectionRow title={t("set.showCodeWork")} hint={t("set.showCodeWorkHint")} last>
            <button
              type="button"
              role="switch"
              aria-checked={prefs.showCodeWork}
              onClick={() => prefs.setShowCodeWork(!prefs.showCodeWork)}
              className={cn(
                "relative h-[22px] w-[38px] cursor-pointer rounded-full border transition",
                prefs.showCodeWork ? "border-accent/60 bg-accent/85" : "border-line bg-white/[0.08]",
              )}
            >
              <span
                className={cn(
                  "absolute top-[2px] h-4 w-4 rounded-full bg-white shadow transition",
                  prefs.showCodeWork ? "left-[18px]" : "left-[2px]",
                )}
              />
            </button>
          </SectionRow>
        </div>
      </section>

      {/* 卡片 3：研发环境与快捷键 */}
      <section className="panel px-5 py-1">
        <div className="flex items-center gap-2 py-3.5">
          <span className="flex h-6 w-6 items-center justify-center rounded-md border border-accent/25 bg-accent/10 text-accent">
            <Terminal className="h-3.5 w-3.5" />
          </span>
          <span className="mono-label">{t("set.appTitle")}</span>
        </div>

        <div className="border-t border-line/60">
          <SectionRow title={t("set.terminalShell")} hint={t("set.terminalShellHint")}>
            <Dropdown
              value={prefs.terminalShell}
              ariaLabel={t("set.terminalShell")}
              testId="terminal-shell-select"
              onChange={(value) => prefs.setTerminalShell(value as TerminalShellMode)}
              options={[
                { value: "powershell", label: t("set.shellPowershell") },
                { value: "pwsh", label: t("set.shellPwsh") },
                { value: "bash", label: t("set.shellBash") },
                { value: "git_bash", label: t("set.shellGitBash") },
                { value: "cmd", label: t("set.shellCmd") },
              ]}
            />
          </SectionRow>

          <SectionRow title={t("set.language")}>
            <Dropdown
              value={locale}
              onChange={(value) => setLocale(value === "en" ? "en" : "zh")}
              options={[
                { value: "zh", label: "中文" },
                { value: "en", label: "English" },
              ]}
            />
          </SectionRow>

          <SectionRow title={t("set.shortcuts")} hint={t("set.shortcutsHint")} last>
            <button
              type="button"
              onClick={() => useShortcutsDialog.getState().setOpen(true)}
              className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-line bg-white/[0.04] px-3 py-1.5 text-[12.5px] font-medium text-slate-200 transition hover:border-accent/40 hover:bg-accent/[0.08] hover:text-accent-soft"
            >
              <Keyboard className="h-3.5 w-3.5" />
              {t("set.editShortcuts")}
            </button>
          </SectionRow>
        </div>
      </section>
    </div>
  );
}
