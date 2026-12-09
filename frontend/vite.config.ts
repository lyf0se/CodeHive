import { fileURLToPath, URL } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const backendTarget =
  process.env.VITE_BACKEND_URL || `http://127.0.0.1:${process.env.BACKEND_PORT || "8000"}`;

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: backendTarget,
        changeOrigin: true,
      },
    },
    // 编辑器/工具链的"原子写入"会先建 `.<name>.tmpdir/<name>.tmp` 再改名。
    // Windows 上 watcher 抢到锁文件会抛 EBUSY 并直接杀掉 dev server，
    // 这里把这类临时产物排除在监听范围外。
    watch: {
      ignored: [
        "**/.*.tmpdir/**",
        "**/*.tmpdir/**",
        "**/.*.tmp",
        "**/*.swp",
        "**/*~",
      ],
    },
  },
  build: {
    target: "es2022",
    chunkSizeWarningLimit: 1600,
    // Monaco, Recharts and React Flow are imported only by lazily-loaded
    // pages, so Rollup keeps them in those async chunks. Splitting them into
    // shared vendor chunks made Vite preload 4 MB from the entry HTML.
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    restoreMocks: true,
  },
});
