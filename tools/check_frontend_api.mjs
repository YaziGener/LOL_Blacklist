// 前端请求层回归检查
//
// 为什么需要: assets/webui.html 里的 api.send 曾把对象 body 直接交给 fetch,
// 实际发出 "[object Object]" → 后端 422; 而后端用命令行单独测试始终正常,
// 这类"前端请求形态"问题只有专门检查才能拦住。
//
// 用法:
//   node tools/check_frontend_api.mjs           仅校验请求形态(不需要程序运行)
//   node tools/check_frontend_api.mjs --live     额外打 http://127.0.0.1:8765 做真实 增/改/删
//
// 退出码: 0 = 全部通过, 1 = 有失败
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname, "..");
const live = process.argv.includes("--live");
const results = [];
const t = (name, ok) => results.push({ name, ok });

const html = fs.readFileSync(path.join(root, "assets", "webui.html"), "utf8");
const mm = html.match(/const api = \{[\s\S]*?\n\};/);
if (!mm) {
  console.error("FAIL  未能从 assets/webui.html 提取 api 实现");
  process.exit(1);
}
const code = mm[0].replace("const api =", "globalThis.api =");

// ---- 1) mock fetch: 校验请求形态 ----
const seen = [];
const realFetch = globalThis.fetch;
globalThis.toast = () => {};
globalThis.fetch = (url, init) => {
  seen.push({ url, init });
  return Promise.resolve({ ok: true, json: async () => ({}) });
};
eval(code);

await globalThis.api.send("/api/blacklist", { body: { name: "A", notes: "原因" } });
await globalThis.api.send("/api/blacklist/1", { method: "PATCH", body: { notes: "改" } });
await globalThis.api.send("/api/blacklist/1", { method: "DELETE", body: {} });
await globalThis.api.send("/api/history/clear", { body: {} });
await globalThis.api.send("/api/blacklist/bulk",
  { body: { text: "张三\n李四#1234", notes: "开送" } });
await globalThis.api.get("/api/state");

const j = (s) => { try { return JSON.parse(s); } catch { return null; } };
t("POST 默认方法为 POST", seen[0]?.init?.method === "POST");
t("POST body 为合法 JSON", j(seen[0]?.init?.body)?.name === "A");
t("PATCH 方法与 body 正确",
  seen[1]?.init?.method === "PATCH" && j(seen[1].init.body)?.notes === "改");
t("DELETE 方法正确", seen[2]?.init?.method === "DELETE");
t("无 method 时默认 POST(history/clear)", seen[3]?.init?.method === "POST");
t("批量添加: 方法/文本/原因正确",
  seen[4]?.init?.method === "POST"
  && (j(seen[4].init.body)?.text || "").includes("李四#1234")
  && j(seen[4].init.body)?.notes === "开送");
t("Content-Type 为 application/json",
  String(seen[0]?.init?.headers?.["Content-Type"] || "").includes("json"));
t("body 不是 [object Object]", !String(seen[0]?.init?.body).includes("object Object"));
t("GET 请求不带 body", seen[5]?.init?.body === undefined);
t("页面含 TXT 文件选择", html.includes(".txt,text/plain"));
t("TXT 读取含 GBK 编码兜底", html.includes("gb18030"));
t("支持把 TXT 拖入文本框", html.includes("dataTransfer") && html.includes('"drop"'));

// ---- 2) 可选: 真实链路(增 → 改 → 删) ----
if (live) {
  globalThis.fetch = realFetch;
  const base = process.env.WB_BASE || "http://127.0.0.1:8765";
  try {
    const row = await globalThis.api.send(base + "/api/blacklist",
      { body: { name: "__链路自测__", notes: "临时数据, 自动删除" } });
    const patched = await globalThis.api.send(base + "/api/blacklist/" + row.id,
      { method: "PATCH", body: { notes: "已改" } });
    await globalThis.api.send(base + "/api/blacklist/" + row.id, { method: "DELETE", body: {} });
    const list = await globalThis.api.get(base + "/api/blacklist");
    t("真实 POST/PATCH/DELETE 链路", patched.notes === "已改" && Array.isArray(list));
    console.log(`(真实链路: id=${row.id} → 改备注 → 删除, 剩余 ${list.length} 条)`);

    const bulk = await globalThis.api.send(base + "/api/blacklist/bulk",
      { body: { text: "__链路自测A__\n__链路自测B__", notes: "临时批量" } });
    t("真实批量添加(2 条)", bulk.counts?.added === 2);
    for (const r of bulk.rows || []) {
      await globalThis.api.send(base + "/api/blacklist/" + r.id, { method: "DELETE", body: {} });
    }
    console.log(`(真实批量: 新增 ${bulk.counts?.added} 条, 已清理)`);
  } catch (e) {
    t("真实链路(需程序运行中)", false);
    console.log("  真实链路错误: " + (e && e.message ? e.message : e));
  }
} else {
  globalThis.fetch = realFetch;
}

for (const r of results) console.log((r.ok ? "PASS  " : "FAIL  ") + r.name);
const failed = results.filter((r) => !r.ok).length;
console.log(`\n前端请求层检查: ${results.length - failed}/${results.length} 通过`);
process.exit(failed === 0 ? 0 : 1);
