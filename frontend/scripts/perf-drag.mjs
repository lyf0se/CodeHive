// 性能基准脚本：在真实 Chromium 里测量拖拽分隔条与主题切换的开销。
// 用法：node scripts/perf-drag.mjs <标签> [目标 URL]
// 输出 .perf/drag-<标签>.json，供优化前后对比。
//
// 指标说明：
//   handlerMs   —— 每次 pointermove 处理函数的同步耗时（含 React 渲染 + localStorage + resize 派发）
//   lsWrites    —— 拖拽期间 localStorage.setItem 被调用的次数（每步一次 = 每次都落盘）
//   resizeEvts  —— 拖拽期间 window "resize" 事件被派发的次数（Monaco automaticLayout 的触发源）
//   longTasks   —— 拖拽期间超过 50ms 的主线程长任务数
//   frameMaxMs  —— 拖拽期间最长帧间隔
import { chromium } from "playwright";
import { mkdirSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const tag = process.argv[2] ?? "run";
const url = process.argv[3] ?? process.env.PERF_URL ?? "http://127.0.0.1:5173/";
const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");

const browser = await chromium.launch({
  headless: true,
  args: ["--enable-gpu", "--ignore-gpu-blocklist"],
});
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });

await page.addInitScript(() => {
  window.__frames = [];
  let last = performance.now();
  const loop = (now) => {
    window.__frames.push(now - last);
    last = now;
    requestAnimationFrame(loop);
  };
  requestAnimationFrame(loop);

  // 计数器：localStorage 写入、resize 事件、长任务
  window.__perf = { lsWrites: 0, resizeEvts: 0, longTasks: 0, longTaskMs: 0 };
  const origSet = Storage.prototype.setItem;
  Storage.prototype.setItem = function (...args) {
    window.__perf.lsWrites++;
    return origSet.apply(this, args);
  };
  window.addEventListener("resize", () => { window.__perf.resizeEvts++; }, true);
  try {
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        window.__perf.longTasks++;
        window.__perf.longTaskMs += entry.duration;
      }
    }).observe({ entryTypes: ["longtask"] });
  } catch { /* 不支持 longtask 就不统计 */ }
});

await page.goto(url, { waitUntil: "networkidle" });
await page.waitForSelector('[aria-label="调整左右栏宽度"]', { timeout: 30000 });
await page.waitForTimeout(2000);

// 展开文件树并打开一个代码文件，让 Monaco 进入主区 —— 拖拽时最重的场景。
const opened = await page.evaluate(() => {
  const aside = document.querySelector("aside");
  if (!aside) return null;
  const rows = [...aside.querySelectorAll("[title]")].filter((el) => {
    const t = el.getAttribute("title") ?? "";
    return /\.(ts|tsx|py|js|json|md|css)$/.test(t) && !t.includes("·");
  });
  const dir = [...aside.querySelectorAll("[title]")].find((el) => {
    const t = el.getAttribute("title") ?? "";
    return t && !/\.[a-z0-9]+$/i.test(t) && t.split("/").length <= 3;
  });
  if (dir) dir.click();
  return { dirs: dir?.getAttribute("title") ?? null, files: rows.slice(0, 5).map((r) => r.getAttribute("title")) };
});
await page.waitForTimeout(1200);
const clicked = await page.evaluate(() => {
  const aside = document.querySelector("aside");
  const rows = [...(aside?.querySelectorAll("[title]") ?? [])].filter((el) => {
    const t = el.getAttribute("title") ?? "";
    return /\.(ts|tsx|py|js|json|md|css)$/.test(t);
  });
  if (!rows[0]) return null;
  rows[0].click();
  return rows[0].getAttribute("title");
});
await page.waitForTimeout(4000);
const hasMonaco = await page.evaluate(() => Boolean(document.querySelector(".monaco-editor")));

