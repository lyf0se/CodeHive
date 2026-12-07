import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ExtensionSlots } from "./ExtensionSlots";

describe("ExtensionSlots", () => {
  it("当槽位为空时不渲染任何 DOM", () => {
    const { container } = render(<ExtensionSlots area="status" slots={{}} />);
    expect(container.firstChild).toBeNull();
  });

  it("支持渲染 status / widget / footer 三种声明式槽位", () => {
    render(
      <>
        <ExtensionSlots
          area="status"
          slots={{
            lint: {
              id: "lint",
              area: "status",
              title: "Ruff",
              text: "0 errors",
              tone: "success",
              badge: "OK",
            },
          }}
        />
        <ExtensionSlots
          area="widget"
          slots={{
            idx: {
              id: "idx",
              area: "widget",
              title: "代码索引",
              text: "正在分析 AST",
              tone: "info",
              badge: "Step 2",
              progress: 0.5,
              items: [{ label: "文件数", value: "120" }],
            },
          }}
        />
        <ExtensionSlots
          area="footer"
          slots={{
            quota: {
              id: "quota",
              area: "footer",
              title: "配额",
              text: "余量充足",
              tone: "neutral",
            },
          }}
        />
      </>,
    );

    expect(screen.getByTestId("extension-slots-status")).toBeInTheDocument();
    expect(screen.getByText("Ruff")).toBeInTheDocument();
    expect(screen.getByText("0 errors")).toBeInTheDocument();

    expect(screen.getByTestId("extension-slots-widget")).toBeInTheDocument();
    expect(screen.getByText("50%")).toBeInTheDocument();
    expect(screen.getByText("120")).toBeInTheDocument();

    expect(screen.getByTestId("extension-slots-footer")).toBeInTheDocument();
    expect(screen.getByText("余量充足")).toBeInTheDocument();
  });
});
