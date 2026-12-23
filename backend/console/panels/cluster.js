/* 控制台 · 多机算力池、自定义技能 | 原 console.js 第 6903–7225 行 */
/* ---------------------------------------------------------------- 多机算力池 */
/* 已迁到 ES Module：共享请求层 / DOM 工具从 shared 直接 import；其余对外符号走文件末尾的兼容桥。 */
import { api, apiBlob } from "../shared/api.js";
import { esc, uiToast, $ } from "../shared/dom.js";
import { confirmDanger } from "../shared/danger.js";

function clusterStatusBadge(status) {
  const m = {
    online: ["good", "在线"], offline: ["bad", "离线"], unknown: ["unknown", "未检查"],
    maintenance: ["warn", "维护中"], pending: ["unknown", "等批准"],
  };
  const v = m[status] || m.unknown;
  return `<span class="badge ${v[0]}">${v[1]}</span>`;
}

function clusterBytes(mb) {
  const value = Number(mb || 0);
  if (!value) return "0";
  return value >= 1024 ? (value / 1024).toFixed(1) + " GB" : Math.round(value) + " MB";
}

function clusterNodeMetrics(n) {
  if (!n.has_agent) return "";
  const t = n.telemetry || {};
  const parts = [];
  if (t.cpu !== undefined && t.cpu !== null) parts.push(`CPU <b>${Number(t.cpu).toFixed(0)}%</b>`);
  if (Number(t.ram_total || 0) > 0) {
    parts.push(`内存 <b>${clusterBytes(t.ram_used)}</b> / ${clusterBytes(t.ram_total)}`);
  }
  const gpu = (t.gpu || [])[0];
  if (gpu) {
    const mem = Number(gpu.mem_total || 0) ? ` · ${clusterBytes(gpu.mem_used)}/${clusterBytes(gpu.mem_total)}` : "";
    const util = gpu.util_known === false
      ? "利用率不支持"
      : (gpu.util_source === "pdh"
        ? `<span title="驱动读不到利用率，这里按系统 GPU 计数器估算">≈<b>${Number(gpu.util || 0).toFixed(0)}%</b></span>`
        : `<b>${Number(gpu.util || 0).toFixed(0)}%</b>`);
    parts.push(`${esc(gpu.name || "GPU")} ${util}${mem}`);
  }
  if (n.seen_seconds !== null && n.seen_seconds !== undefined) {
    parts.push(`心跳 ${n.seen_seconds < 60 ? n.seen_seconds + " 秒前" : Math.round(n.seen_seconds / 60) + " 分钟前"}`);
  }
  return parts.length ? `<div class="cluster-node-metrics">${parts.join("<span>·</span>")}</div>` : "";
}

function clusterStrategyLabel(key) {
  return key === "round_robin" ? "轮询" : "加权最少连接";
}

function clusterDefaultMember() {
  const nodes = (S.cluster && S.cluster.nodes) || [];
  const node = nodes.find((n) => n.enabled) || nodes[0];
  if (!node) return { node_id: 0, remote_model: "", weight: 1 };
  return { node_id: node.id, remote_model: (node.models || [])[0] || "", weight: 1 };
}

function renderClusterCards(stats) {
  const box = $("clusterCards");
  if (!box) return;
  const cards = [
    ["节点", String(stats.nodes || 0), `在线 ${stats.online || 0}`],
    ["当前并发", String(stats.active || 0), "正在处理的请求"],
    ["模型池", String(stats.pools || 0), "对外统一模型名"],
    ["代理", String(stats.agents || 0), (stats.pending || 0) ? `${stats.pending} 台等批准` : "心跳上报遥测"],
  ];
  box.innerHTML = cards.map(([k, v, s]) =>
    `<div class="card"><div class="k">${esc(k)}</div><div class="v" style="font-size:20px">${esc(v)}</div><div class="s">${esc(s)}</div></div>`).join("");
}

function renderClusterResources(stats) {
  const box = $("clusterResourceBar");
  if (!box) return;
  const r = (stats && stats.resources) || {};
  if (!r.reporting) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const items = [["在线上报", `${r.reporting}`]];
  if (r.cpu_avg !== null && r.cpu_avg !== undefined) {
    items.push(["CPU 平均", `${Number(r.cpu_avg).toFixed(0)}%`]);
  }
  if (Number(r.ram_total_mb) > 0) {
    items.push(["内存", `${clusterBytes(r.ram_used_mb)} / ${clusterBytes(r.ram_total_mb)}`]);
  }
  if (Number(r.gpu_count) > 0) {
    items.push(["显卡", `${r.gpu_count}`]);
    if (Number(r.vram_total_mb) > 0) {
      items.push(["显存", `${clusterBytes(r.vram_used_mb)} / ${clusterBytes(r.vram_total_mb)}`]);
    }
  }
  box.hidden = false;
  box.innerHTML = items.map(([k, v]) =>
    `<span class="cluster-resource-item"><span>${esc(k)}</span><b>${esc(v)}</b></span>`).join("")
    + `<span class="hint">只合计在线且上报遥测的节点，不含本机单机资源</span>`;
}

