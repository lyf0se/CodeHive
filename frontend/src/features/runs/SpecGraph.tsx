import type { ReactNode } from "react";
import { Ban, CheckCircle2, Eye, FileCode2, Target } from "lucide-react";

import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";

export interface RunSpec {
  goal?: string;
  non_goals?: string[];
  acceptance?: Array<{ behavior?: string; test?: string }>;
  constraints?: string[];
  likely_files?: { create?: string[]; modify?: string[]; tests?: string[] };
  review_focus?: Array<{ input_or_condition?: string; expected?: string }>;
}

export function hasSpecContent(spec: RunSpec): boolean {
  return Boolean(
    spec.goal ||
      spec.non_goals?.length ||
      spec.acceptance?.length ||
      spec.constraints?.length ||
      spec.likely_files?.create?.length ||
      spec.likely_files?.modify?.length ||
      spec.likely_files?.tests?.length ||
      spec.review_focus?.length,
  );
}

function SpecNode({
  icon,
  label,
  tone,
  children,
}: {
  icon: ReactNode;
  label: string;
  tone?: string;
  children: ReactNode;
}) {
  return (
    <div className="relative flex gap-3">
      <div
        className={cn(
          "relative z-10 mt-1 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border bg-ink-900",
          tone ?? "border-line text-slate-500",
        )}
      >
        {icon}
      </div>
      <div className="min-w-0 flex-1 rounded-lg border border-line bg-white/[0.02] px-3 py-2">
        <div className="font-mono text-tiny uppercase tracking-[0.1em] text-slate-500">
          {label}
        </div>
        <div className="mt-1.5">{children}</div>
      </div>
    </div>
  );
}

const FILE_TONES = {
  create: "border-mint/25 bg-mint/[0.06] text-mint",
  modify: "border-amber/25 bg-amber/[0.06] text-amber",
  tests: "border-accent/25 bg-accent/[0.06] text-accent-soft",
} as const;

export function SpecGraph({ spec }: { spec: RunSpec }) {
  const { t } = useI18n();
  const files = [
    ...(spec.likely_files?.create ?? []).map((path) => ({
      path,
      kind: "create" as const,
    })),
    ...(spec.likely_files?.modify ?? []).map((path) => ({
      path,
      kind: "modify" as const,
    })),
    ...(spec.likely_files?.tests ?? []).map((path) => ({
      path,
      kind: "tests" as const,
    })),
  ];
  const acceptance = spec.acceptance?.filter((item) => item.behavior || item.test) ?? [];
  const reviewFocus =
    spec.review_focus?.filter((item) => item.input_or_condition || item.expected) ?? [];
  const hasConstraints = Boolean(spec.constraints?.length || spec.non_goals?.length);

  return (
    <section className="panel overflow-hidden">
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
        <FileCode2 className="h-3.5 w-3.5 text-accent" />
        <span className="mono-label">{t("rd.specGraph")}</span>
        <span className="ml-auto font-mono text-tiny text-slate-600">
          {t("rd.specSummary", {
            acceptance: acceptance.length,
            files: files.length,
            focus: reviewFocus.length,
          })}
        </span>
      </div>

      <div className="relative p-4">
        <div className="absolute bottom-6 left-[26px] top-6 w-px bg-line" />
        <div className="space-y-3">
          {spec.goal ? (
            <SpecNode
              icon={<Target className="h-3 w-3" />}
              label={t("rd.specGoal")}
              tone="border-accent/40 text-accent"
            >
              <p className="text-meta leading-relaxed text-slate-200">{spec.goal}</p>
            </SpecNode>
          ) : null}

          {acceptance.length ? (
            <SpecNode
              icon={<CheckCircle2 className="h-3 w-3" />}
              label={t("rd.specAcceptance")}
              tone="border-mint/35 text-mint"
            >
              <ul className="space-y-1.5">
                {acceptance.map((item, index) => (
                  <li key={index} className="flex gap-2 text-micro leading-relaxed">
                    <CheckCircle2 className="mt-0.5 h-3 w-3 shrink-0 text-mint/70" />
                    <div className="min-w-0">
                      {item.behavior ? (
                        <div className="text-slate-300">{item.behavior}</div>
                      ) : null}
                      {item.test ? (
                        <div className="font-mono text-tiny text-slate-600">
                          {item.test}
                        </div>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
            </SpecNode>
          ) : null}

          {files.length ? (
            <SpecNode
              icon={<FileCode2 className="h-3 w-3" />}
              label={t("rd.specFiles")}
              tone="border-amber/35 text-amber"
            >
              <div className="flex flex-wrap gap-1.5">
                {files.map((file) => (
                  <span
                    key={`${file.kind}-${file.path}`}
                    className={cn(
                      "inline-flex max-w-full items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-tiny",
                      FILE_TONES[file.kind],
                    )}
                  >
                    <span className="uppercase tracking-wide opacity-70">
                      {t(`rd.specFile.${file.kind}`)}
                    </span>
                    <span className="truncate">{file.path}</span>
                  </span>
                ))}
              </div>
            </SpecNode>
          ) : null}

          {reviewFocus.length ? (
            <SpecNode
              icon={<Eye className="h-3 w-3" />}
              label={t("rd.specReviewFocus")}
              tone="border-accent-soft/35 text-accent-soft"
            >
              <div className="space-y-1.5">
                {reviewFocus.map((item, index) => (
                  <div key={index} className="text-micro leading-relaxed">
                    <span className="text-slate-300">
                      {item.input_or_condition ?? ""}
                    </span>
                    {item.expected ? (
                      <span className="text-slate-600"> → {item.expected}</span>
                    ) : null}
                  </div>
                ))}
              </div>
            </SpecNode>
          ) : null}

          {hasConstraints ? (
            <SpecNode
              icon={<Ban className="h-3 w-3" />}
              label={t("rd.specConstraints")}
              tone="border-line text-slate-500"
            >
              <div className="grid gap-2 sm:grid-cols-2">
                {spec.non_goals?.length ? (
                  <div>
                    <div className="font-mono text-tiny text-slate-600">
                      {t("rd.specNonGoals")}
                    </div>
                    <ul className="mt-1 space-y-0.5 text-micro leading-relaxed text-slate-400">
                      {spec.non_goals.map((item, index) => (
                        <li key={`non-goal-${index}`}>· {item}</li>
                      ))}
                    </ul>
                  </div>
                ) : null}
                {spec.constraints?.length ? (
                  <div>
                    <div className="font-mono text-tiny text-slate-600">
                      {t("rd.specConstraintsList")}
                    </div>
                    <ul className="mt-1 space-y-0.5 text-micro leading-relaxed text-slate-400">
                      {spec.constraints.map((item, index) => (
                        <li key={`constraint-${index}`}>· {item}</li>
                      ))}
                    </ul>
                  </div>
                ) : null}
              </div>
            </SpecNode>
          ) : null}
        </div>
      </div>
    </section>
  );
}
