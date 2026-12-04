import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";

function jsonResponse(payload: unknown): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

/**
 * 不 mock api 层，直接断言 fetch 的 URL / method / body。
 *
 * 后端 chat router 前缀是 `/workspaces/{workspace_id}`，这里锁死真实路径，
 * 防止再次误写成 `/chat/conversations/...` 却因组件测试 mock 掉 api 而漏检。
 */
describe("会话树 API 路径契约", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("GET 会话树命中 /api/workspaces/{workspace_id}/conversations/{id}/tree", async () => {
    const payload = { active_entry_id: null, nodes: [] };
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(payload));
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      api.getConversationTree("ws-1", "conv-1"),
    ).resolves.toEqual(payload);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/workspaces/ws-1/conversations/conv-1/tree");
    expect(init?.method).toBeUndefined();
  });

  it("POST 分支切换命中 /branch 且载荷为 entry_id + summary", async () => {
    const payload = {
      conversation_id: "conv-1",
      entry_id: "entry-2",
      summary_added: true,
    };
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(payload));
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      api.switchConversationBranch("ws-1", "conv-1", "entry-2", true),
    ).resolves.toEqual(payload);

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe(
      "/api/workspaces/ws-1/conversations/conv-1/branch",
    );
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({
      entry_id: "entry-2",
      summary: true,
    });
  });
});