function renderClusterShardHome(d) {
  const sel = $("clusterShardEngine");
  const box = $("clusterShardNodes");
  if (!sel || !box) return;
  const data = d || {};
  const engines = data.engines || [];
  const prev = sel.value;
  sel.innerHTML = engines.map((e) => {
    const tag = e.blocked ? "（默认禁止当生产入口）" : "";
    return `<option value="${esc(e.key)}">${esc(e.name)} · ${esc(e.status_label)}${esc(tag)}</option>`;
  }).join("");
  if (engines.some((e) => e.key === prev)) sel.value = prev;

  const nodes = data.nodes || [];
  if (!nodes.length) {
    box.innerHTML = `<p class="hint">还没有节点。先在「节点」面板加入至少两台机器，再回来做跨节点预检。</p>`;
    return;
  }
  box.innerHTML = `<div class="cluster-shard-node-head">选择参与预检的节点（至少两台）</div>`
    + nodes.map((n) => {
      const link = n.link || {};
      const linkText = link.class === "unknown" ? "链路未知" : `链路 ${link.label}`;
      return `<label class="checkline cluster-shard-node${n.status === "online" ? "" : " is-off"}">
        <input type="checkbox" data-shard-node="${esc(String(n.id))}">
        <span>${esc(n.name || ("节点 " + n.id))}</span>
        <span class="badge ${n.status === "online" ? "good" : "bad"}">${n.status === "online" ? "在线" : "离线"}</span>
        <span class="hint">${esc(linkText)}${n.has_agent ? "" : " · 手工节点"}</span>
      </label>`;
    }).join("");
}

function renderClusterShardResult(res) {
  const box = $("clusterShardResult");
  if (!box) return;
  const d = res || {};
  const verdict = d.verdict || "blocked";
  const tone = verdict === "ok" ? "good" : (verdict === "warn" ? "warn" : "bad");
  const vlabel = verdict === "ok" ? "可以试" : (verdict === "warn" ? "谨慎" : "不建议");
  const checks = d.checks || [];
  const checkTone = { ok: "good", warn: "warn", bad: "bad" };
  box.hidden = false;
  box.innerHTML = `
    <div class="cluster-shard-summary">
      <span class="badge ${tone}">${vlabel}</span>
      <div>${esc(d.summary || "")}</div>
    </div>
    ${checks.length ? `<div class="cluster-shard-checks">${checks.map((c) =>
      `<div class="cluster-shard-check"><span class="badge ${checkTone[c.status] || "unknown"}">${esc(c.label)}</span><span>${esc(c.detail)}</span></div>`).join("")}</div>` : ""}
    <p class="hint">${esc(d.start_note || "本版只做预检，不启动分布式实例。")}</p>`;
}

async function clusterShardRun() {
  const box = $("clusterShardResult");
  const ids = Array.from(document.querySelectorAll("[data-shard-node]"))
    .filter((el) => el.checked).map((el) => Number(el.dataset.shardNode)).filter(Boolean);
  if (ids.length < 2) {
    uiToast("至少勾两台节点；单机不需要分片", "bad");
    return;
  }
  const payload = {
    node_ids: ids,
    engine: $("clusterShardEngine").value,
    tp: Number($("clusterShardTp").value) || 1,
    pp: Number($("clusterShardPp").value) || 1,
    samples: Number($("clusterShardSamples").value) || 5,
  };
  if (box) {
    box.hidden = false;
    box.innerHTML = `<p class="hint">正在逐台探测……每台打 ${payload.samples} 次小请求，最多几秒。</p>`;
  }
  const d = await api("/api/admin/cluster/shard/preflight", {
    method: "POST", body: JSON.stringify(payload),
  });
  renderClusterShardResult(d);
  uiToast(d.verdict === "bad" ? "预检完成：不建议启动，看下面的红项" :
    (d.verdict === "warn" ? "预检完成：有警告，先补链路再试" : "预检完成：达到实验起点"),
    d.verdict === "bad" ? "bad" : (d.verdict === "warn" ? "warn" : "ok"));
}


