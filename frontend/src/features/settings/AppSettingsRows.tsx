import { Settings2 } from "lucide-react";

import { useI18n } from "@/i18n";
import { useUiPrefs } from "@/store/uiPrefs";
import { cn } from "@/lib/utils";

/**
 * 应用级设置行（对照 DeepSeek Harness「通用设置」页移植）：
 * 左侧标题 + 说明，右侧控件，行间用分隔线。
 */

function Row({
  title,
  hint,
  children,
}: {
  title: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 py-3">
      <div className="min-w-0">
        <div className="text-ui text-slate-200">{title}</div>
        {hint ? <div className="mt-0.5 text-micro leading-relaxed text-slate-500">{hint}</div> : null}
      </div>
      <div className="shrink-0">{children}</div>
    </div>
  );
}

function Select({
  value,
  onChange,
  options,
}: {
  value: string;
  onChange: (value: string) => void;
  options: { value: string; label: string }[];
}) {
  return (
    <select
      value={value}
      onChange={(event) => onChange(event.target.value)}
      className="min-w-[9rem] rounded-lg border border-line bg-ink-900 px-2.5 py-1.5 text-meta text-slate-200 outline-none transition hover:border-line-strong focus:border-accent/40"
    >
      {options.map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </select>
  );
}

export function AppSettingsRows() {
  const { t } = useI18n();
  const prefs = useUiPrefs();

  return (
    <section className="panel px-4 py-1">
      <div className="flex items-center gap-1.5 py-3">
        <Settings2 className="h-3.5 w-3.5 text-accent" />
        <span className="mono-label">{t("set.appTitle")}</span>
      </div>

      <div className="divide-y divide-line/70 border-t border-line/70">
        <Row title={t("set.permission")} hint={t("set.permissionHint")}>
          <Select
            value={prefs.approvalMode}
            onChange={(value) => prefs.setApprovalMode(value as "ask" | "auto" | "full")}
            options={[
              { value: "ask", label: t("set.permissionAsk") },
              { value: "auto", label: t("set.permissionAuto") },
              { value: "full", label: t("set.permissionFull") },
            ]}
          />
        </Row>

        <Row title={t("set.workSteps")} hint={t("set.workStepsHint")}>
          <Select
            value={prefs.workSteps}
            onChange={(value) => prefs.setWorkSteps(value as "concise" | "standard" | "detailed")}
            options={[
              { value: "concise", label: t("set.workStepsConcise") },
              { value: "standard", label: t("set.workStepsStandard") },
              { value: "detailed", label: t("set.workStepsDetailed") },
            ]}
          />
        </Row>

        <Row title={t("set.collapseTiming")} hint={t("set.collapseTimingHint")}>
          <Select
            value={prefs.collapseTiming}
            onChange={(value) => prefs.setCollapseTiming(value as "afterAnswer" | "manual")}
            options={[
              { value: "afterAnswer", label: t("set.collapseAfterAnswer") },
              { value: "manual", label: t("set.collapseManual") },
            ]}
          />
        </Row>

        <Row title={t("set.showCodeWork")} hint={t("set.showCodeWorkHint")}>
          <button
            type="button"
            role="switch"
            aria-checked={prefs.showCodeWork}
            onClick={() => prefs.setShowCodeWork(!prefs.showCodeWork)}
            className={cn(
              "relative h-5 w-9 rounded-full border transition",
              prefs.showCodeWork
                ? "border-accent/60 bg-accent/70"
                : "border-line bg-white/[0.06]",
            )}
          >
            <span
              className={cn(
                "absolute top-0.5 h-3.5 w-3.5 rounded-full bg-white transition",
                prefs.showCodeWork ? "left-[1.15rem]" : "left-0.5",
              )}
            />
          </button>
        </Row>
      </div>
    </section>
  );
}
