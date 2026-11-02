import { beforeEach, describe, expect, it } from "vitest";

import {
  DIFF_COMMENTS_KEY,
  commentsFor,
  useDiffComments,
} from "./diffComments";

const base = {
  workspaceId: "ws-1",
  path: "src/app.py",
  startLine: 2,
  endLine: 2,
  code: "print('hello')",
  language: "python",
  note: "Add a test for this branch",
};

describe("diff comments", () => {
  beforeEach(() => {
    window.localStorage.clear();
    useDiffComments.setState({ comments: [] });
  });

  it("adds a comment, persists it, and filters by workspace/path", () => {
    const added = useDiffComments.getState().addComment(base);

    expect(added.id).toBeTruthy();
    expect(commentsFor(useDiffComments.getState().comments, "ws-1", "src/app.py")).toHaveLength(1);
    expect(commentsFor(useDiffComments.getState().comments, "ws-2", "src/app.py")).toHaveLength(0);
    expect(JSON.parse(window.localStorage.getItem(DIFF_COMMENTS_KEY) ?? "[]")).toHaveLength(1);
  });

  it("removes a comment and persists the empty list", () => {
    const added = useDiffComments.getState().addComment(base);
    useDiffComments.getState().removeComment(added.id);

    expect(useDiffComments.getState().comments).toHaveLength(0);
    expect(JSON.parse(window.localStorage.getItem(DIFF_COMMENTS_KEY) ?? "[]")).toHaveLength(0);
  });
});