function renderClusterSecurity(s) {
  const enabled = $("clusterTlsEnabled");
  const enforce = $("clusterTlsEnforce");
  const port = $("clusterTlsPort");
  const state = $("clusterTlsState");
  const hint = $("clusterTlsHint");
  const meta = $("clusterTlsMeta");
  if (!enabled || !enforce || !port || !state || !hint || !meta) return;
  const d = s || {};
  enabled.checked = !!d.enabled;
  enforce.checked = !!d.enforce;
  if (!port.value || port.value === "9101") port.value = String(d.port || 9101);
  state.textContent = d.enabled ? `运行中 · ${d.port}` : "未启用";
  state.className = "badge " + (d.enabled ? "good" : "unknown");
  if (d.enabled && d.enforce) {
    hint.textContent = "所有代理节点都必须带证书。已有令牌但没有证书的节点会停止上报，直到下载证书或重新配对。";
  } else if (d.enabled) {
    hint.textContent = "mTLS 入口已开，节点可以带证书接入；仍未带证书的旧节点继续用令牌，不会立刻掉线。";
  } else {
    hint.textContent = "默认关闭，浏览器和现有令牌照常走 9100。开启后节点代理改走 9101 的 https，每个节点一张自己的证书，可单独吊销。";
  }
  const items = [];
  if (d.ca_ready) {
    items.push(`<span>CA 指纹 <b class="mono">${esc(d.ca_fingerprint_short || "—")}</b></span>`);
  } else {
    items.push("<span>CA 还没生成：保存开启或点下载 CA 时自动生成</span>");
  }
  items.push(`<span>节点证书 <b>${Number(d.nodes_with_cert || 0)}/${Number(d.nodes_total || 0)}</b></span>`);
  if (Number(d.nodes_revoked || 0)) items.push(`<span>已吊销 <b>${Number(d.nodes_revoked)}</b></span>`);
  if (Number(d.nodes_expired || 0)) items.push(`<span>已过期 <b>${Number(d.nodes_expired)}</b></span>`);
  const names = ((d.server_names || {}).ips || []).slice(0, 4);
  if (names.length) items.push(`<span>证书地址 <b class="mono">${esc(names.join(" / "))}</b></span>`);
  meta.innerHTML = items.join("");
}

function clusterCertBadge(n) {
  const c = (n && n.certificate) || {};
  if (c.revoked) return `<span class="badge bad" title="这张证书已吊销，节点不能用它上报">证书已吊销</span>`;
  if (c.expired) return `<span class="badge warn" title="证书已过期，需要重新下载">证书已过期</span>`;
  if (c.has_cert) {
    return `<span class="badge good" title="SHA-256 ${esc(c.fingerprint || "")}">证书 ${esc(c.fingerprint_short || "")}</span>`;
  }
  if (n && n.has_agent) return `<span class="badge unknown" title="只凭令牌上报，没有客户端证书">仅令牌</span>`;
  return "";
}

function renderClusterPending(pending) {  const wrap = $("clusterPendingWrap");
  const box = $("clusterPendingRows");
  const hint = $("clusterPendingHint");
  if (!wrap || !box || !hint) return;
  const rows = pending || [];
  wrap.hidden = !rows.length;
  if (!rows.length) {
    hint.textContent = "没有待批准的机器。没有代理也可以手工填地址加节点，两种方式可混用。";
    box.innerHTML = "";
    return;
  }
  hint.textContent = `${rows.length} 台机器等着批准。确认是你自己开的机器再点批准；不认识的直接拒绝。`;
  box.innerHTML = rows.map((p) => `<tr>
    <td><div class="node-name">${esc(p.name)}</div>${p.last_error ? `<div class="hint">${esc(p.last_error)}</div>` : ""}</td>
    <td><span class="mono" style="font-size:12px">${esc(p.base_url)}</span></td>
    <td>${esc(p.agent_version || "—")}</td>
    <td><div class="row-actions">
      <button class="btn small primary" data-cluster-approve="${p.id}">批准</button>
      <button class="btn small danger" data-cluster-reject="${p.id}">拒绝</button>
    </div></td>
  </tr>`).join("");
  // 有人等着批准时每 15 秒自己刷一次，管理员不用手动点
  if (S.clusterPendingTimer) clearTimeout(S.clusterPendingTimer);
  S.clusterPendingTimer = setTimeout(() => {
    if (S.tab === "cluster") loadClusterPage().catch(() => {});
  }, 15000);
}

