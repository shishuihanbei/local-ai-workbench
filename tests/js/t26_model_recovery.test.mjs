/* T26（R6）模型清单状态机单元测试 —— 用 node:vm 载入真实 frontend/models.js，
   只替换 DOM / fetch / 定时器，逻辑与浏览器里跑的是同一份代码。
   目的：把“瞬时失败不锁死、旧响应不覆盖新成功、重试有上限、手动重试能救回”
   这些之前只能靠 E2E 偶发暴露的行为，变成确定性的单元断言。

   运行：node tests/js/t26_model_recovery.test.mjs
*/
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..", "..");
const source = fs.readFileSync(path.join(repo, "frontend", "models.js"), "utf8");
const realSetTimeout = setTimeout;

class FakeElement {
  constructor(tag = "div") {
    this.tagName = tag;
    this.hidden = false;
    this._text = "";
    this.innerHTML = "";
    this.title = "";
    this.value = "";
    this.disabled = false;
    this.dataset = {};
    this.children = [];
    this.options = [{ textContent: "自动 · 按任务", value: "auto" }];
    this.selectedIndex = 0;
    this.classList = { toggle() {}, add() {}, remove() {} };
  }
  /* 真实 DOM 里 textContent 会把子节点文字算进去；测试断言文案时依赖这个语义 */
  get textContent() {
    return this._text + this.children.map((c) => c.textContent).join("");
  }
  set textContent(v) {
    this._text = String(v ?? "");
    this.children = [];
  }
  addEventListener() {}
  appendChild(node) { this.children.push(node); return node; }
  querySelector() { return null; }
}

function payload(models) {
  return { items: models, local_enabled: true, server: { model: "" }, hardware: { llama_installed: true } };
}

const MODEL_A = {
  key: "m-a", label: "模型 A", available: true, downloaded: true, loaded: true,
  category: "text", engine: "llama.cpp", owned_by: "platform",
};

