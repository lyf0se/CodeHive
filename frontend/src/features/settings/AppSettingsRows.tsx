import { Monitor, Moon, Settings2, Sun } from "lucide-react";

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

/**
 * 应用级设置（对齐 DeepSeek Harness「通用设置」页）：
 * 每行左侧标题 + 说明、右侧控件，行间 0.5px 分隔线，上下留白 16px。
 */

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
        "flex flex-wrap items-center justify-between gap-4 py-4",
        !last && "border-b border-line/50",
      )}
    >
      <div className="min-w-0">
        <div className="text-[14px] leading-[22px] text-slate-200">{title}</div>
        {hint ? <div className="mt-0.5 text-[13px] leading-[20px] text-slate-500">{hint}</div> : null}
      </div>
      <div className="shrink-0">{children}</div>
    </div>
  );
}

/** DSH 同款下拉：描边、右侧 chevron。 */
function Dropdown({
  value,
  onChange,
  options,
  width = "min-w-[9rem]",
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
          "appearance-none rounded-lg border border-line bg-white/[0.04] py-1.5 pl-3 pr-8 text-[13px] text-slate-200 outline-none transition hover:border-line-strong focus:border-accent/50",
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

const THEME_CUBES: { mode: ThemeMode; icon: typeof Sun }[] = [
  { mode: "light", icon: Sun },
  { mode: "dark", icon: Moon },
  { mode: "system", icon: Monitor },
];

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
    <>
      <section className="panel px-5 py-1">
        <div className="flex items-center gap-1.5 py-4">
          <Settings2 className="h-3.5 w-3.5 text-accent" />
          <span className="mono-label">{t("set.appTitle")}</span>
        </div>

        <div className="border-t border-line/50">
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

          {/* 外观：三块方卡（图标在上、文字在下），DSH 同款 */}
          <div className="border-b border-line/50 py-4">
            <div className="text-[14px] leading-[22px] text-slate-200">{t("set.appearance")}</div>
            <div className="mt-2 flex flex-wrap gap-2">
              {THEME_CUBES.map(({ mode, icon: Icon }) => {
                const active = themeMode === mode;
                return (
                  <button
                    key={mode}
                    type="button"
                    onClick={() => setThemeMode(mode)}
                    aria-pressed={active}
                    className={cn(
                      "flex min-w-[8.5rem] flex-1 basis-[160px] flex-col items-center justify-center gap-1 rounded-xl border px-8 py-5 text-[14px] transition",
                      active
                        ? "border-accent/50 bg-accent/[0.08] text-slate-100"
                        : "border-line/70 bg-transparent text-slate-300 hover:border-line-strong hover:bg-white/[0.04]",
                    )}
                  >
                    <Icon className={cn("h-4 w-4", active ? "text-accent" : "text-slate-500")} />
                    {t(`theme.${mode}`)}
                  </button>
                );
              })}
            </div>
          </div>

          <SectionRow title={t("set.typeScale")} hint={t("set.typeScaleHint")}>
            <div className="flex flex-wrap gap-2">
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
                      "rounded-lg border px-3 py-1.5 text-[13px] transition",
                      active
                        ? "border-accent/50 bg-accent/[0.08] text-slate-100"
                        : "border-line/70 bg-transparent text-slate-300 hover:border-line-strong hover:bg-white/[0.04]",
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
                  className="h-1.5 w-40 accent-[var(--color-accent)] disabled:opacity-40"
                />
                <span className="w-12 text-right font-mono text-[13px] text-slate-500">
                  {effectiveCodeFont}px
                </span>
                <label className="flex items-center gap-1.5 text-[13px] text-slate-500">
                  <input
                    type="checkbox"
                    checked={followCodeFont}
                    onChange={(event) =>
                      setCodeFontSize(event.target.checked ? null : effectiveCodeFont)
                    }
                    data-testid="code-font-follow"
                    className="h-3 w-3 accent-[var(--color-accent)]"
                  />
                  {t("set.codeFontFollow")}
                </label>
              </div>
              <div
                data-testid="code-font-preview"
                className="w-[20rem] max-w-full rounded-lg border border-line bg-ink-950/40 px-3 py-2 font-mono text-slate-300"
                style={{ fontSize: `${effectiveCodeFont}px`, lineHeight: 1.68 }}
              >
                <span className="text-accent-soft">const</span> answer ={" "}
                <span className="text-amber">42</span>;
              </div>
            </div>
          </SectionRow>

          <SectionRow title={t("set.fontSize")} hint={t("set.fontSizeHint")}>
            <div className="flex items-center gap-2">
              <Dropdown
                value={String(prefs.chatFontSize)}
                onChange={(value) => prefs.setChatFontSize(Number(value))}
                options={fontOptions}
                width="min-w-[4.5rem]"
              />
              <span className="font-mono text-[13px] text-slate-500">px</span>
            </div>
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
              <span className="text-meta text-slate-500">{t("set.sendShortcutHint")}</span>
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

          <SectionRow title={t("set.showCodeWork")} hint={t("set.showCodeWorkHint")}>
            <button
              type="button"
              role="switch"
              aria-checked={prefs.showCodeWork}
              onClick={() => prefs.setShowCodeWork(!prefs.showCodeWork)}
              className={cn(
                "relative h-[22px] w-[38px] rounded-full border transition",
                prefs.showCodeWork ? "border-accent/60 bg-accent/80" : "border-line bg-white/[0.08]",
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

          <SectionRow title={t("set.shortcuts")} hint={t("set.shortcutsHint")} last>
            <button
              type="button"
              onClick={() => useShortcutsDialog.getState().setOpen(true)}
              className="rounded-lg border border-line bg-white/[0.04] px-3 py-1.5 text-[13px] text-slate-200 transition hover:border-line-strong hover:bg-white/[0.08]"
            >
              {t("set.editShortcuts")}
            </button>
          </SectionRow>
        </div>
      </section>

    </>
  );
}