function renderClusterNodes(nodes) {
  const box = $("clusterNodeRows");
  if (!box) return;
  if (!nodes.length) {
    box.innerHTML = `<tr><td colspan="6" class="cluster-empty">还没有节点。先在右边填写一台机器的 /v1 地址。</td></tr>`;
    $("clusterNodeHint").textContent = "还没有节点。先在右边填写一台局域网机器的地址，保存后会自动探测一次。";
    return;
  }
  const cooling = nodes.filter((n) => Number(n.cooling_seconds || 0) > 0).length;
  $("clusterNodeHint").textContent = cooling
    ? `节点 ${nodes.length} · 在线 ${nodes.filter((n) => n.status === "online").length} · 暂时摘除 ${cooling}。状态每 30 秒自动检查一次。`
    : `节点 ${nodes.length} · 在线 ${nodes.filter((n) => n.status === "online").length}。状态每 30 秒自动检查一次。`;
  box.innerHTML = nodes.map((n) => {
    const models = n.models || [];
    const badges = models.slice(0, 3).map((m) => `<span class="badge cat" title="${esc(m)}">${esc(m)}</span>`).join("")
      + (models.length > 3 ? `<span class="badge unknown">+${models.length - 3}</span>` : "");
    // 失败/卡死过的节点会暂时摘除：写清还剩多久，别让人以为它还能接活。
    const cool = Math.ceil(Number(n.cooling_seconds || 0));
    const coolBadge = cool
      ? `<span class="badge warn">暂时摘除 ${Math.floor(cool / 60)}:${String(cool % 60).padStart(2, "0")}</span>`
      : "";
    const failing = Number(n.fail_count || 0) > 1 ? `<span class="badge bad">连续失败 ${Number(n.fail_count)} 次</span>` : "";
    const maintBadge = n.maintenance ? `<span class="badge warn">维护中 · 不接活</span>` : "";
    const agentBadge = n.has_agent ? `<span class="badge cat" title="由节点代理心跳上报">代理 ${esc(n.agent_version || "")}</span>` : "";
    const certBadge = clusterCertBadge(n);
    const cert = n.certificate || {};
    const certButtons = n.has_agent
      ? `<button class="btn small" data-cluster-node-cert="${n.id}" title="签发新证书并下载 zip；旧证书立即失效">${cert.has_cert ? "换证书" : "证书"}</button>`
      : "";
    const revokeButton = cert.has_cert && !cert.revoked
      ? `<button class="btn small danger" data-cluster-node-cert-revoke="${n.id}" title="立即禁止这张证书上报">吊销</button>`
      : "";
    return `<tr class="${n.status === "offline" && !cool ? "cluster-offline" : ""}">
      <td><div class="node-name">${esc(n.name)}</div>${n.note ? `<div class="hint">${esc(n.note)}</div>` : ""}</td>
      <td><span class="mono" style="font-size:12px">${esc(n.base_url)}</span><div class="hint">${n.has_key ? "已配 Key" : "无 Key"}</div></td>
      <td>${clusterStatusBadge(n.status)} ${certBadge}${coolBadge}${failing}${maintBadge}${agentBadge}<div class="hint">${n.latency_ms ? n.latency_ms + " ms" : ""}${n.last_error ? `<br>${esc(n.last_error)}` : ""}</div>${clusterNodeMetrics(n)}</td>
      <td><div class="node-models">${badges || `<span class="hint">未读取到模型</span>`}</div></td>
      <td><span class="badge ok">w ${n.weight}</span> <span class="badge unknown">${n.active}/${n.max_concurrency}</span></td>
      <td><div class="row-actions">
        <button class="btn small" data-cluster-node-test="${n.id}">测试</button>
        <button class="btn small" data-cluster-node-maint="${n.id}" data-maint-on="${n.maintenance ? "0" : "1"}" title="${n.maintenance ? "恢复接活" : "停止接新请求，正在跑的请求不受影响"}">${n.maintenance ? "恢复" : "维护"}</button>
        ${certButtons}${revokeButton}
        <button class="btn small" data-cluster-node-edit="${n.id}">编辑</button>
        <button class="btn small danger" data-cluster-node-del="${n.id}">删除</button>
      </div></td>
    </tr>`;
  }).join("");
}