/* 每个用例一份干净上下文：状态机、定时器、fetch 全隔离 */
function boot({ api } = {}) {
  const elements = {
    "#modelHint": new FakeElement(),
    "#modelSelect": new FakeElement("select"),
    "#sendBtn": new FakeElement("button"),
    "#messageInput": new FakeElement("textarea"),
    "#composer": new FakeElement(),
  };
  const timers = [];
  let timerId = 0;
  const state = {
    api: api || (() => Promise.resolve(payload([]))),
    calls: [],
  };
  const sandbox = {
    console,
    Math,
    Date,
    JSON,
    Promise,
    URL,
    URLSearchParams,
    document: {
      hidden: false,
      createElement: (tag) => new FakeElement(tag),
      addEventListener() {},
    },
    location: { search: "", href: "http://127.0.0.1:9100/" },
    history: { replaceState() {} },
    setTimeout: (fn, ms) => { const id = ++timerId; timers.push({ id, fn, ms }); return id; },
    clearTimeout: (id) => { const i = timers.findIndex((t) => t.id === id); if (i >= 0) timers.splice(i, 1); },
    S: {
      models: [], modelsUnavailable: [], presets: [], serverModel: "",
      prefs: { model: "" }, user: { role: "user" }, attachments: [],
      localEnabled: true, modelState: null, modelBlocked: false,
    },
    $: (sel) => elements[sel] || null,
    esc: (v) => String(v ?? ""),
    toast() {},
    savePrefs() {},
    api: (url, opts) => {
      state.calls.push(url);
      return state.api(url, opts);
    },
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(source, sandbox, { filename: "frontend/models.js" });

  const flush = async (rounds = 3) => {
    for (let i = 0; i < rounds; i += 1) {
      await new Promise((r) => realSetTimeout(r, 0));
    }
  };
  const fireTimer = async () => {
    const t = timers.shift();
    assert.ok(t, "没有排队中的重试定时器");
    t.fn();
    await flush();
    return t;
  };
  return { sandbox, S: sandbox.S, elements, timers, state, flush, fireTimer };
}

const cases = [];
const test = (name, fn) => cases.push({ name, fn });

test("首次请求失败：进入 error、按钮禁用，但保留重试而不是永久锁死", async () => {
  let n = 0;
  const ctx = boot({ api: (url) => {
    if (url !== "/api/models") return Promise.resolve({ items: [] });
    n += 1;
    if (n === 1) return Promise.reject(Object.assign(new Error("503"), { status: 503 }));
    return Promise.resolve(payload([MODEL_A]));
  } });
  await ctx.sandbox.loadModels();
  assert.equal(ctx.sandbox.modelStatus(), "error");
  assert.equal(ctx.S.modelBlocked, true, "清单取不到时发送必须被挡住");
  assert.equal(ctx.elements["#sendBtn"].disabled, true);
  assert.equal(ctx.timers.length, 1, "失败后必须排一次自动重试");
  assert.match(ctx.elements["#modelHint"].textContent, /加载失败/);
  assert.equal(ctx.elements["#modelHint"].hidden, false);

  await ctx.fireTimer();           // 自动重试命中，服务已恢复
  assert.equal(ctx.sandbox.modelStatus(), "ready");
  assert.equal(ctx.S.models.length, 1);
  assert.equal(ctx.S.modelBlocked, false, "恢复后不能继续锁着发送按钮");
  assert.equal(ctx.timers.length, 0, "成功后不能再留着重试定时器");
});

test("刷新失败时保留上一次成功的清单与选择（不清空）", async () => {
  let fail = false;
  const ctx = boot({ api: (url) => {
    if (url !== "/api/models") return Promise.resolve({ items: [] });
    return fail ? Promise.reject(new Error("网关抖动")) : Promise.resolve(payload([MODEL_A]));
  } });
  await ctx.sandbox.loadModels();
  assert.equal(ctx.S.models.length, 1);
  ctx.S.prefs.model = MODEL_A.key;

  fail = true;
  await ctx.sandbox.loadModels();
  assert.equal(ctx.S.models.length, 1, "失败不应该清空已知可用清单");
  assert.equal(ctx.S.prefs.model, MODEL_A.key, "用户的选择必须保留");
  assert.equal(ctx.S.modelBlocked, false, "有上一次的清单就不该锁发送");
  assert.equal(ctx.sandbox.modelStatus(), "temporarily_unavailable");
});

test("旧请求晚返回：不能把新的成功状态覆盖成空", async () => {
  const pending = [];
  const ctx = boot({ api: (url) => {
    if (url !== "/api/models") return Promise.resolve({ items: [] });
    return new Promise((resolve) => pending.push(resolve));
  } });
  const slow = ctx.sandbox.loadModels();          // 第 1 个：旧，稍后回空
  await ctx.flush(1);
  const fast = ctx.sandbox.loadModels();          // 第 2 个：新，先回全
  await ctx.flush(1);
  assert.equal(pending.length, 2);
  pending[1](payload([MODEL_A]));
  await fast;
  assert.equal(ctx.S.models.length, 1);
  assert.equal(ctx.sandbox.modelStatus(), "ready");

  pending[0](payload([]));                        // 旧响应迟到
  await slow;
  assert.equal(ctx.S.models.length, 1, "过期响应必须被丢弃");
  assert.equal(ctx.sandbox.modelStatus(), "ready");
  assert.equal(ctx.S.modelBlocked, false);
});

test("空清单：标 empty + 有限次自动重试，次数耗尽后停手，手动重试能立刻恢复", async () => {
  let empty = true;
  const ctx = boot({ api: (url) => {
    if (url !== "/api/models") return Promise.resolve({ items: [] });
    return Promise.resolve(payload(empty ? [] : [MODEL_A]));
  } });
  await ctx.sandbox.loadModels();
  assert.equal(ctx.sandbox.modelStatus(), "empty");
  assert.equal(ctx.S.modelBlocked, true, "确实没有模型时必须挡住发送");
  assert.match(ctx.elements["#modelHint"].textContent, /暂无可用模型/);
  assert.equal(ctx.timers.length, 1);

  const delays = [];
  for (let i = 0; i < 5; i += 1) {
    const t = await ctx.fireTimer();
    delays.push(t.ms);
  }
  assert.equal(ctx.timers.length, 0, "5 次之后必须停止自动重试，不能无限重拉");
  assert.equal(ctx.S.modelState.attempts, 5);

  empty = false;
  await ctx.sandbox.retryModels();
  assert.equal(ctx.S.models.length, 1, "手动重试必须能立刻恢复");
  assert.equal(ctx.S.modelBlocked, false);
  assert.equal(ctx.S.modelState.attempts, 0, "手动重试要把退避计数清零");
});

test("退避间隔递增且带抖动（落在 0.8~1.2 倍区间）", async () => {
  const ctx = boot({ api: (url) => {
    if (url !== "/api/models") return Promise.resolve({ items: [] });
    return Promise.resolve(payload([]));
  } });
  const bases = [600, 1200, 2400, 4800, 9600];
  await ctx.sandbox.loadModels();
  for (let i = 0; i < bases.length; i += 1) {
    assert.equal(ctx.timers.length, 1, `第 ${i + 1} 次重试没有排上`);
    const [timer] = ctx.timers;
    assert.ok(timer.ms >= Math.floor(bases[i] * 0.8) && timer.ms <= Math.ceil(bases[i] * 1.2),
      `第 ${i + 1} 次重试间隔 ${timer.ms}ms 超出 ${bases[i]} 的抖动区间`);
    await ctx.fireTimer();
  }
  assert.equal(ctx.timers.length, 0);
});

test("发送前复核：清单为空时先同步重取一次，成功后放行", async () => {
  let n = 0;
  const ctx = boot({ api: (url) => {
    if (url !== "/api/models") return Promise.resolve({ items: [] });
    n += 1;
    if (n === 1) return Promise.reject(new Error("瞬时失败"));
    return Promise.resolve(payload([MODEL_A]));
  } });
  await ctx.sandbox.loadModels({ manual: true });
  assert.equal(ctx.S.models.length, 0);
  const ok = await ctx.sandbox.ensureModelsFresh(2000);
  assert.equal(ok, true, "复核这一次就应该把清单救回来");
  assert.equal(ctx.S.models.length, 1);
  assert.equal(ctx.S.modelBlocked, false);
});

let failed = 0;
for (const { name, fn } of cases) {
  try {
    await fn();
    console.log(`ok - ${name}`);
  } catch (err) {
    failed += 1;
    console.error(`not ok - ${name}\n${err && err.stack ? err.stack : err}`);
  }
}
if (failed) {
  console.error(`\n${failed}/${cases.length} 个用例失败`);
  process.exit(1);
}
console.log(`\n${cases.length}/${cases.length} 个用例通过`);
