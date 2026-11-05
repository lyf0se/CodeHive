import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { useLocaleStore } from "@/i18n";

import { SpecGraph, hasSpecContent } from "./SpecGraph";

const spec = {
  goal: "Add login",
  acceptance: [{ behavior: "login works", test: "pytest tests/test_login.py" }],
  constraints: ["no new deps"],
  non_goals: ["SSO"],
  likely_files: {
    create: ["app/login.py"],
    modify: ["app/routes.py"],
    tests: ["tests/test_login.py"],
  },
  review_focus: [{ input_or_condition: "empty password", expected: "reject" }],
};

describe("SpecGraph", () => {
  beforeEach(() => {
    useLocaleStore.setState({ locale: "zh" });
  });

  it("renders goal, acceptance, files, review focus and constraints", () => {
    render(<SpecGraph spec={spec} />);

    expect(screen.getByText("Spec 图")).toBeInTheDocument();
    expect(screen.getByText("1 验收 · 3 文件 · 1 评审点")).toBeInTheDocument();
    expect(screen.getByText("Add login")).toBeInTheDocument();
    expect(screen.getByText("login works")).toBeInTheDocument();
    expect(screen.getByText("pytest tests/test_login.py")).toBeInTheDocument();
    expect(screen.getByText("app/login.py")).toBeInTheDocument();
    expect(screen.getByText("empty password")).toBeInTheDocument();
    expect(screen.getByText(/reject/)).toBeInTheDocument();
    expect(screen.getByText(/no new deps/)).toBeInTheDocument();
    expect(screen.getByText(/SSO/)).toBeInTheDocument();
  });

  it("skips empty sections and detects content", () => {
    expect(hasSpecContent({})).toBe(false);
    expect(hasSpecContent({ acceptance: [{ behavior: "x" }] })).toBe(true);

    render(<SpecGraph spec={{ goal: "Only goal" }} />);

    expect(screen.getByText("Only goal")).toBeInTheDocument();
    expect(screen.queryByText("验收", { exact: true })).not.toBeInTheDocument();
    expect(screen.queryByText("涉及文件", { exact: true })).not.toBeInTheDocument();
  });
});