function renderClusterPools(pools) {
  const box = $("clusterPoolRows");
  if (!box) return;
  if (!pools.length) {
    box.innerHTML = `<tr><td colspan="6" class="cluster-empty">还没有模型池。把几台机器加进同一个池，就能用一个名字调用。</td></tr>`;
    $("clusterPoolHint").textContent = "还没有模型池。先在下面把几台机器加进同一个池，再用池名调用。";
    return;
  }
  $("clusterPoolHint").textContent = `${pools.length} 个池。池内每台机器是同一个模型的一份完整副本，池名会出现在 /v1/models 里。`;
  box.innerHTML = pools.map((p) => {
    const members = p.members || [];
    const mHtml = members.slice(0, 4).map((m) => {
      const title = `${m.node_name} · ${m.remote_model} · ${m.active || 0}/${m.max_concurrency || 4}`;
      return `<span class="badge ${m.available ? "cat" : "off"}" title="${esc(title)}">${esc(m.node_name)} · ${esc(m.remote_model)}</span>`;
    }).join(" ")
      + (members.length > 4 ? ` <span class="badge unknown">+${members.length - 4}</span>` : "");
    let replicaBadge;
    if (!members.length) {
      replicaBadge = `<span class="badge off">没有副本</span>`;
    } else if (!p.replicas) {
      replicaBadge = `<span class="badge off">没有可用副本</span>`;
    } else {
      const degraded = p.available < p.replicas;
      replicaBadge = `<span class="badge ${degraded ? "warn" : "good"}" title="${degraded ? "有副本暂不可用，请求只会派给可用副本" : "所有副本都可用"}">副本 ${p.available}/${p.replicas} 可用</span>`;
    }
    return `<tr>
      <td><div class="node-name">${esc(p.name)}</div>${p.note ? `<div class="hint">${esc(p.note)}</div>` : ""}</td>
      <td>${replicaBadge}<div class="hint">${esc(clusterStrategyLabel(p.strategy))}</div></td>
      <td><div class="node-models">${mHtml || `<span class="hint">没有成员</span>`}</div></td>
      <td>${esc(p.timeout)} 秒 / ${esc(p.retries)} 次</td>
      <td>${p.enabled ? `<span class="badge good">启用</span>` : `<span class="badge off">停用</span>`}</td>
      <td><div class="row-actions">
        <button class="btn small" data-cluster-pool-edit="${p.id}">编辑</button>
        <button class="btn small danger" data-cluster-pool-del="${p.id}">删除</button>
      </div></td>
    </tr>`;
  }).join("");
}

function renderClusterDistribution(nodes) {
  const box = $("clusterDistribution");
  if (!box) return;
  if (!nodes.length) { box.innerHTML = `<p class="hint">添加节点后，这里会显示当前并发分布。</p>`; return; }
  box.innerHTML = nodes.map((n) => {
    const pct = Math.min(100, Math.round((n.active / Math.max(1, n.max_concurrency)) * 100));
    return `<div class="cluster-dist-item">
      <span style="min-width:96px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(n.name)}</span>
      <div class="bar"><span style="width:${pct}%"></span></div>
      <span class="num">${n.active}/${n.max_concurrency}</span>
    </div>`;
  }).join("");
}

function renderClusterEntry(pools) {
  const box = $("clusterExample");
  if (!box) return;
  const base = location.origin + "/v1";
  const model = (pools.find((p) => p.enabled) || {}).name || "你的池名";
  box.textContent = `POST ${base}/chat/completions
Authorization: Bearer <你的 API Key>
Content-Type: application/json

{
  "model": "${model}",
  "messages": [{"role": "user", "content": "你好"}],
  "stream": false
}`;
}

function renderClusterMembers() {
  const box = $("clusterPoolMembers");
  if (!box) return;
  const nodes = (S.cluster && S.cluster.nodes) || [];
  if (!nodes.length) {
    box.innerHTML = `<div class="cluster-member-empty">还没有节点。先在上方加入至少一台机器，再把它加进模型池。</div>`;
    return;
  }
  if (!S.clusterMembers.length) S.clusterMembers = [clusterDefaultMember()];
  box.innerHTML = S.clusterMembers.map((m, idx) => {
    const opts = nodes.map((n) => `<option value="${n.id}" ${Number(m.node_id) === n.id ? "selected" : ""}>${esc(n.name)}</option>`).join("");
    return `<div class="cluster-member-row" data-member-idx="${idx}">
      <select data-member-node>${opts}</select>
      <input data-member-model value="${esc(m.remote_model || "")}" placeholder="节点上的模型名" autocomplete="off">
      <input data-member-weight type="number" min="1" max="100" value="${Number(m.weight) || 1}" title="成员权重">
      <button type="button" class="member-del" data-member-del="${idx}" title="移除">×</button>
    </div>`;
  }).join("");
}

function resetClusterNodeForm() {
  S.clusterEditNode = 0;
  $("clusterNodeFormTitle").textContent = "加入一台机器";
  $("clusterNodeCancel").hidden = true;
  $("clusterNodeName").value = "";
  $("clusterNodeBase").value = "";
  $("clusterNodeKey").value = "";
  $("clusterNodeKey").placeholder = "API Key（本机服务通常留空）";
  $("clusterNodeWeight").value = "1";
  $("clusterNodeMax").value = "4";
  $("clusterNodeNote").value = "";
  $("clusterNodeEnabled").checked = true;
  $("clusterProbeResult").textContent = "";
}

