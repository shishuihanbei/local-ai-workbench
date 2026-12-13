/* 统一媒体卡片：图片 / 视频 / 音频 / 文件 / 生成中进度
   一条消息里所有生成产物都走这里，样式和交互只维护一份。 */
"use strict";
(function () {
  const KINDS = ["image", "video", "audio", "file"];
  const POLL_MS = 1500;
  const MAX_WAIT_MS = 20 * 60 * 1000;
  const DONE_STATUS = ["succeeded", "failed", "cancelled"];

  function kindOf(m) {
    const k = String((m && m.type) || "").toLowerCase();
    return KINDS.includes(k) ? k : "file";
  }

  function fmtSize(n) {
    const b = Number(n) || 0;
    if (!b) return "";
    if (b < 1024) return b + " B";
    if (b < 1024 * 1024) return (b / 1024).toFixed(1) + " KB";
    return (b / (1024 * 1024)).toFixed(1) + " MB";
  }

  function fmtDur(s) {
    const v = Number(s) || 0;
    if (!v) return "";
    const total = Math.round(v);
    const mm = Math.floor(total / 60);
    const ss = String(total % 60).padStart(2, "0");
    return mm ? `${mm}:${ss}` : `0:${ss}`;
  }

  function niceName(m) {
    const kind = kindOf(m);
    const raw = String((m && m.name) || "").trim();
    const fallback = { image: "图片", video: "视频", audio: "音频", file: "文件" }[kind];
    if (!raw) return fallback;
    // 站内文件是内容哈希名，对用户没意义，换成人类可读的默认名
    if (/^[a-f0-9]{16,}\./.test(raw)) return fallback;
    return raw;
  }

  function imageHtml(m) {
    const url = esc(m.url || "");
    const name = esc(niceName(m));
    return `<button type="button" class="msg-image media-image" data-img-preview="${url}" data-img-name="${name}" title="点击放大">
      <img src="${url}" alt="${name}" loading="lazy"></button>`;
  }

  function videoHtml(m) {
    const url = esc(m.url || "");
    const name = esc(niceName(m));
    const poster = m.preview ? ` poster="${esc(m.preview)}"` : "";
    const meta = [fmtDur(m.duration), fmtSize(m.size)].filter(Boolean).join(" · ");
    return `<figure class="media-card media-video">
      <video src="${url}"${poster} controls preload="metadata" playsinline></video>
      <figcaption><span class="media-name">${name}</span>${meta ? `<span class="media-meta">${esc(meta)}</span>` : ""}
        <a class="media-dl" href="${url}" download="${name}" title="下载">下载</a></figcaption>
    </figure>`;
  }

  function audioHtml(m) {
    const url = esc(m.url || "");
    const name = esc(niceName(m));
    const dur = fmtDur(m.duration);
    return `<div class="media-card media-audio">
      <div class="media-audio-head"><svg class="media-icon"><use href="#i-voice"/></svg>
        <span class="media-name">${name}</span>${dur ? `<span class="media-meta">${dur}</span>` : ""}
        <a class="media-dl" href="${url}" download="${name}" title="下载">下载</a></div>
      <audio src="${url}" controls preload="metadata"></audio>
    </div>`;
  }

  function fileHtml(m) {
    const url = esc(m.url || "");
    const name = esc(niceName(m));
    const size = fmtSize(m.size);
    return `<a class="media-card media-file" href="${url}" download="${name}">
      <svg class="media-icon"><use href="#i-file"/></svg>
      <span class="media-name">${name}</span>${size ? `<span class="media-meta">${size}</span>` : ""}</a>`;
  }

  function cardHtml(m) {
    if (!m || !m.url) return "";
    const kind = kindOf(m);
    if (kind === "image") return imageHtml(m);
    if (kind === "video") return videoHtml(m);
    if (kind === "audio") return audioHtml(m);
    return fileHtml(m);
  }

  function holder(html) {
    const wrap = document.createElement("div");
    wrap.innerHTML = html;
    return wrap.firstElementChild;
  }

  /* 插到气泡里：图片紧跟文字，视频/音频/文件接在后面，保持阅读顺序 */
  function append(row, items) {
    const list = (items || []).filter((m) => m && m.url);
    if (!row || !list.length) return;
    const seen = row._mediaKeys || (row._mediaKeys = new Set());
    const fresh = [];
    list.forEach((m) => {
      const key = (m.type || "") + "|" + m.url;
      if (!seen.has(key)) { seen.add(key); fresh.push(m); }
    });
    if (!fresh.length) return;
    let box = $(".msg-media", row);
    if (!box) {
      box = document.createElement("div");
      box.className = "msg-media";
      const textEl = $(".msg-text", row);
      if (textEl) textEl.after(box);
      else if ($(".body", row)) $(".body", row).insertBefore(box, $(".msg-actions", row));
      else $(".bubble", row).appendChild(box);
    }
    box.insertAdjacentHTML("beforeend", fresh.map(cardHtml).join(""));
  }

  function pendingHtml(job) {
    const kindLabel = { video: "视频", audio: "语音", image: "图片" }[job.kind] || "内容";
    const pct = Math.max(0, Math.min(100, Number(job.progress) || 0));
    return `<div class="media-card media-pending" data-job="${esc(job.id)}">
      <div class="media-pending-head"><span class="media-spin"></span>
        <b>正在生成${kindLabel}</b><span class="media-pct">${pct}%</span></div>
      <div class="media-bar"><i style="width:${pct}%"></i></div>
      <div class="media-stage">${esc(job.stage || "排队中")}</div>
    </div>`;
  }

  function failHtml(job) {
    return `<div class="media-card media-pending media-failed" data-job="${esc(job.id)}">
      <div class="media-pending-head"><b>生成失败</b></div>
      <div class="media-stage">${esc(job.error || "未知原因")}</div>
      <div class="media-actions">
        <button type="button" class="media-btn" data-job-retry="${esc(job.id)}">重试</button>
        <button type="button" class="media-btn ghost" data-job-drop="${esc(job.id)}">删除</button>
      </div>
    </div>`;
  }

  function swap(oldNode, html) {
    const node = holder(html);
    if (oldNode && oldNode.parentNode) oldNode.parentNode.replaceChild(node, oldNode);
    return node;
  }

  /* 按任务状态改写卡片；返回新的节点引用，供轮询继续使用 */
  function paint(node, job, row) {
    if (!node) return null;
    if (job.status === "succeeded") {
      const wrap = document.createElement("div");
      wrap.className = "msg-media";
      wrap.innerHTML = (job.media || []).map(cardHtml).join("");
      if (node.parentNode) node.parentNode.replaceChild(wrap, node);
      return wrap;
    }
    if (job.status === "failed" || job.status === "cancelled") {
      const fresh = swap(node, failHtml(job));
      bindActions(fresh, row);
      return fresh;
    }
    const pct = Math.max(0, Math.min(100, Number(job.progress) || 0));
    const bar = $(".media-bar i", node);
    const pctEl = $(".media-pct", node);
    const stage = $(".media-stage", node);
    if (bar) bar.style.width = pct + "%";
    if (pctEl) pctEl.textContent = pct + "%";
    if (stage && job.stage) stage.textContent = job.stage;
    return node;
  }

  function bindActions(box, row) {
    if (!box || box._bound) return;
    box._bound = true;
    const retry = $("[data-job-retry]", box);
    const drop = $("[data-job-drop]", box);
    if (retry) {
      retry.addEventListener("click", async () => {
        retry.disabled = true;
        try {
          const job = await api(`/api/media/jobs/${retry.dataset.jobRetry}/retry`, { method: "POST" });
          const node = holder(pendingHtml(job));
          box.replaceWith(node);
          const box2 = $(".msg-media", row);
          if (box2) box2.appendChild(node);
          track(job.id, row, node);
        } catch (e) {
          retry.disabled = false;
          toast(e.message || "重试失败");
        }
      });
    }
    if (drop) {
      drop.addEventListener("click", () => {
        api(`/api/media/jobs/${drop.dataset.jobDrop}`, { method: "DELETE" }).catch(() => {});
        box.remove();
      });
    }
  }

  /* 轮询任务直到结束；页面关掉就自然停止，不消耗后台资源 */
  async function track(jobId, row, node) {
    let box = node || (row ? $(`.media-pending[data-job="${jobId}"]`, row) : null) ||
              document.querySelector(`.media-pending[data-job="${jobId}"]`);
    if (box) bindActions(box, row);
    const started = Date.now();
    while (Date.now() - started < MAX_WAIT_MS) {
      await new Promise((r) => setTimeout(r, POLL_MS));
      if (!box || !document.body.contains(box)) {
        box = document.querySelector(`.media-pending[data-job="${jobId}"]`);
        if (!box) return;
      }
      try {
        const job = await api(`/api/media/jobs/${jobId}`);
        box = paint(box, job, row) || box;
        if (DONE_STATUS.includes(job.status)) return;
      } catch (e) {
        if (e && e.status === 404) {
          swap(box, `<div class="media-card media-failed"><div class="media-stage">任务已失效，请重新提交</div></div>`);
          return;
        }
      }
    }
    if (box) swap(box, `<div class="media-card media-failed"><div class="media-stage">等待超时，请到生成记录里查看</div></div>`);
  }

  /* 提交视频：先插一张进度卡再轮询，返回任务供调用方做后续动作 */
  async function submitVideo(body, row) {
    const job = await api("/api/media/video", { method: "POST", body });
    if (row) {
      let box = $(".msg-media", row);
      if (!box) {
        box = document.createElement("div");
        box.className = "msg-media";
        const textEl = $(".msg-text", row);
        if (textEl) textEl.after(box);
        else $(".bubble", row).appendChild(box);
      }
      const node = holder(pendingHtml(job));
      box.appendChild(node);
      track(job.id, row, node);
    }
    return job;
  }

  async function submitAudio(body, row) {
    const job = await api("/api/media/audio", { method: "POST", body });
    if (row && job.media) append(row, job.media);
    return job;
  }

  /* ---------------------------------------------------------------- 生成入口 */

  /* 给生成结果单开一条消息卡：头像、作者和后续动作都跟普通回答一致 */
  function resultRow(title) {
    $("#welcome").hidden = true;
    const row = document.createElement("div");
    row.className = "msg msg-assistant";
    row.innerHTML = `<div class="msg-avatar">AI</div><div class="body">
      <div class="msg-author"><b>${esc(title || "生成结果")}</b></div>
      <div class="msg-text" hidden></div></div>`;
    $("#messages").appendChild(row);
    scrollBottom(true);
    return row;
  }

  function closeDialog() {
    const old = document.querySelector(".media-dialog-mask");
    if (old) old.remove();
  }

  function dialogShell(title, inner) {
    closeDialog();
    const mask = document.createElement("div");
    mask.className = "media-dialog-mask";
    mask.innerHTML = `<div class="media-dialog" role="dialog" aria-label="${esc(title)}">
      <div class="media-dialog-head"><b>${esc(title)}</b>
        <button type="button" class="media-dialog-x" data-close aria-label="关闭"><svg viewBox="0 0 24 24" aria-hidden="true"><use href="#i-close"/></svg></button></div>
      ${inner}</div>`;
    mask.addEventListener("click", (ev) => {
      if (ev.target === mask || ev.target.closest("[data-close]")) closeDialog();
    });
    document.body.appendChild(mask);
    return mask;
  }

  function openVideoDialog() {
    const mask = dialogShell("生成视频", `
      <textarea class="media-dialog-text" rows="4" placeholder="画面描述：主体、动作、镜头、光线、风格；可写“无字幕无水印无 logo”"></textarea>
      <div class="media-dialog-row">
        <label>时长（秒）<input type="number" class="media-seconds" value="5" min="1" max="60"></label>
        <label>画面比例<select class="media-size">
          <option value="1280x720">横屏 16:9</option>
          <option value="720x1280">竖屏 9:16</option>
          <option value="1024x1024">方形 1:1</option>
        </select></label>
      </div>
      <div class="media-dialog-actions">
        <button type="button" class="media-btn ghost" data-close>取消</button>
        <button type="button" class="media-btn" data-go>开始生成</button>
      </div>`);
    const ta = $(".media-dialog-text", mask);
    ta.focus();
    $("[data-go]", mask).addEventListener("click", async (ev) => {
      const prompt = ta.value.trim();
      if (!prompt) return toast("先写一句画面描述");
      ev.target.disabled = true;
      try {
        const row = resultRow("视频生成");
        closeDialog();
        await submitVideo({
          prompt,
          seconds: Number($(".media-seconds", mask).value) || 5,
          size: $(".media-size", mask).value,
          conversation_id: (S.cid || 0),
        }, row);
      } catch (e) {
        ev.target.disabled = false;
        toast(e.message || "提交失败");
      }
    });
  }

  async function openVoiceDialog() {
    let voices = [];
    try {
      const info = await api("/api/media/providers");
      voices = (info.audio && info.audio.voices) || [];
    } catch (e) { voices = []; }
    const groups = {};
    voices.forEach((v) => { (groups[v.group] = groups[v.group] || []).push(v); });
    const options = Object.keys(groups).map((g) => `<optgroup label="${esc(g)}">${
      groups[g].map((v) => `<option value="${esc(v.value)}">${esc(v.name)}</option>`).join("")
    }</optgroup>`).join("");
    const mask = dialogShell("文字转语音", `
      <textarea class="media-dialog-text" rows="5" placeholder="要念的文本，最长 2000 字"></textarea>
      <div class="media-dialog-row"><label>音色<select class="media-voice">${options}</select></label></div>
      <div class="media-dialog-actions">
        <button type="button" class="media-btn ghost" data-close>取消</button>
        <button type="button" class="media-btn" data-go>开始合成</button>
      </div>`);
    const ta = $(".media-dialog-text", mask);
    ta.focus();
    $("[data-go]", mask).addEventListener("click", async (ev) => {
      const text = ta.value.trim();
      if (!text) return toast("先写点要念的内容");
      ev.target.disabled = true;
      try {
        const row = resultRow("语音合成");
        closeDialog();
        await submitAudio({ text, voice: $(".media-voice", mask).value,
                            conversation_id: (S.cid || 0) }, row);
      } catch (e) {
        ev.target.disabled = false;
        toast(e.message || "合成失败");
      }
    });
  }

  window.MediaUI = { cardHtml, append, pendingHtml, track, paint, submitVideo, submitAudio,
                     openVideoDialog, openVoiceDialog, resultRow,
                     kindOf, fmtDur, fmtSize };
})();
