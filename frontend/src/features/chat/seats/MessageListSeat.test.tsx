import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";

import { MessageListSeat } from "./MessageListSeat";
import { createRef } from "react";

describe("MessageListSeat", () => {
  it("把消息透传给 MessageList 并渲染内容；滚动容器 ref 挂到编排层传入的 ref 上", () => {
    useLocaleStore.setState({ locale: "zh" });
    const scrollerRef = createRef<HTMLDivElement>();
    render(
      <MessageListSeat
        scrollerRef={scrollerRef}
        onScroll={() => {}}
        messages={[
          {
            id: "m1",
            role: "assistant",
            content: "重构已完成，行为保持一致。",
          },
        ]}
        storedInteractions={[]}
        interaction={null}
        answer=""
        setAnswer={vi.fn()}
        onResolve={vi.fn()}
        pending={false}
        hideTodosIndex={-1}
        onCitation={vi.fn()}
        onEdit={vi.fn()}
        onRegenerate={vi.fn()}
        onOpenFile={vi.fn()}
        onOpenRun={vi.fn()}
        home={{
          workspaceName: "CodeHive",
          hasIndex: true,
          changesCount: 0,
          suggestions: [],
          onOpenConversation: vi.fn(),
          onSend: vi.fn(),
        }}
      />,
    );

    expect(screen.getByText("重构已完成，行为保持一致。")).toBeInTheDocument();
    expect(scrollerRef.current).not.toBeNull();
    expect(scrollerRef.current!.className).toContain("overflow-y-auto");
  });
});