function resetClusterPoolForm() {
  S.clusterEditPool = 0;
  $("clusterPoolFormTitle").textContent = "新建模型池";
  $("clusterPoolCancel").hidden = true;
  $("clusterPoolName").value = "";
  $("clusterPoolStrategy").value = "weighted_least";
  $("clusterPoolTimeout").value = "30";
  $("clusterPoolRetries").value = "1";
  $("clusterPoolNote").value = "";
  S.clusterMembers = [clusterDefaultMember()];
  renderClusterMembers();
}

async function loadClusterPage() {
  const [d, sec, shard] = await Promise.all([
    api("/api/admin/cluster"),
    api("/api/admin/cluster/security").catch(() => null),
    api("/api/admin/cluster/shard").catch(() => null),
  ]);
  S.cluster = d;
  S.clusterSecurity = sec || {};
  renderClusterCards(d.stats || {});
  renderClusterResources(d.stats || {});
  renderClusterSecurity(S.clusterSecurity);
  renderClusterShardHome(shard || {});
  renderClusterNodes(d.nodes || []);
  renderClusterPools(d.pools || []);
  renderClusterDistribution(d.nodes || []);
  renderClusterEntry(d.pools || []);
  renderClusterPending(d.pending || []);
  if (S.clusterPair) renderClusterPair();
  if (!S.clusterMembersInit) {
    S.clusterMembersInit = true;
    S.clusterMembers = [clusterDefaultMember()];
  }
  renderClusterMembers();
}

function clusterPairCommand(code) {
  const s = S.clusterSecurity || {};
  const origin = s.enabled
    ? `https://${location.hostname}:${Number(s.port || 9101)}`
    : location.origin;
  const ca = s.enabled ? " --ca ca.pem" : "";
  return `python workbench_agent.py --controller ${origin} --code ${code}${ca} --name 这台机器的名字`;
}

function renderClusterPair() {
  const box = $("clusterPairBox");
  const codeEl = $("clusterPairCode");
  const ttlEl = $("clusterPairTtl");
  const cmdEl = $("clusterPairCmd");
  if (!box || !codeEl || !ttlEl || !cmdEl) return;
  if (!S.clusterPair) { box.hidden = true; return; }
  const left = Math.max(0, Math.round((S.clusterPair.expires_at || 0) - Date.now() / 1000));
  if (!left) {
    box.hidden = true;
    S.clusterPair = null;
    return;
  }
  box.hidden = false;
  codeEl.textContent = S.clusterPair.code;
  ttlEl.textContent = `还剩 ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}，只能用一次`;
  cmdEl.textContent = clusterPairCommand(S.clusterPair.code);
}

function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename || "download.bin";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

async function clusterSaveSecurity() {
  const payload = {
    enabled: !!$("clusterTlsEnabled").checked,
    enforce: !!$("clusterTlsEnforce").checked,
    port: Number($("clusterTlsPort").value) || 9101,
  };
  const d = await api("/api/admin/cluster/security", {
    method: "PUT", body: JSON.stringify(payload),
  });
  S.clusterSecurity = d || {};
  renderClusterSecurity(S.clusterSecurity);
  if (S.clusterPair) renderClusterPair();
  uiToast(payload.enabled ? `mTLS 入口已开启（${payload.port}）` : "mTLS 入口已关闭");
}

async function clusterDownloadCa() {
  const { blob, filename } = await apiBlob("/api/admin/cluster/security/ca.pem");
  saveBlob(blob, filename || "workbench-agent-ca.pem");
  uiToast("CA 证书已下载，和代理脚本放同一目录");
}

function clusterCertBlob(b64) {
  const bin = atob(String(b64 || ""));
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
  return new Blob([bytes], { type: "application/zip" });
}

async function clusterDownloadCert(nodeId) {
  let res;
  try {
    res = await confirmDanger({
      operation: "cluster.node.certificate.issue",
      target_id: String(nodeId),
      toast: false,
    });
  } catch (e) {
    uiToast(e.message || "签发证书失败", "bad");
    return;
  }
  if (!res.confirmed) return;
  const out = res.result || {};
  if (!out.bundle_base64) {
    uiToast("证书包生成失败", "bad");
    return;
  }
  saveBlob(clusterCertBlob(out.bundle_base64), out.filename || `workbench-node-${nodeId}-cert.zip`);
  await loadClusterPage();
  uiToast("证书已下载；旧证书已失效，解压覆盖后重启代理", "good");
}

async function clusterRevokeCert(nodeId) {
  let res;
  try {
    res = await confirmDanger({
      operation: "cluster.node.certificate.revoke",
      target_id: String(nodeId),
      toast: false,
    });
  } catch (e) {
    uiToast(e.message || "吊销证书失败", "bad");
    return;
  }
  if (!res.confirmed) return;
  await loadClusterPage();
  uiToast("证书已吊销，节点需要重新签发才能上报", "good");
}