const reset = () => page.evaluate(() => {
  window.__frames.length = 0;
  window.__perf.lsWrites = 0;
  window.__perf.resizeEvts = 0;
  window.__perf.longTasks = 0;
  window.__perf.longTaskMs = 0;
});
const collect = () => page.evaluate(() => {
  const f = window.__frames.slice().sort((a, b) => a - b);
  const avg = f.reduce((a, b) => a + b, 0) / (f.length || 1);
  return {
    frameCount: f.length,
    frameAvgMs: +avg.toFixed(2),
    frameP95Ms: +(f[Math.floor(f.length * 0.95)] ?? 0).toFixed(2),
    frameMaxMs: +(f[f.length - 1] ?? 0).toFixed(2),
    ...window.__perf,
  };
});

// ---- 1. 拖拽左侧分隔条（真实鼠标事件，60 步）----
const sep = page.locator('[aria-label="调整左右栏宽度"]').first();
const box = await sep.boundingBox();
const cx = box.x + box.width / 2;
const cy = box.y + box.height / 2;

const runDrag = async () => {
  await reset();
  await page.waitForTimeout(150);
  await page.mouse.move(cx, cy);
  await page.mouse.down();
  const steps = 60;
  for (let i = 1; i <= steps; i++) {
    await page.mouse.move(cx + (i < steps / 2 ? i * 4 : (steps - i) * 4), cy);
    await page.waitForTimeout(16);
  }
  await page.mouse.up();
  await page.waitForTimeout(400);
  return collect();
};

const dragRuns = [];
for (let i = 0; i < 3; i++) dragRuns.push(await runDrag());
// 取 handler 最重的一次（最差情况）
const drag = dragRuns.reduce((a, b) => (a.frameMaxMs > b.frameMaxMs ? a : b));

// ---- 2. pointermove 处理函数的同步耗时（逐帧派发）----
await page.mouse.move(cx, cy);
await page.mouse.down();
const handler = await page.evaluate(async () => {
  const el = document.querySelector('[aria-label="调整左右栏宽度"]');
  const r = el.getBoundingClientRect();
  const y = r.y + r.height / 2;
  const x0 = r.x + r.width / 2;
  const costs = [];
  for (let i = 1; i <= 60; i++) {
    const t0 = performance.now();
    el.dispatchEvent(new PointerEvent("pointermove", {
      bubbles: true, clientX: x0 + (i < 30 ? i * 4 : (60 - i) * 4), clientY: y, pointerId: 1, buttons: 1,
    }));
    costs.push(performance.now() - t0);
    await new Promise((res) => requestAnimationFrame(res));
  }
  costs.sort((a, b) => a - b);
  return {
    avgMs: +(costs.reduce((a, b) => a + b, 0) / costs.length).toFixed(3),
    p95Ms: +costs[Math.floor(costs.length * 0.95)].toFixed(3),
    maxMs: +costs[costs.length - 1].toFixed(3),
    totalMs: +costs.reduce((a, b) => a + b, 0).toFixed(2),
  };
});
await page.mouse.up();
await page.waitForTimeout(300);

// ---- 3. 主题切换 ----
const themeBefore = await page.evaluate(() => document.documentElement.dataset.theme);
const themeRuns = [];
for (let i = 0; i < 4; i++) {
  await reset();
  await page.waitForTimeout(150);
  await page.evaluate(() => {
    const cur = document.documentElement.dataset.theme;
    document.documentElement.dataset.theme = cur === "dark" ? "light" : "dark";
  });
  await page.waitForTimeout(1200);
  themeRuns.push(await collect());
}
const theme = themeRuns.reduce((a, b) => (a.frameMaxMs > b.frameMaxMs ? a : b));

const result = {
  tag,
  url,
  openedFile: clicked,
  hasMonaco,
  dragSteps: 60,
  drag,
  dragRuns,
  handler,
  theme: { before: themeBefore, ...theme },
};

mkdirSync(path.join(root, ".perf"), { recursive: true });
writeFileSync(path.join(root, ".perf", `drag-${tag}.json`), JSON.stringify(result, null, 2));
console.log(JSON.stringify(result, null, 2));
await browser.close();
