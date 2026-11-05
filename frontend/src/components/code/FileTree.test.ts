import { describe, expect, it } from "vitest";

import { buildChangeMaps } from "./FileTree";

describe("buildChangeMaps", () => {
  it("maps file statuses and aggregates parent directories", () => {
    const maps = buildChangeMaps([
      { status: "M", path: "src/app.ts" },
      { status: "??", path: "src/lib/new.ts" },
      { status: "D", path: "src/lib/old.ts" },
    ]);

    expect(maps.files.get("src/app.ts")).toBe("M");
    expect(maps.files.get("src/lib/new.ts")).toBe("??");
    expect(maps.files.get("src/lib/old.ts")).toBe("D");
    expect(maps.dirs.get("src")).toBe("D");
    expect(maps.dirs.get("src/lib")).toBe("D");
  });

  it("prefers conflicts over other statuses", () => {
    const maps = buildChangeMaps([
      { status: "M", path: "src/app.ts" },
      { status: "UU", path: "src/merge.ts" },
    ]);

    expect(maps.dirs.get("src")).toBe("UU");
  });
});