async function clusterMakeCode() {
  const d = await api("/api/admin/cluster/pairing", { method: "POST" });
  S.clusterPair = { code: d.code, expires_at: d.expires_at };
  renderClusterPair();
  if (S.clusterPairTimer) clearInterval(S.clusterPairTimer);
  S.clusterPairTimer = setInterval(renderClusterPair, 1000);
  uiToast("配对码已生成，10 分钟内有效");
}

async function clusterSaveNode() {
  const payload = {
    name: $("clusterNodeName").value.trim(),
    base_url: $("clusterNodeBase").value.trim(),
    api_key: $("clusterNodeKey").value.trim(),
    weight: Number($("clusterNodeWeight").value) || 1,
    max_concurrency: Number($("clusterNodeMax").value) || 4,
    note: $("clusterNodeNote").value.trim(),
    enabled: $("clusterNodeEnabled").checked,
  };
  if (!payload.name || !payload.base_url) throw new Error("机器名和地址不能为空");
  let node;
  if (S.clusterEditNode) {
    if (!payload.api_key) delete payload.api_key;
    const res = await api(`/api/admin/cluster/nodes/${S.clusterEditNode}`, { method: "PATCH", body: JSON.stringify(payload) });
    node = res.node;
    uiToast("节点已保存");
  } else {
    const res = await api("/api/admin/cluster/nodes", { method: "POST", body: JSON.stringify(payload) });
    node = res.node;
    uiToast("节点已加入，正在探测");
  }
  resetClusterNodeForm();
  await loadClusterPage();
  if (node && node.id) {
    api(`/api/admin/cluster/nodes/${node.id}/test`, { method: "POST" }).catch(() => {});
  }
}

async function clusterProbe() {
  const base = $("clusterNodeBase").value.trim();
  if (!base) throw new Error("先填节点地址");
  const res = await api("/api/admin/cluster/probe", {
    method: "POST",
    body: JSON.stringify({ base_url: base, api_key: $("clusterNodeKey").value.trim() }),
  });
  const box = $("clusterProbeResult");
  box.textContent = res.ok ? `连接成功 · ${res.latency_ms} ms · ${(res.models || []).length} 个模型` : `连接失败 · ${res.detail || ""}`;
  box.style.color = res.ok ? "#0f7b3f" : "#b03b3b";
}

async function clusterSavePool() {
  const name = $("clusterPoolName").value.trim();
  if (!name) throw new Error("统一模型名不能为空");
  const members = S.clusterMembers.filter((m) => Number(m.node_id) > 0 && String(m.remote_model || "").trim());
  if (!members.length) throw new Error("至少加一台成员机器，并填节点上的模型名");
  const payload = {
    name,
    strategy: $("clusterPoolStrategy").value,
    timeout: Number($("clusterPoolTimeout").value) || 30,
    retries: Number($("clusterPoolRetries").value) || 0,
    note: $("clusterPoolNote").value.trim(),
    members: members.map((m) => ({
      node_id: Number(m.node_id),
      remote_model: String(m.remote_model).trim(),
      weight: Number(m.weight) || 1,
    })),
  };
  if (S.clusterEditPool) {
    await api(`/api/admin/cluster/pools/${S.clusterEditPool}`, { method: "PATCH", body: JSON.stringify(payload) });
    uiToast("模型池已保存");
  } else {
    await api("/api/admin/cluster/pools", { method: "POST", body: JSON.stringify(payload) });
    uiToast("模型池已创建，池名已加入 /v1/models");
  }
  resetClusterPoolForm();
  await loadClusterPage();
}

function clusterFillNodeForm(node) {
  S.clusterEditNode = node.id;
  $("clusterNodeFormTitle").textContent = "编辑节点 · " + node.name;
  $("clusterNodeCancel").hidden = false;
  $("clusterNodeName").value = node.name || "";
  $("clusterNodeBase").value = node.base_url || "";
  $("clusterNodeKey").value = "";
  $("clusterNodeKey").placeholder = node.has_key ? `已保存 ${node.api_key_masked}，留空不改` : "API Key（本机服务通常留空）";
  $("clusterNodeWeight").value = String(node.weight || 1);
  $("clusterNodeMax").value = String(node.max_concurrency || 4);
  $("clusterNodeNote").value = node.note || "";
  $("clusterNodeEnabled").checked = !!node.enabled;
  $("clusterNodeFormPanel").scrollIntoView({ block: "start" });
}

function clusterFillPoolForm(pool) {
  S.clusterEditPool = pool.id;
  $("clusterPoolFormTitle").textContent = "编辑模型池 · " + pool.name;
  $("clusterPoolCancel").hidden = false;
  $("clusterPoolName").value = pool.name || "";
  $("clusterPoolStrategy").value = pool.strategy || "weighted_least";
  $("clusterPoolTimeout").value = String(pool.timeout || 30);
  $("clusterPoolRetries").value = String(pool.retries || 0);
  $("clusterPoolNote").value = pool.note || "";
  S.clusterMembers = (pool.members || []).map((m) => ({
    node_id: m.node_id, remote_model: m.remote_model, weight: m.weight || 1,
  }));
  renderClusterMembers();
  $("clusterPoolName").scrollIntoView({ block: "start" });
}


document.addEventListener("click", async (ev) => {
  if (!ev.target || ev.target.id !== "clusterPairCode") return;
  try {
    await navigator.clipboard.writeText(ev.target.textContent.trim());
    uiToast("配对码已复制");
  } catch {
    uiToast("复制失败，请手动选择文本", "bad");
  }
});


document.addEventListener("change", (ev) => {
  const row = ev.target.closest(".cluster-member-row");
  if (!row) return;
  const idx = Number(row.dataset.memberIdx);
  if (!S.clusterMembers[idx]) return;
  if (ev.target.matches("[data-member-node]")) {
    const nodeId = Number(ev.target.value);
    S.clusterMembers[idx].node_id = nodeId;
    const node = ((S.cluster && S.cluster.nodes) || []).find((n) => n.id === nodeId);
    const models = (node && node.models) || [];
    if (models.length && !models.includes(S.clusterMembers[idx].remote_model)) {
      S.clusterMembers[idx].remote_model = models[0];
      row.querySelector("[data-member-model]").value = models[0];
    }
  }
  if (ev.target.matches("[data-member-model]")) S.clusterMembers[idx].remote_model = ev.target.value.trim();
  if (ev.target.matches("[data-member-weight]")) S.clusterMembers[idx].weight = Number(ev.target.value) || 1;
});

document.addEventListener("input", (ev) => {
  const row = ev.target.closest(".cluster-member-row");
  if (!row) return;
  const idx = Number(row.dataset.memberIdx);
  if (!S.clusterMembers[idx]) return;
  if (ev.target.matches("[data-member-model]")) S.clusterMembers[idx].remote_model = ev.target.value;
  if (ev.target.matches("[data-member-weight]")) S.clusterMembers[idx].weight = Number(ev.target.value) || 1;
});

/* ---------------------------------------------------------------- 自定义技能 */
S.skillAdmin = null;
S.skillEdit = 0;
S.skillIcons = ["spark", "list", "translate", "edit", "code", "file", "plan"];
const SKILL_ICON_LABELS = { spark: "通用", list: "清单 / 总结", translate: "翻译", edit: "改写", code: "代码", file: "文件", plan: "规划" };

function fillSkillIconSelect() {
  const sel = $("esIcon");
  if (!sel) return;
  const current = sel.value || "spark";
  sel.innerHTML = S.skillIcons.map((k) => `<option value="${esc(k)}">${esc(SKILL_ICON_LABELS[k] || k)}</option>`).join("");
  sel.value = S.skillIcons.includes(current) ? current : "spark";
}

/* ---- ESM 兼容桥：迁移期把其它脚本还要按老名字调用的符号挂回 window ---- */
Object.assign(window, { clusterDefaultMember, clusterDownloadCa, clusterDownloadCert, clusterFillNodeForm, clusterFillPoolForm, clusterMakeCode, clusterPairCommand, clusterProbe, clusterRevokeCert, clusterSaveNode, clusterSavePool, clusterSaveSecurity, clusterShardRun, fillSkillIconSelect, loadClusterPage, renderClusterMembers, renderClusterPair, renderClusterPending, renderClusterSecurity, resetClusterNodeForm, resetClusterPoolForm });

export { SKILL_ICON_LABELS, clusterDefaultMember, clusterDownloadCa, clusterDownloadCert, clusterFillNodeForm, clusterFillPoolForm, clusterMakeCode, clusterNodeMetrics, clusterPairCommand, clusterProbe, clusterRevokeCert, clusterSaveNode, clusterSavePool, clusterSaveSecurity, clusterStatusBadge, clusterStrategyLabel, fillSkillIconSelect, loadClusterPage, renderClusterCards, renderClusterDistribution, renderClusterEntry, renderClusterMembers, renderClusterNodes, renderClusterPending, renderClusterPair, renderClusterPools, renderClusterSecurity, resetClusterNodeForm, resetClusterPoolForm };
