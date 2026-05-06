let sessionId = null;
let toastTimer = null;

/** 灵犀：单场正文按约 400 字滑动分屏（与后端分页、流程图节点一致） */
const VIEW_MAX_CHARS = 400;
let viewChunks = [""];
let viewIndex = 0;
let lastViewBeatKey = "";
/** 与「上一屏」是否可跨场回退有关（由 renderState 同步） */
let lastBeatIndex = 0;
let lastTotalBeats = 0;
let lastStateEnded = false;
let lastPaused = false;
/** 信任度档位选择防抖写入服务器 */
let trustDimSaveTimer = null;
/** 最近一次本地上传的文件名；用于工具栏高亮与文案 */
let lastUploadFilename = null;
/** 防止「初始化 load sample」与「上传剧本」并发时，晚到的 sample 覆盖上传会话 */
let sessionOpEpoch = 0;
/** 用户已成功上传过剧本时，启动流程不再用 sample 覆盖当前会话 */
let hasSuccessfulUploadSession = false;
/** 与 /api/config 同步；DeepSeek 仅在手点「DeepSeek 增强」时调用（已存剧本重开不会自动建树模型调用） */
let deepseekConfiguredFlag = false;
/** 剧情树 Mermaid 渲染代数：快速切换会话时丢弃过期异步结果 */
let narrativeChartGen = 0;
let mermaidLoadPromise = null;
let mermaidInitialized = false;
/** 用于「世界线」氛围：信任支切换时轻微震动正文窗 */
let lastVariantTrusted = null;
let prevSessionIdForWorldline = null;
/** 用于正文顶栏「正在讲述……」上下文行 */
let lastSessionStateSnapshot = null;
/** 信道输入框轮换的张力开头 */
const WHISPER_STARTERS = [
  "小心，那个地方……",
  "其实，我是……",
  "别回头，你听——",
  "有一句话，我犹豫了很久……",
  "你还记得吗，那次……",
];
/** Mermaid `click`：分页节点 → 场次+屏；剧情树节点 → 场次 */
window.__narrativeBeatByNodeId = Object.create(null);
window.__narrativePageByNodeId = Object.create(null);
window.__narrativeFlowClick = function (nodeId) {
  const pg = window.__narrativePageByNodeId && window.__narrativePageByNodeId[nodeId];
  if (pg && typeof pg.beat_index === "number") {
    if (!sessionId) {
      showToast("会话未就绪。", "warn", 3500);
      return;
    }
    void goToPageIndex(pg.beat_index, pg.chunk_index);
    return;
  }
  const bi = window.__narrativeBeatByNodeId && window.__narrativeBeatByNodeId[nodeId];
  if (typeof bi !== "number") return;
  if (!sessionId) {
    showToast("会话未就绪，无法跳转场次。", "warn", 3500);
    return;
  }
  void goToBeatIndex(bi);
};
function formatBytes(n) {
  const x = Number(n) || 0;
  if (x < 1024) return x + " B";
  if (x < 1048576) return (x / 1024).toFixed(1) + " KB";
  return (x / 1048576).toFixed(1) + " MB";
}

function parseBootSavedScripts() {
  const node = document.getElementById("boot-saved-scripts-json");
  if (!node || !node.textContent) return [];
  try {
    const j = JSON.parse(node.textContent);
    return Array.isArray(j.uploads) ? j.uploads : [];
  } catch {
    return [];
  }
}

function fillUploadRecordsList(ups, st, statusLine) {
  const list = el("upload-records-list");
  if (!list || !st) return;
  list.innerHTML = "";
  st.textContent = statusLine || "";
  if (!ups.length) {
    if (!statusLine) st.textContent = "暂无已保存的上传文件；上传成功后会出现在此列表。";
    return;
  }
  ups.forEach((u) => {
    const li = document.createElement("li");
    const nameBtn = document.createElement("button");
    nameBtn.type = "button";
    nameBtn.className = "linklike";
    nameBtn.textContent = u.display_name || u.file_name || "（未命名）";
    nameBtn.title = "点击复制相对路径：" + (u.rel_path || "");
    nameBtn.addEventListener("click", () => {
      const p = String(u.rel_path || "");
      if (navigator.clipboard && navigator.clipboard.writeText) {
        void navigator.clipboard.writeText(p).then(
          () => showToast("已复制：" + p, "ok", 3800),
          () => showToast(p, "ok", 6000)
        );
      } else {
        showToast(p, "ok", 6000);
      }
    });
    const openBtn = document.createElement("button");
    openBtn.type = "button";
    openBtn.className = "btn btn-open-saved";
    openBtn.textContent = "打开";
    openBtn.title = "从磁盘重新载入该剧本（新会话）";
    openBtn.addEventListener("click", () => void openSavedScript(u.rel_path, u.display_name || u.file_name));
    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn ghost btn-delete-saved";
    delBtn.textContent = "删除";
    delBtn.title = "从本机删除该文件（不可恢复）";
    delBtn.addEventListener("click", () => void deleteSavedScript(u.rel_path, u.display_name || u.file_name));
    const meta = document.createElement("span");
    meta.className = "upload-records-meta";
    meta.textContent = (u.mtime_iso || "") + " · " + formatBytes(u.size_bytes);
    li.appendChild(nameBtn);
    li.appendChild(openBtn);
    li.appendChild(delBtn);
    li.appendChild(meta);
    list.appendChild(li);
  });
}

async function apiPostJson(path, bodyObj) {
  const url =
    typeof location !== "undefined" && location.href
      ? new URL(path, location.href).href
      : path;
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(bodyObj || {}),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let msg = formatApiError(data, res);
    if (res.status === 404 && String(path).startsWith("/api")) {
      const origin =
        typeof location !== "undefined" && location.origin && location.origin !== "null"
          ? location.origin
          : "http://127.0.0.1:8765";
      const backendHint =
        msg && msg !== "Not Found" && msg !== res.statusText ? `\n\n后端说明：${msg}` : "";
      msg =
        `接口返回 404（Not Found）。请确认是用「python run.py」启动后，浏览器地址栏打开终端里打印的地址（一般为 ${origin}），且已重启过旧进程。` +
        backendHint +
        (backendHint.includes("会话不存在") || backendHint.includes("过期")
          ? "\n\n提示：会话仅在服务端内存中有效；一旦关掉后端或进程重启，请重新「载入剧本/上传」再操作。"
          : "");
    }
    throw new Error(msg);
  }
  return data;
}

async function refreshUploadRecords() {
  const list = el("upload-records-list");
  const st = el("upload-records-status");
  if (!list || !st) return;
  if (typeof location !== "undefined" && location.protocol === "file:") {
    st.textContent =
      "当前是本地文件 (file://)，无法请求接口。请在文件夹 h:\\demo_tengxun 下运行 python run.py，再用浏览器打开终端里显示的 http://127.0.0.1:端口（不要用双击打开 html）。";
    list.innerHTML = "";
    return;
  }

  const bootUps = parseBootSavedScripts();
  if (bootUps.length) {
    fillUploadRecordsList(
      bootUps,
      st,
      "共 " + bootUps.length + " 条（来自首页内嵌数据；正在尝试与服务器同步…）"
    );
  }

  try {
    let j;
    try {
      j = await apiGet("/api/saved-scripts");
    } catch (e1) {
      if (String(e1.message || "").includes("404")) {
        try {
          j = await apiGet("/api/uploads");
        } catch (e2) {
          throw e2;
        }
      } else {
        throw e1;
      }
    }
    const ups = j.uploads || [];
    fillUploadRecordsList(ups, st, "共 " + ups.length + " 条（已与服务器同步）。");
  } catch (e) {
    if (bootUps.length) {
      st.textContent =
        "服务器列表接口不可用（" +
        String(e.message).replace(/\s+/g, " ").slice(0, 200) +
        "）。上方列表来自打开页面时的内嵌数据，一般仍可用；点「打开」同样需要当前地址下的后端。请关闭旧终端后重新执行 python run.py 并强制刷新本页 (Ctrl+F5)。";
    } else {
      st.textContent = "上传记录加载失败：" + String(e.message);
    }
  }
}

async function deleteSavedScript(relPath, displayName) {
  const rel = String(relPath || "").trim();
  if (!rel) return;
  const name = displayName || rel.split("/").pop() || rel;
  if (!confirm("确定从本机删除该剧本吗？\n\n" + name + "\n\n不可恢复（含同名的剧情树缓存 .narrative.json）。")) return;
  try {
    try {
      await apiPostJson("/api/saved-scripts/delete", { rel_path: rel });
    } catch (e1) {
      if (String(e1.message || "").includes("404")) {
        await apiPostJson("/api/uploads/delete", { rel_path: rel });
      } else {
        throw e1;
      }
    }
    showToast("已删除：" + name, "ok", 4000);
    void refreshUploadRecords();
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  }
}

/** 从 data/uploads/ 重新打开已保存剧本（重启后恢复游玩用） */
async function openSavedScript(relPath, displayName) {
  const rel = String(relPath || "").trim();
  if (!rel) return;
  try {
    sessionOpEpoch++;
    setFlash("", "");
    showToast("正在从本机打开剧本…", "warn", 3200);
    const data = await apiPostJson("/api/session/load-from-saved", { rel_path: rel });
    hasSuccessfulUploadSession = true;
    sessionOpEpoch++;
    lastUploadFilename = displayName || rel.split("/").pop() || "script.txt";
    renderState(data);
    setScriptSourceUI("upload", lastUploadFilename);
    showToast("已从本机重新载入剧本。", "ok", 4000);
    void refreshUploadRecords();
  } catch (e) {
    const msg = String(e.message);
    showToast(msg, "err", 7000);
    setFlash(msg, "err");
  }
}

function simpleHash(s) {
  const str = s || "";
  let h = 0;
  for (let i = 0; i < str.length; i++) {
    h = (Math.imul(31, h) + str.charCodeAt(i)) | 0;
  }
  return String(h);
}

function beatKey(sid, idx, body) {
  return `${sid}|${idx}|${simpleHash(body || "")}`;
}

function lastSentenceBreakPos(slice) {
  let last = -1;
  const seps = "。！？\n；;";
  for (let i = 0; i < slice.length; i++) {
    if (seps.includes(slice[i])) last = i + 1;
  }
  return last;
}

function splitIntoWindows(text, maxChars) {
  const t = (text || "").replace(/\r\n/g, "\n");
  if (!t) return [""];
  if (t.length <= maxChars) return [t];
  const out = [];
  let start = 0;
  while (start < t.length) {
    let end = Math.min(start + maxChars, t.length);
    if (end < t.length) {
      const slice = t.slice(start, end);
      const br = lastSentenceBreakPos(slice);
      if (br > 0) end = start + br;
      else end = start + maxChars;
    }
    if (end <= start) end = Math.min(start + maxChars, t.length);
    const piece = t.slice(start, end).trim();
    if (piece) out.push(piece);
    start = end;
    while (start < t.length && /\s/.test(t[start])) start++;
  }
  return out.length ? out : [t.slice(0, maxChars)];
}

function deriveWorkDisplayName(data) {
  if (!data || typeof data !== "object") return "未绑定作品";
  const rel = data.upload_saved_rel_path;
  if (rel && typeof rel === "string") {
    const norm = rel.replace(/\\/g, "/").replace(/^\/+/, "");
    const parts = norm.split("/").filter(Boolean);
    const uidx = parts.indexOf("uploads");
    if (uidx >= 0 && parts[uidx + 1]) return parts[uidx + 1];
    if (parts.length >= 2) return parts[parts.length - 2];
  }
  const ssl = el("script-source-label");
  if (ssl && ssl.textContent) {
    const t = ssl.textContent.replace(/^当前：\s*/, "").trim();
    if (t) return t;
  }
  return "未绑定作品";
}

function updateBeatContextRail() {
  const line = el("beat-context-line");
  if (!line) return;
  if (!lastSessionStateSnapshot) {
    line.textContent = "";
    return;
  }
  const data = lastSessionStateSnapshot;
  const work = deriveWorkDisplayName(data);
  const ended = data.ended || !data.current_beat;
  if (ended) {
    line.textContent = `正在讲述：${work} · 全文已至终幕`;
    return;
  }
  const bi = typeof data.beat_index === "number" ? data.beat_index + 1 : 1;
  const tb = typeof data.total_beats === "number" && data.total_beats > 0 ? data.total_beats : "—";
  const total = Math.max(1, viewChunks.length);
  const ci = Math.min(viewIndex + 1, total);
  line.textContent = `正在讲述：${work} · 第 ${bi}/${tb} 场 · 第 ${ci}/${total} 屏`;
}

function updateViewportUI() {
  const pre = el("beat-body");
  const ind = el("view-indicator");
  const prevBtn = el("btn-view-prev");
  const nextBtn = el("btn-view-next");
  if (!pre) return;
  const total = Math.max(1, viewChunks.length);
  viewIndex = Math.max(0, Math.min(viewIndex, total - 1));
  pre.textContent = viewChunks[viewIndex] || "";
  if (ind) {
    ind.textContent = `第 ${viewIndex + 1}/${total} 屏`;
    ind.title = `本场第 ${viewIndex + 1}/${total} 屏 · 约 ${VIEW_MAX_CHARS} 字一屏（按句切分）`;
  }
  const canPrevChunk = viewIndex > 0;
  const canPrevBeat =
    !!sessionId &&
    !lastPaused &&
    lastTotalBeats > 0 &&
    (lastBeatIndex > 0 || lastStateEnded);
  if (prevBtn) prevBtn.disabled = !(canPrevChunk || (viewIndex <= 0 && canPrevBeat));
  if (nextBtn) nextBtn.disabled = !!lastStateEnded;
  updateBeatContextRail();
}

async function goViewPrev() {
  if (viewIndex > 0) {
    viewIndex -= 1;
    updateViewportUI();
    return;
  }
  if (!sessionId) return;
  const canPrevBeat = !lastPaused && lastTotalBeats > 0 && (lastBeatIndex > 0 || lastStateEnded);
  if (!canPrevBeat) {
    showToast("已在本场第一屏，且没有更早的场次可回退。", "warn", 3800);
    return;
  }
  try {
    const data = await api("/api/session/" + sessionId + "/prev", { method: "POST" });
    renderState(data, { preserveFlash: true, viewAnchor: "last" });
  } catch (e) {
    setFlash(String(e.message), "err");
  }
}

async function goViewNext() {
  if (viewIndex < viewChunks.length - 1) {
    viewIndex += 1;
    updateViewportUI();
    return;
  }
  if (!sessionId) return;
  try {
    const data = await api("/api/session/" + sessionId + "/next", { method: "POST" });
    renderState(data);
  } catch (e) {
    setFlash(String(e.message), "err");
  }
}

function onGlobalNavKey(ev) {
  const tag = (ev.target && ev.target.tagName) || "";
  if (tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT") return;
  if (ev.key === "ArrowUp") {
    ev.preventDefault();
    void goViewPrev();
  } else if (ev.key === "ArrowDown") {
    ev.preventDefault();
    goViewNext();
  }
}

function formatApiError(data, res) {
  const d = data && data.detail;
  if (Array.isArray(d)) {
    return d
      .map((x) => (typeof x === "object" && x !== null ? x.msg || x.message || JSON.stringify(x) : String(x)))
      .filter(Boolean)
      .join("；");
  }
  if (typeof d === "string") return d;
  if (d && typeof d === "object") return JSON.stringify(d);
  return (data && data.message) || res.statusText || "请求失败";
}

/** GET 请求：不附带 application/json，避免少数环境下对 GET 的兼容问题；URL 与当前页同源。 */
async function apiGet(path) {
  const url =
    typeof location !== "undefined" && location.href
      ? new URL(path, location.href).href
      : path;
  const res = await fetch(url, {
    method: "GET",
    headers: { Accept: "application/json" },
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let msg = formatApiError(data, res);
    if (res.status === 404 && String(path).startsWith("/api")) {
      const origin =
        typeof location !== "undefined" && location.origin && location.origin !== "null"
          ? location.origin
          : "http://127.0.0.1:8765";
      msg =
        `接口返回 404（Not Found）。常见原因：① 页面不是由本项目的 FastAPI 提供（静态预览、Live Server、只打开磁盘上的 html 等）；② 后端仍是旧进程，不含当前接口。\n\n请在项目根目录执行：python run.py，用浏览器打开终端里打印的地址（一般为 ${origin}，端口以终端为准）。若服务已在跑，请关掉旧进程后重新执行一次 python run.py。`;
    }
    throw new Error(msg);
  }
  return data;
}

async function api(path, options = {}) {
  const url =
    typeof location !== "undefined" && location.href
      ? new URL(path, location.href).href
      : path;
  const method = String(options.method || "GET").toUpperCase();
  const hasBodyKey = Object.prototype.hasOwnProperty.call(options, "body");
  const body =
    hasBodyKey
      ? options.body
      : method !== "GET" && method !== "HEAD" && method !== "DELETE"
        ? "{}"
        : undefined;
  const hdrs = { ...(options.headers || {}) };
  if (
    body !== undefined &&
    body !== null &&
    typeof body === "string" &&
    hdrs["Content-Type"] == null &&
    hdrs["content-type"] == null
  ) {
    hdrs["Content-Type"] = "application/json";
  }
  const res = await fetch(url, {
    ...options,
    headers: hdrs,
    body,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let msg = formatApiError(data, res);
    if (res.status === 404 && String(path).startsWith("/api")) {
      const origin =
        typeof location !== "undefined" && location.origin && location.origin !== "null"
          ? location.origin
          : "http://127.0.0.1:8765";
      const pathHint = String(path).includes("/prev")
        ? "（本次请求含「上一屏」跨场回退接口 /prev，旧版后端没有该路由时会 404。）"
        : "";
      msg =
        `接口返回 404（Not Found）。${pathHint}常见原因：① 页面不是由本项目的 FastAPI 提供（静态预览、Live Server、只打开磁盘上的 html 等）；② 后端仍是旧进程，不含当前前端所需的接口（例如「上一屏」的 .../prev、DeepSeek 网页保存等）。\n\n请在项目根目录执行：python run.py，用浏览器打开与当前页同一地址（一般为 ${origin}，端口以终端输出为准）。若服务已在跑，请关掉旧进程后重新执行一次 python run.py。`;
    }
    throw new Error(msg);
  }
  return data;
}

function showToast(text, kind, ms = 4200) {
  const box = document.getElementById("app-toast");
  if (!box) return;
  box.textContent = text;
  box.className = "app-toast visible " + (kind || "");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    box.classList.remove("visible");
  }, ms);
}

function el(id) {
  return document.getElementById(id);
}

/** 剧本来源展示：上传成功高亮上传按钮；占位引导不高亮 */
function setScriptSourceUI(mode, uploadName) {
  const zone = el("script-upload-zone");
  const label = el("script-source-label");
  if (!zone || !label) return;
  zone.classList.toggle("is-active", mode === "upload");
  if (mode === "upload" && uploadName) {
    label.textContent = "当前：" + uploadName;
  } else if (mode === "sample") {
    label.textContent = "请上传 .txt（当前为占位引导）";
  } else {
    label.textContent = "";
  }
}

function buildTreeLi(node, beatIndex, ended) {
  const li = document.createElement("li");
  const kind = (node.kind || "beat").replace(/[^a-z0-9_]/gi, "_");
  li.className = "tree-li tree-kind-" + kind;
  const bi = typeof node.beat_index === "number" ? node.beat_index : null;
  const cur = bi !== null && bi === beatIndex && !ended;
  if (cur) li.classList.add("is-current");
  const span = document.createElement("span");
  span.className = "tree-label";
  span.textContent = node.label || node.id || "—";
  li.appendChild(span);
  if (bi !== null && sessionId) {
    li.classList.add("tree-li-jumpable");
    li.title = "单击跳转到第 " + (bi + 1) + " 场";
    li.addEventListener("click", (e) => {
      e.stopPropagation();
      void goToBeatIndex(bi);
    });
  }
  const kids = node.children;
  if (kids && kids.length) {
    const ul = document.createElement("ul");
    ul.className = "tree-ul";
    kids.forEach((ch) => ul.appendChild(buildTreeLi(ch, beatIndex, ended)));
    li.appendChild(ul);
  }
  return li;
}

function mountListTreeFallback(host, tree, beatIndex, ended) {
  host.innerHTML = "";
  const ul = document.createElement("ul");
  ul.className = "tree-ul";
  ul.appendChild(buildTreeLi(tree, beatIndex, ended));
  host.appendChild(ul);
}

function mountPageListFallback(host, pages, beatIndex, chunkIndex) {
  host.innerHTML = "";
  if (!pages || !pages.length) {
    const p = document.createElement("p");
    p.className = "hint";
    p.textContent = "暂无分页列表。";
    host.appendChild(p);
    return;
  }
  const ul = document.createElement("ul");
  ul.className = "tree-ul";
  pages.forEach((p) => {
    const li = document.createElement("li");
    li.className = "tree-li tree-kind-beat";
    const bi = typeof p.beat_index === "number" ? p.beat_index : 0;
    const ci = typeof p.chunk_index === "number" ? p.chunk_index : 0;
    if (bi === beatIndex && ci === chunkIndex) li.classList.add("is-current");
    const span = document.createElement("span");
    span.className = "tree-label";
    span.textContent = flowPageStoryLine(p);
    li.appendChild(span);
    if (sessionId) {
      li.classList.add("tree-li-jumpable");
      li.title = "第 " + (bi + 1) + " 场第 " + (ci + 1) + " 屏 — 点击左侧跳转到该屏正文";
      li.addEventListener("click", (e) => {
        e.stopPropagation();
        void goToPageIndex(bi, ci);
      });
    }
    ul.appendChild(li);
  });
  host.appendChild(ul);
}

/** Mermaid 节点文案：单行、去控制字符、截断 */
function sanitizeFlowLabel(s, maxLen) {
  const cap = typeof maxLen === "number" ? maxLen : 56;
  let t = String(s || "")
    .replace(/[\r\n\t]+/g, " ")
    .replace(/["`]/g, "'")
    .trim();
  if (!t) return "—";
  if (t.length > cap) t = t.slice(0, Math.max(0, cap - 1)) + "…";
  return t;
}

/**
 * 流程图节点用两行展示，减少单行的「一条横线」过长与截断；优先在标点处断行，便于以后分支并排时阅读。
 * 返回可置于 Mermaid `["..."]` / `{"..."}` 内的文本（已含换行转义，勿再包一层会吞掉 \n 的处理）。
 */
function toMermaidTwoLineLabel(s, options) {
  const o = options || {};
  const L1 = o.line1 != null ? o.line1 : 20;
  const L2 = o.line2 != null ? o.line2 : 20;
  const maxTotal = o.maxTotal != null ? o.maxTotal : L1 + L2;
  let t = String(s || "")
    .replace(/[\r\n\t]+/g, " ")
    .replace(/["`]/g, "'")
    .trim();
  if (!t) return "—\n";
  if (t.length > maxTotal) t = t.slice(0, maxTotal - 1) + "…";
  if (t.length <= L1) {
    const mid = Math.max(1, Math.ceil(t.length / 2));
    return t.slice(0, mid) + "\n" + t.slice(mid);
  }
  const seps = "，。；、：！？";
  let br = -1;
  const lo = Math.max(3, Math.min(L1, t.length - 2));
  const hi = Math.min(t.length - 2, L1 + 10);
  for (let i = hi; i >= lo; i--) {
    if (seps.includes(t[i])) {
      br = i + 1;
      break;
    }
  }
  if (br < 0) br = L1;
  let a = t.slice(0, br).trim();
  let b = t.slice(br).trim();
  if (a.length > L1) a = a.slice(0, L1 - 1) + "…";
  if (b.length > L2) b = b.slice(0, L2 - 1) + "…";
  if (!b) b = "…";
  return a + "\n" + b;
}

/** 与后端摘要清洗一致：去掉干扰阅读的括注 */
function cleanFlowDisplayText(s) {
  return String(s || "")
    .replace(/（剧中人）/g, "")
    .replace(/\(剧中人\)/g, "")
    .replace(/（旁白）/g, "")
    .replace(/\(旁白\)/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

function isLocationPlaceholderSummary(s) {
  const t = String(s || "").trim();
  if (!t) return true;
  return /^第\s*\d+\s*场[\s·]*第\s*\d+\s*屏$/.test(t) || /^第\d+场·第\d+屏$/.test(t);
}

/** 剧情递进区主文案：以本屏剧情梗概为主；仅占位时退回正文节选 */
function flowPageStoryLine(p) {
  if (!p || typeof p !== "object") return "—";
  const sum = cleanFlowDisplayText(p.summary || "");
  const sn = cleanFlowDisplayText(p.snippet || "");
  const ex = cleanFlowDisplayText(p.excerpt || "");
  if (sum && !isLocationPlaceholderSummary(sum)) return sanitizeFlowLabel(sum, 120);
  const fallback = sn || ex;
  return sanitizeFlowLabel(fallback || "—", 120);
}

/** 对话对象列表与卡片：展示模型/会话返回的 name（仅去掉「（剧中人）」等身份括注，不做叙事截断） */
function characterOptionLabel(c) {
  const id = c.id != null ? String(c.id) : "";
  let name = c.name != null ? String(c.name).trim() : "";
  if (!name) return id || "—";
  const cut = name.split("（")[0].split("(")[0].trim();
  return cut || id;
}

function portraitGradientForId(idStr) {
  const s = String(idStr || "x");
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
  const h1 = Math.abs(h % 360);
  const h2 = (h1 + 48) % 360;
  return `linear-gradient(145deg, hsl(${h1}, 42%, 38%), hsl(${h2}, 36%, 22%))`;
}

async function activateCreatorBranchFromUi(bid) {
  if (!sessionId || !bid) return;
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/creator-branches/" + bid + "/activate", {});
    renderState(data, { preserveFlash: true });
    showToast("已激活支线。", "ok", 3200);
  } catch (e) {
    showToast(String(e.message), "err", 6500);
  }
}

function renderStorylinesPanel(data) {
  const ul = el("storylines-list");
  const st = el("storylines-status");
  if (!ul || !st) return;
  if (!sessionId) {
    ul.innerHTML = "";
    st.textContent = "载入剧本后，可在此新建与切换故事线。";
    const bm0 = el("btn-storyline-merge-dialogue");
    if (bm0) bm0.hidden = true;
    return;
  }
  const lines = Array.isArray(data.storylines) ? data.storylines : [];
  const aid = data.active_storyline_id != null ? String(data.active_storyline_id) : "";
  ul.innerHTML = "";
  if (!lines.length) {
    st.textContent = "尚无故事线：请先「新建故事线」，选中后方可对话。";
    const bmE = el("btn-storyline-merge-dialogue");
    if (bmE) bmE.hidden = true;
    return;
  }
  const arcOpen = data.storyline_arc_open !== false;
  const arcLine = aid && !arcOpen ? " 本线已定稿；点「继续本线」可再改。" : "";
  const pend =
    typeof data.storyline_merge_pending_turns === "number" && data.storyline_merge_pending_turns > 0
      ? " 有 " + data.storyline_merge_pending_turns + " 条信道未并入（非对照线可点「信道并稿」或行内「并入成稿」）。"
      : "";
  const onOriginal = !!data.active_storyline_is_baseline;
  const originalHint = onOriginal ? " 对照线不可对话；请载入一条改写线。" : "";
  st.textContent =
    (aid ? "当前：" + String(data.active_storyline_name || aid) + "。" : "请载入一条故事线。") +
    (onOriginal ? originalHint : "") +
    pend +
    (arcLine ? arcLine : "");
  lines.forEach((row) => {
    const id = row.id != null ? String(row.id) : "";
    if (!id) return;
    const rowArc = row.arc_open !== false;
    const isBaseline = !!row.is_baseline;
    const li = document.createElement("li");
    li.className = "storyline-row" + (id === aid ? " storyline-row--active" : "") + (isBaseline ? " storyline-row--baseline" : "");
    const info = document.createElement("div");
    info.className = "storyline-row-info";
    const title = document.createElement("span");
    title.className = "storyline-row-title";
    title.textContent = (isBaseline ? "【对照】 " : "") + String(row.name || id);
    const sub = document.createElement("span");
    sub.className = "storyline-row-sub";
    const ts = row.created_ts;
    const statusTag = rowArc ? "创作中" : "已定稿";
    const idShort = id.length > 14 ? id.slice(0, 14) + "…" : id;
    let subBase = statusTag + " · " + idShort + (ts ? " · " + new Date(ts * 1000).toLocaleString() : "");
    if (!rowArc && row.last_closure_summary) {
      const snip = String(row.last_closure_summary).slice(0, 72);
      subBase += snip ? " · " + snip + (String(row.last_closure_summary).length > 72 ? "…" : "") : "";
    }
    const df = row.disk_folder != null ? String(row.disk_folder).trim() : "";
    if (df) {
      subBase += " · 目录：" + df;
    }
    sub.textContent = subBase;
    info.appendChild(title);
    info.appendChild(sub);
    const acts = document.createElement("div");
    acts.className = "storyline-row-actions";
    const bSel = document.createElement("button");
    bSel.type = "button";
    bSel.className = "btn ghost btn-storyline-select";
    const sameLine = id === aid;
    const closedSame = sameLine && !rowArc;
    const pending =
      sameLine && typeof data.storyline_merge_pending_turns === "number"
        ? data.storyline_merge_pending_turns
        : 0;
    const loadVerb = isBaseline ? "载入原作" : "载入此线成稿";
    bSel.textContent =
      closedSame ? "继续本线" : sameLine && rowArc && pending > 0 ? "并入成稿" : sameLine ? "当前" : loadVerb;
    bSel.disabled = false;
    bSel.title = isBaseline
      ? "在左侧打开「原故事线」目录下的 script.txt（初稿对照，不在此线对话）。"
      : "在左侧打开该故事线目录下的 script.txt 与对应进度，可继续对话与并稿。";
    bSel.addEventListener("click", (ev) => {
      ev.preventDefault();
      void storylineSelectApi(id);
    });
    const bSeal = document.createElement("button");
    bSeal.type = "button";
    bSeal.className = "btn ghost btn-storyline-seal";
    bSeal.textContent = rowArc ? "本线定稿" : "已定稿";
    bSeal.disabled = !rowArc || isBaseline;
    bSeal.title = isBaseline
      ? "原作对照线不可定稿改写。"
      : rowArc
        ? "只针对这一条故事线：写入长篇终稿并刷新该线的调查笔记与线索流程；其他平行线不受影响。"
        : "本条已定稿。点「继续本线」后可再对话改写。";
    bSeal.addEventListener("click", (ev) => {
      ev.preventDefault();
      void storylineCloseArcFromUi(id, String(row.name || id));
    });
    const bDel = document.createElement("button");
    bDel.type = "button";
    bDel.className = "btn ghost btn-storyline-delete";
    bDel.textContent = "删除";
    bDel.disabled = isBaseline;
    bDel.title = isBaseline ? "原作对照线不可删除" : "";
    bDel.addEventListener("click", (ev) => {
      ev.preventDefault();
      if (isBaseline) return;
      if (!window.confirm("确定删除该故事线？其聊天记录、信任、流程支线将一并清除，不可恢复。")) return;
      void storylineDeleteApi(id);
    });
    acts.appendChild(bSel);
    acts.appendChild(bSeal);
    acts.appendChild(bDel);
    li.appendChild(info);
    li.appendChild(acts);
    ul.appendChild(li);
  });

  const btnMergeDlg = el("btn-storyline-merge-dialogue");
  if (btnMergeDlg) {
    const blocked = !!data.storyline_chat_blocked;
    const ds = !!(data.deepseek_configured != null ? data.deepseek_configured : deepseekConfiguredFlag);
    const canMergeUi = !!(aid && !onOriginal);
    btnMergeDlg.hidden = !canMergeUi;
    btnMergeDlg.disabled = !canMergeUi || blocked || !ds;
    btnMergeDlg.title = ds
      ? "将未并入的信道写入左侧叙写（须 DeepSeek）。"
      : "须配置 DeepSeek 后方可并稿。";
  }
  const btnClose = el("btn-storyline-close-arc");
  if (btnClose) {
    const blocked = !!data.storyline_chat_blocked;
    const fullNm = data.active_storyline_name ? String(data.active_storyline_name) : "";
    const shortNm = fullNm.length > 18 ? fullNm.slice(0, 18) + "…" : fullNm;
    btnClose.textContent = aid && fullNm ? "本线定稿（" + shortNm + "）" : "本线定稿（成稿+线索）";
    btnClose.title = "与列表中「本线定稿」相同：仅对当前活动的那一条故事线生效。";
    btnClose.disabled = !aid || blocked || !arcOpen;
  }
}

function toastForStorylineMergeResponse(data, baseMsg) {
  const m = data && data.storyline_merge_on_select;
  let msg = baseMsg;
  if (m && m.ok && !m.skipped) {
    msg += " 本线新增信道已并入左侧成稿（可改变事件链），调查笔记与流程已刷新。";
  } else if (m && m.ok && m.skipped && m.reason === "no_deepseek") {
    msg += " （未配置 DeepSeek，无法在切换前并稿。）";
  } else if (m && !m.ok && !m.skipped) {
    msg += " （并入成稿失败：" + String(m.error || "").slice(0, 120) + "）";
  }
  showToast(msg, m && !m.ok && !m.skipped ? "err" : "ok", m && !m.ok && !m.skipped ? 8000 : 5200);
}

async function storylineSelectApi(lineId) {
  if (!sessionId) return;
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/storylines/select", { storyline_id: lineId });
    renderState(data, { preserveFlash: true });
    toastForStorylineMergeResponse(data, "已切换到所选故事线。");
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  }
}

async function storylineDeleteApi(lineId) {
  if (!sessionId) {
    showToast("会话未就绪：请先打开或载入剧本后再删除故事线。", "warn", 5000);
    return;
  }
  try {
    const data = await api("/api/session/" + sessionId + "/storylines/" + encodeURIComponent(lineId), {
      method: "DELETE",
      body: undefined,
    });
    renderState(data, { preserveFlash: true });
    showToast("已删除故事线。", "ok", 4000);
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  }
}

async function storylineMergeDialogueFromUi() {
  if (!sessionId) return;
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/storylines/merge-dialogue", {});
    renderState(data, { preserveFlash: true });
    const r = data.storyline_merge_dialogue;
    if (r && r.ok && !r.skipped) {
      showToast("信道已并入左侧叙写（从首次开口的场次起改）。", "ok", 5600);
    } else if (r && r.skipped) {
      const rs = String(r.reason || "");
      if (rs === "no_new_dialogue" || rs === "empty_digest") showToast("暂无需要并入的新对话。", "ok", 2600);
      else if (rs === "no_deepseek") showToast("未配置 DeepSeek，无法并稿。", "warn", 5000);
      else showToast("并稿跳过：" + rs, "warn", 5000);
    } else if (r && !r.ok) {
      showToast("并稿失败：" + String(r.error || ""), "err", 8000);
    }
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  }
}

async function storylineCloseArcFromUi(lineId, displayName) {
  if (!sessionId) return;
  const targetId = lineId != null && String(lineId).trim() !== "" ? String(lineId).trim() : "";
  const nm = displayName != null && String(displayName).trim() !== "" ? String(displayName).trim() : "所选故事线";
  const msg = targetId
    ? `确定对「${nm}」这一条故事线定稿？\n\n仅该线的成稿与调查笔记/线索流程会更新；其他平行线不受影响。若已配置 DeepSeek，将依该线信道对话生成长篇终稿（体量接近原作）。之后可对该线点「继续本线」再改。`
    : `确定对当前活动故事线定稿？\n\n仅这一条线的成稿与调查笔记/线索流程会更新。若已配置 DeepSeek，将依该线对话生成长篇终稿。`;
  if (!window.confirm(msg)) return;
  try {
    const body = targetId ? { storyline_id: targetId } : {};
    const data = await apiPostJson("/api/session/" + sessionId + "/storylines/close-arc", body);
    const sc = data.storyline_close;
    renderState(data, { preserveFlash: true });
    const cl = sc && sc.closure;
    const sum = cl && cl.summary ? String(cl.summary) : "";
    let tail = "";
    if (cl && cl.full_story_applied && cl.investigation_notes_refreshed) {
      tail = " 该线长篇终稿已应用，调查笔记与线索已刷新。";
    } else if (cl && cl.full_story_applied) {
      tail = " 该线长篇终稿已应用。";
    } else if (cl && cl.investigation_notes_refreshed) {
      tail = " 调查笔记与线索已刷新。";
    } else if (cl && !cl.full_story_applied) {
      tail = " 未替换左侧展示稿（未配置 DeepSeek、调用失败或模型稿未通过格式校验）；请看下方定稿摘要说明。";
    }
    showToast(
      (sum ? "该线已定稿：" + sum.slice(0, 160) + (sum.length > 160 ? "…" : "") : "该线已标记定稿。") + tail,
      "ok",
      9000
    );
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  }
}

async function storylineCreateFromUi() {
  if (!sessionId) return;
  const snap = lastSessionStateSnapshot;
  const lines = Array.isArray(snap && snap.storylines) ? snap.storylines : [];
  const rewriteCount = lines.filter((r) => r && !r.is_baseline).length;
  const n = rewriteCount + 1;
  const base = "故事线" + n;
  const remarkEl = el("storyline-remark");
  const remark = remarkEl && remarkEl.value != null ? String(remarkEl.value).trim() : "";
  const name = remark ? base + "_" + remark : base;
  const allowParallel = rewriteCount >= 1;
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/storylines", {
      name,
      allow_parallel: allowParallel,
      copy_script_from_active: false,
    });
    if (remarkEl) remarkEl.value = "";
    renderState(data, { preserveFlash: true });
    toastForStorylineMergeResponse(
      data,
      "已新建故事线并设为当前线（从首屏、空白对话开始）。若上一条线有未并稿的信道，已尝试先并入该线成稿。"
    );
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  }
}

function renderCreatorBranchesList(data) {
  const ul = el("creator-branch-list");
  if (!ul) return;
  const ns = (data && data.narrative_state) || {};
  const branches = Array.isArray(ns.creator_branches) ? ns.creator_branches : [];
  const activeId = ns.active_creator_branch_id || "";
  ul.innerHTML = "";
  if (!branches.length) {
    const li = document.createElement("li");
    li.className = "hint";
    li.textContent = "尚无已保存支线。";
    ul.appendChild(li);
    return;
  }
  branches.forEach((b) => {
    const li = document.createElement("li");
    li.className = "creator-branch-item";
    const st = String(b.status || "");
    const mark = b.id === activeId ? " · 当前活跃" : "";
    li.textContent = (b.name || b.id) + " · " + st + mark;
    ul.appendChild(li);
  });
}

async function saveCreatorBranchFromForm() {
  if (!sessionId) return;
  const name = el("cb-name")?.value?.trim() || "";
  const premise = el("cb-premise")?.value?.trim() || "";
  const conflict = el("cb-conflict")?.value?.trim() || "";
  const reqRaw = el("cb-required")?.value?.trim() || "";
  const required_seed_directions = reqRaw
    .split(/[,，;；]/)
    .map((s) => s.trim())
    .filter(Boolean);
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/creator-branches", {
      name: name || "未命名支线",
      premise,
      conflict,
      direction: "",
      required_seed_directions,
    });
    renderState(data, { preserveFlash: true });
    showToast("支线已保存（未激活）。", "ok", 2600);
  } catch (e) {
    showToast(String(e.message), "err", 6500);
  }
}

/** trust_state.trust_level 在 JSON 里有时是字符串 */
function numericTrustLevel(ts) {
  if (!ts || ts.trust_level == null) return null;
  const n = Number(ts.trust_level);
  if (!Number.isFinite(n)) return null;
  const lv = Math.floor(n);
  if (lv < 1 || lv > 5) return null;
  return lv;
}

function bondLineFromTrust(ts) {
  const n = numericTrustLevel(ts);
  if (n == null) return "";
  return "信任档位 " + n + "/5";
}

function rotateWhisperPlaceholder() {
  const ta = el("msg");
  if (!ta || !lastPaused) return;
  const pick = WHISPER_STARTERS[Math.floor(Math.random() * WHISPER_STARTERS.length)];
  ta.placeholder = pick + "（可删去，写下你自己的话）";
}

function syncCharacterCard(data) {
  const chars = data.characters || [];
  const sel = el("character");
  const nameEl = el("character-card-name");
  const moodEl = el("character-card-mood");
  const bondEl = el("character-card-bond");
  const portrait = el("character-card-portrait");
  const btn = el("character-card-btn");
  if (!nameEl || !portrait) return;

  if (!chars.length) {
    nameEl.textContent = "暂无可选人物";
    if (moodEl) moodEl.textContent = "请先上传剧本或等待人物载入";
    if (bondEl) bondEl.textContent = "";
    portrait.textContent = "？";
    portrait.style.background = "linear-gradient(145deg, #2a2a38, #1a1a24)";
    if (btn) btn.disabled = true;
    return;
  }
  if (btn) btn.disabled = false;

  const cid = sel && sel.value ? String(sel.value) : "";
  const cur = chars.find((c) => String(c.id) === cid) || chars[0];
  const label = characterOptionLabel(cur);
  nameEl.textContent = label;
  portrait.textContent = (label && label[0]) || "?";
  portrait.style.background = portraitGradientForId(String(cur.id));

  const ts = data.trust_state;
  if (ts && numericTrustLevel(ts) != null) {
    if (moodEl) moodEl.textContent = ts.character_mood ? String(ts.character_mood) : "";
    if (bondEl) bondEl.textContent = bondLineFromTrust(ts);
  } else {
    if (moodEl) moodEl.textContent = "";
    if (bondEl) bondEl.textContent = "";
  }

  const pop = el("character-picker-popover");
  if (pop && sel) {
    pop.innerHTML = "";
    chars.forEach((c) => {
      const oid = String(c.id);
      const optBtn = document.createElement("button");
      optBtn.type = "button";
      optBtn.setAttribute("role", "option");
      optBtn.className = "character-picker-option" + (oid === String(sel.value) ? " is-selected" : "");
      optBtn.textContent = characterOptionLabel(c);
      optBtn.addEventListener("click", () => {
        sel.value = oid;
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        closeCharacterPicker();
      });
      pop.appendChild(optBtn);
    });
  }
}

function openCharacterPicker() {
  const pop = el("character-picker-popover");
  const btn = el("character-card-btn");
  if (!pop || !btn) return;
  pop.hidden = false;
  btn.setAttribute("aria-expanded", "true");
}

function closeCharacterPicker() {
  const pop = el("character-picker-popover");
  const btn = el("character-card-btn");
  if (!pop || !btn) return;
  pop.hidden = true;
  btn.setAttribute("aria-expanded", "false");
}

function toggleCharacterPicker() {
  const pop = el("character-picker-popover");
  if (!pop) return;
  if (pop.hidden) openCharacterPicker();
  else closeCharacterPicker();
}

function applyNarrativeAtmosphere(data) {
  const root = document.body;
  const paused = !!data.paused && !data.ended && !!data.current_beat;
  root.classList.toggle("awaiting-speech", paused);
  root.classList.toggle("story-ended", !!(data.ended || !data.current_beat));

  const ts = data.trust_state;
  let vt = null;
  if (ts && typeof ts.variant_trusted === "boolean") vt = ts.variant_trusted;
  else if (data.flags && typeof data.flags.audience_trusted === "boolean") vt = data.flags.audience_trusted;
  if (vt !== null) {
    root.classList.toggle("world-trusted-tint", vt);
    root.classList.toggle("world-doubt-tint", !vt);
    if (lastVariantTrusted !== null && lastVariantTrusted !== vt) {
      root.classList.add("worldline-shudder");
      window.setTimeout(() => root.classList.remove("worldline-shudder"), 900);
    }
    lastVariantTrusted = vt;
  }
}

function triggerInkRipple() {
  const root = document.body;
  root.classList.add("ink-active");
  window.setTimeout(() => root.classList.remove("ink-active"), 1200);
}

function defaultSyntheticDialoguePath(item) {
  const raw = String((item && (item.preview || item.label)) || "观众对话")
    .trim()
    .replace(/"/g, "'")
    .slice(0, 34);
  return [{ label: "对话：" + (raw || "—"), is_end: true }];
}

/** 每轮对话在流程图上收束为一个节点；旧存档多节点链展示时合并 */
function branchDisplayPathNodes(item) {
  const pn = item && item.path_nodes;
  if (!Array.isArray(pn) || !pn.length) return defaultSyntheticDialoguePath(item);
  if (pn.length === 1) return pn;
  const core = String((item && (item.preview || item.label)) || "")
    .trim()
    .replace(/"/g, "'")
    .slice(0, 34);
  const last = pn[pn.length - 1];
  const lastLab =
    last && typeof last === "object" ? String(last.label || last.summary || "").trim() : String(last || "").trim();
  if (lastLab.length >= 2) {
    return [{ label: lastLab.slice(0, 28), is_end: true }];
  }
  return [{ label: "对话：" + (core || "观众"), is_end: true }];
}

function buildMermaidFromFlowPages(pages, branches, linearOnly, idPrefix) {
  const pfx = idPrefix != null && String(idPrefix).length ? String(idPrefix) : "";
  const lines = ["flowchart TD"];
  const pageByNodeId = Object.create(null);
  const empty = { definition: "", pageByNodeId };
  if (!pages || !pages.length) return empty;
  const br = linearOnly ? [] : branches || [];
  const pgIds = [];
  pages.forEach((p, i) => {
    const id = pfx + "pg" + i;
    pgIds.push(id);
    const bi = typeof p.beat_index === "number" ? p.beat_index : 0;
    const ci = typeof p.chunk_index === "number" ? p.chunk_index : 0;
    pageByNodeId[id] = { beat_index: bi, chunk_index: ci };
    const sum = toMermaidTwoLineLabel(flowPageStoryLine(p), { line1: 24, line2: 24, maxTotal: 52 });
    lines.push(`  ${id}["${sum}"]`);
  });
  for (let i = 0; i < pgIds.length - 1; i++) {
    lines.push(`  ${pgIds[i]} --> ${pgIds[i + 1]}`);
  }
  const pageIdToPg = {};
  pages.forEach((p, i) => {
    if (p && p.id) pageIdToPg[String(p.id)] = pgIds[i];
  });
  let arcNode = 0;
  br.forEach((item) => {
    const from = item && item.from_page_id != null ? String(item.from_page_id) : "";
    const src = pageIdToPg[from];
    if (!src) return;
    let srcPageIdx = -1;
    pages.forEach((p, i) => {
      if (p && String(p.id) === from) srcPageIdx = i;
    });
    const nextPg = srcPageIdx >= 0 && srcPageIdx + 1 < pgIds.length ? pgIds[srcPageIdx + 1] : null;
    const pathNodes = branchDisplayPathNodes(item);
    let prev = src;
    let lastArcId = null;
    pathNodes.forEach((node, k) => {
      const nid = pfx + "dbr" + arcNode++;
      const raw = (node && (node.label || node.summary)) || "·";
      const lab = toMermaidTwoLineLabel(String(raw), { line1: 16, line2: 16, maxTotal: 40 });
      const isEnd = !!(node && node.is_end) || k === pathNodes.length - 1;
      if (isEnd) {
        lines.push(`  ${nid}(("${lab}"))`);
      } else if (k === 0) {
        lines.push(`  ${nid}{"${lab}"}`);
      } else {
        lines.push(`  ${nid}["${lab}"]`);
      }
      lines.push(`  ${prev} --> ${nid}`);
      prev = nid;
      lastArcId = nid;
    });
    if (nextPg && lastArcId && lastArcId !== nextPg) {
      lines.push(`  ${lastArcId} -.->|与下一屏正文可对照·不必同归| ${nextPg}`);
    }
  });
  pgIds.forEach((id) => {
    const pos = pageByNodeId[id];
    const tip =
      "第 " +
      (pos.beat_index + 1) +
      " 场第 " +
      (pos.chunk_index + 1) +
      " 屏 · 跳转正文";
    lines.push(`  click ${id} call __narrativeFlowClick() "${tip}"`);
  });
  return { definition: lines.join("\n"), pageByNodeId };
}

function linearizeNarrativeTree(tree) {
  if (!tree || typeof tree !== "object") return tree;
  function strip(node) {
    const kids = Array.isArray(node.children) ? node.children : [];
    const first = kids[0];
    return { ...node, children: first ? [strip(first)] : [] };
  }
  return strip(tree);
}

function buildMermaidFromTree(tree) {
  const empty = { definition: "", beatByNodeId: Object.create(null) };
  if (!tree) return empty;
  let nid = 0;
  const lines = ["flowchart TD"];
  const beatByNodeId = Object.create(null);

  function visit(node) {
    const id = "N" + nid++;
    if (typeof node.beat_index === "number" && node.beat_index >= 0) {
      beatByNodeId[id] = node.beat_index;
    }
    const short = toMermaidTwoLineLabel(node.label || node.id || "—", { line1: 20, line2: 20, maxTotal: 44 });
    const kind = String(node.kind || "beat").toLowerCase();
    const diamond = kind === "branch" || kind === "branch_arm" || kind === "outcome";
    lines.push(diamond ? `  ${id}{"${short}"}` : `  ${id}["${short}"]`);
    const kids = node.children || [];
    kids.forEach((ch) => {
      const cid = visit(ch);
      lines.push(`  ${id} --> ${cid}`);
    });
    return id;
  }
  visit(tree);
  Object.keys(beatByNodeId).forEach((id) => {
    const bi = beatByNodeId[id];
    const tip = "跳转第 " + (bi + 1) + " 场";
    lines.push(`  click ${id} call __narrativeFlowClick() "${tip}"`);
  });
  return { definition: lines.join("\n"), beatByNodeId };
}

async function loadMermaidOnce() {
  if (typeof mermaid !== "undefined") {
    if (!mermaidInitialized) {
      mermaid.initialize({
        startOnLoad: false,
        theme: "dark",
        securityLevel: "loose",
        flowchart: { htmlLabels: false, curve: "basis", padding: 10, nodeSpacing: 50, rankSpacing: 55 },
      });
      mermaidInitialized = true;
    }
    return;
  }
  if (!mermaidLoadPromise) {
    mermaidLoadPromise = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "/static/vendor/mermaid.min.js";
      script.onload = () => resolve();
      script.onerror = () =>
        reject(
          new Error(
            "无法加载 /static/vendor/mermaid.min.js。请确认该文件存在且用 python run.py 通过服务访问页面（勿直接双击打开磁盘上的 html）。"
          )
        );
      document.head.appendChild(script);
    }).then(() => {
      if (typeof mermaid !== "undefined" && !mermaidInitialized) {
        mermaid.initialize({
          startOnLoad: false,
          theme: "dark",
          securityLevel: "loose",
          flowchart: { htmlLabels: false, curve: "basis", padding: 10, nodeSpacing: 50, rankSpacing: 55 },
        });
        mermaidInitialized = true;
      }
    });
  }
  await mermaidLoadPromise;
}

/**
 * @param {object} [opts]
 * @param {unknown[]} [opts.branches] 覆盖 flow_dialogue_branches
 * @param {boolean} [opts.linearOnly] 覆盖 narrative_tree_meta 主线模式
 * @param {string} [opts.idPrefix] Mermaid 节点 id 前缀（双图并排时必传，避免 id 冲突）
 */
async function renderStoryFlowchart(container, data, token, opts) {
  container.innerHTML = "";
  const loading = document.createElement("p");
  loading.className = "hint narrative-flow-loading";
  loading.textContent = "正在渲染流程图…";
  container.appendChild(loading);

  const ns = (data && data.narrative_state) || {};
  const pages = ns.flow_pages;
  const meta = (data && data.narrative_tree_meta) || {};
  const linearFlowOnly = !!(data && data.storyline_linear_flow_only);
  const branches =
    opts && Object.prototype.hasOwnProperty.call(opts, "branches") && Array.isArray(opts.branches)
      ? opts.branches
      : linearFlowOnly
        ? []
        : ns.flow_dialogue_branches || [];
  const linearOnly =
    opts && typeof opts.linearOnly === "boolean"
      ? opts.linearOnly
      : linearFlowOnly || meta.display === "main_path_only";
  const idPrefix = opts && opts.idPrefix != null ? String(opts.idPrefix) : "";
  const dualPageMapAccum = opts && opts.dualPageMapAccum;
  let built;
  if (!dualPageMapAccum) {
    window.__narrativeBeatByNodeId = Object.create(null);
    window.__narrativePageByNodeId = Object.create(null);
  }
  if (Array.isArray(pages) && pages.length) {
    built = buildMermaidFromFlowPages(pages, branches, linearOnly, idPrefix);
    const pbm = built.pageByNodeId || Object.create(null);
    if (dualPageMapAccum) Object.assign(dualPageMapAccum, pbm);
    else window.__narrativePageByNodeId = pbm;
  } else {
    const nt = data && data.narrative_tree;
    const rawTree = nt && nt.tree;
    const tree = linearOnly ? linearizeNarrativeTree(rawTree) : rawTree;
    built = buildMermaidFromTree(tree);
    if (!dualPageMapAccum) window.__narrativeBeatByNodeId = built.beatByNodeId || Object.create(null);
  }

  const def = (built.definition || "").trim();
  if (!def || def === "flowchart TD") {
    loading.remove();
    const p = document.createElement("p");
    p.className = "hint";
    p.textContent =
      "笔记上还是空白。上传或打开作品后，点「唤醒深层解析」，每一屏故事才会在纸上显出轮廓。";
    container.appendChild(p);
    return;
  }

  const pre = document.createElement("pre");
  pre.className = "mermaid";
  pre.textContent = built.definition || "";
  container.appendChild(pre);
  try {
    await loadMermaidOnce();
    if (token !== narrativeChartGen) return;
    await mermaid.run({ nodes: [pre] });
    loading.remove();
    const svg = container.querySelector("svg");
    if (svg) svg.classList.add("narrative-flowchart-svg");
  } catch (e) {
    console.warn("Mermaid story flow:", e);
    container.innerHTML = "";
    const p = document.createElement("p");
    p.className = "hint";
    p.textContent = "流程图渲染失败，请展开下方列表使用跳转。";
    container.appendChild(p);
  }
}

/** 左：剧本分页主干；右：当前故事线关联的对话节点（与 state 一致） */
async function renderStoryFlowchartDual(parent, data, token) {
  parent.innerHTML = "";
  const ns = (data && data.narrative_state) || {};
  const pages = ns.flow_pages;
  if (!Array.isArray(pages) || !pages.length) {
    await renderStoryFlowchart(parent, data, token);
    return;
  }
  const forkBranches = Array.isArray(data.storyline_fork_branches)
    ? data.storyline_fork_branches
    : ns.flow_dialogue_branches || [];
  const wrap = document.createElement("div");
  wrap.className = "narrative-dual-flow-grid";
  const mkCol = (title, sub) => {
    const col = document.createElement("div");
    col.className = "narrative-dual-flow-col";
    const h = document.createElement("div");
    h.className = "narrative-dual-flow-head";
    const t = document.createElement("div");
    t.className = "narrative-dual-flow-title";
    t.textContent = title;
    h.appendChild(t);
    if (sub) {
      const s = document.createElement("div");
      s.className = "narrative-dual-flow-sub";
      s.textContent = sub;
      h.appendChild(s);
    }
    const box = document.createElement("div");
    box.className = "narrative-dual-flow-chart scroll-chromeless";
    col.appendChild(h);
    col.appendChild(box);
    wrap.appendChild(col);
    return box;
  };
  const name = (data.active_storyline_name && String(data.active_storyline_name)) || "当前故事线";
  const boxA = mkCol("原作分页", "按上传剧本顺序");
  const boxB = mkCol("故事线对话", name + "：与角色对话在此累积显示");
  parent.appendChild(wrap);
  const pageMapAcc = Object.create(null);
  await renderStoryFlowchart(boxA, data, token, {
    branches: [],
    linearOnly: true,
    idPrefix: "O",
    dualPageMapAccum: pageMapAcc,
  });
  if (token !== narrativeChartGen) return;
  await renderStoryFlowchart(boxB, data, token, {
    branches: forkBranches,
    linearOnly: false,
    idPrefix: "F",
    dualPageMapAccum: pageMapAcc,
  });
  if (token !== narrativeChartGen) return;
  window.__narrativePageByNodeId = pageMapAcc;
}

function scrollMainStoryIntoView() {
  const anchor = el("beat-view-anchor");
  if (!anchor) return;
  requestAnimationFrame(() => {
    try {
      anchor.scrollIntoView({ behavior: "smooth", block: "start" });
    } catch {
      anchor.scrollIntoView();
    }
  });
}

function syncTrustLevelSelect(ts) {
  const sel = el("trust-level");
  if (!sel || !ts) return;
  const n = numericTrustLevel(ts);
  if (n == null) return;
  sel.value = String(n);
}

function scheduleTrustDimSave() {
  if (trustDimSaveTimer) clearTimeout(trustDimSaveTimer);
  trustDimSaveTimer = setTimeout(() => void applyTrustLevelFromUi(), 480);
}

async function applyTrustLevelFromUi() {
  if (!sessionId) return;
  const lv = parseInt(String(el("trust-level")?.value ?? "3"), 10);
  const trust_level = Math.max(1, Math.min(5, Number.isFinite(lv) ? lv : 3));
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/trust-set", { trust_level });
    renderState(data, { preserveFlash: true });
    showToast("信任度已同步。", "ok", 2200);
  } catch (e) {
    showToast(String(e.message), "err", 6500);
  }
}

async function goToPageIndex(bi, chunkIndex) {
  if (!sessionId || typeof bi !== "number" || bi < 0) return;
  const ci = typeof chunkIndex === "number" && chunkIndex >= 0 ? chunkIndex : 0;
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/go-page", {
      beat_index: bi,
      chunk_index: ci,
    });
    renderState(data, { viewAnchor: "first" });
    scrollMainStoryIntoView();
    showToast("已定位到第 " + (bi + 1) + " 场 第 " + (ci + 1) + " 屏。", "ok", 2800);
  } catch (e) {
    showToast(String(e.message), "err", 6500);
  }
}

async function goToBeatIndex(bi) {
  if (!sessionId || typeof bi !== "number" || bi < 0) return;
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/go-beat", { beat_index: bi });
    renderState(data, { viewAnchor: "first" });
    scrollMainStoryIntoView();
    showToast("已跳转到第 " + (bi + 1) + " 场。", "ok", 3200);
  } catch (e) {
    showToast(String(e.message), "err", 6500);
  }
}

function renderNarrativeTree(data) {
  const host = el("narrative-tree-host");
  const badge = el("narrative-tree-meta");
  if (!host) return;

  const meta = data.narrative_tree_meta || {};
  const nt = data.narrative_tree;
  const tree = nt && nt.tree;
  const bi = typeof data.beat_index === "number" ? data.beat_index : 0;
  const ended = !!(data.ended || !data.current_beat);
  const ns = data.narrative_state || {};
  const flowPages = ns.flow_pages;
  const hasFlowPages = Array.isArray(flowPages) && flowPages.length > 0;

  if (badge) {
    if (hasFlowPages) {
      const fpm = ns.flow_pages_meta || {};
      const sm = fpm.summaries_source === "deepseek" ? "模型摘要" : "本地摘要";
      badge.textContent = "分页流程 · " + sm;
      badge.title = "点击节点可跳到左侧对应场次与分屏。";
    } else {
      const src = meta.source === "deepseek" ? "模型" : "本地";
      const hint = meta.display_hint ? String(meta.display_hint) : "";
      if (meta.display === "main_path_only") {
        badge.textContent = "场次主线 · " + src;
        badge.title = hint || "点击场次节点可跳转正文。";
      } else {
        badge.textContent = "剧情结构 · " + src;
        badge.title = hint || (meta.note && String(meta.note)) || "点击节点跳转正文。";
      }
    }
  }

  host.innerHTML = "";
  if (!hasFlowPages && !tree) {
    const p = document.createElement("p");
    p.className = "hint";
    p.textContent = "暂无流程数据。请载入剧本或使用「唤醒深层解析」。";
    host.appendChild(p);
  } else {
    narrativeChartGen++;
    const gen = narrativeChartGen;
    const flowWrap = document.createElement("div");
    flowWrap.className = "narrative-flow-wrap scroll-chromeless";
    const jump = document.createElement("details");
    jump.className = "narrative-beat-jumps";
    const sum = document.createElement("summary");
    jump.appendChild(sum);
    const listInner = document.createElement("div");
    jump.appendChild(listInner);
    host.appendChild(flowWrap);
    host.appendChild(jump);
    if (hasFlowPages) {
      sum.textContent = "各屏剧情梗概列表（与上图一致，可点击跳转）";
      void renderStoryFlowchart(flowWrap, data, gen);
      mountPageListFallback(listInner, flowPages, bi, typeof viewIndex === "number" ? viewIndex : 0);
    } else {
      sum.textContent = "树状列表（与上图同一剧情；场次可点击）";
      void renderStoryFlowchart(flowWrap, data, gen);
      mountListTreeFallback(listInner, tree, bi, ended);
    }
  }
}

function setFlash(text, kind) {
  const f = el("flash");
  f.className = "flash " + (kind || "");
  f.textContent = text || "";
  f.style.display = text ? "block" : "none";
}

function syncEnrichTreeButton() {
  const b = el("btn-enrich-tree");
  if (!b) return;
  b.hidden = !deepseekConfiguredFlag;
  b.disabled = !sessionId;
}

async function loadConfig() {
  try {
    const cfg = await api("/api/config");
    deepseekConfiguredFlag = !!cfg.deepseek_configured;
  } catch {
    deepseekConfiguredFlag = false;
  }
  syncEnrichTreeButton();
}

function setDsFlash(text, kind) {
  const box = el("ds-settings-flash");
  if (!box) return;
  box.className = "flash " + (kind || "");
  box.textContent = text || "";
  box.style.display = text ? "block" : "none";
}

async function loadDeepseekForm() {
  try {
    const s = await api("/api/settings/deepseek");
    const baseEl = el("ds-api-base");
    const modelEl = el("ds-model");
    const keyEl = el("ds-api-key");
    const clrEl = el("ds-clear-key");
    if (baseEl) baseEl.value = s.stored_api_base || "";
    if (modelEl) modelEl.value = s.stored_model || "";
    if (keyEl) keyEl.value = "";
    if (clrEl) clrEl.checked = false;
    const ev = s.env_overrides || {};
    const parts = [];
    if (ev.key) parts.push("DEEPSEEK_API_KEY");
    if (ev.base) parts.push("DEEPSEEK_API_BASE");
    if (ev.model) parts.push("DEEPSEEK_MODEL");
    const hint = el("ds-env-hint");
    if (!hint) return true;
    const envLine = parts.length
      ? "当前环境变量覆盖：" + parts.join("、") + "（优先级高于网页保存）。"
      : "当前未检测到 DEEPSEEK_* 环境变量；网页保存的 Key 将用于调用（若已保存）。";
    const keyLine =
      s.key_hint && s.configured
        ? "生效密钥提示：" + s.key_hint + "（来源：" + (s.key_source === "env" ? "环境变量" : "网页/本地文件") + "）。"
        : s.configured
          ? "已配置（来源：" + (s.key_source === "env" ? "环境变量" : "网页/本地文件") + "）。"
          : "尚未配置有效 Key。";
    hint.textContent = envLine + " " + keyLine;
    hint.style.color = parts.length ? "#ffd4a8" : "var(--muted)";
    return true;
  } catch (e) {
    const msg = String(e.message);
    setDsFlash(msg, "err");
    showToast(msg, "err", 6000);
    return false;
  }
}

async function saveDeepseekSettings() {
  try {
    const outer = el("ds-settings");
    if (outer) outer.open = true;

    const payload = { clear_api_key: el("ds-clear-key").checked };
    const k = el("ds-api-key").value.trim();
    if (k) payload.api_key = k;
    const adv = document.querySelector("#ds-settings .adv-settings");
    if (adv && adv.open) {
      payload.api_base = el("ds-api-base").value.trim();
      payload.model = el("ds-model").value.trim();
    }

    if (!payload.clear_api_key && !k) {
      const tip =
        "尚未填写新的 API Key：请在上方密码框粘贴 Key 后再点保存；若只想保留原 Key，无需再点保存。";
      setDsFlash(tip, "err");
      showToast(tip, "err", 5500);
      return;
    }

    const res = await api("/api/settings/deepseek", { method: "POST", body: JSON.stringify(payload) });
    const okMsg = "已保存到本机 data/runtime_deepseek.json，顶部状态已更新。";
    setDsFlash(okMsg, "ok");
    showToast(okMsg, "ok");
    el("ds-api-key").value = "";
    el("ds-clear-key").checked = false;
    if (res.settings) {
      const b = el("ds-api-base");
      const m = el("ds-model");
      if (b) b.value = res.settings.stored_api_base || "";
      if (m) m.value = res.settings.stored_model || "";
    }
    await loadDeepseekForm();
    await loadConfig();
  } catch (e) {
    const msg = String(e.message);
    setDsFlash(msg, "err");
    showToast(msg, "err", 6500);
  }
}

function renderState(data, opts) {
  const preserveFlash = opts && opts.preserveFlash;
  const viewAnchor = opts && opts.viewAnchor;
  lastSessionStateSnapshot = data;
  lastBeatIndex = typeof data.beat_index === "number" ? data.beat_index : 0;
  lastTotalBeats = typeof data.total_beats === "number" ? data.total_beats : 0;
  lastPaused = !!data.paused;
  lastStateEnded = !!(data.ended || !data.current_beat);
  sessionId = data.session_id;
  if (prevSessionIdForWorldline !== null && prevSessionIdForWorldline !== sessionId) lastVariantTrusted = null;
  prevSessionIdForWorldline = sessionId;

  const paused = data.paused;
  el("badge-paused").style.display = paused ? "inline-flex" : "none";

  const cur = data.current_beat;
  if (data.ended || !cur) {
    const beb0 = el("beat-expand-badge");
    if (beb0) {
      beb0.hidden = true;
      beb0.textContent = "";
    }
    el("beat-title").textContent = "（已结束）";
    viewChunks = ["全部场次已演毕。可切换剧本或上传新的 .txt。"];
    viewIndex = 0;
    lastViewBeatKey = "";
    updateViewportUI();
    if (el("btn-view-next")) el("btn-view-next").disabled = true;
    el("btn-next").disabled = true;
  } else {
    const key = beatKey(data.session_id, data.beat_index, cur.body);
    if (key !== lastViewBeatKey) {
      lastViewBeatKey = key;
      viewChunks = splitIntoWindows(cur.body, VIEW_MAX_CHARS);
      viewIndex = viewAnchor === "last" ? Math.max(0, viewChunks.length - 1) : 0;
    } else {
      viewChunks = splitIntoWindows(cur.body, VIEW_MAX_CHARS);
      if (viewIndex >= viewChunks.length) viewIndex = Math.max(0, viewChunks.length - 1);
      if (viewAnchor === "last") viewIndex = Math.max(0, viewChunks.length - 1);
    }
    if (typeof data.view_chunk_index === "number" && !Number.isNaN(data.view_chunk_index)) {
      const cap = Math.max(0, viewChunks.length - 1);
      viewIndex = Math.max(0, Math.min(cap, Math.floor(data.view_chunk_index)));
    }
    el("beat-title").textContent = cur.title;
    const beb = el("beat-expand-badge");
    if (beb) {
      const ob = cur.body_overlay;
      if (ob && ob.mode) {
        beb.hidden = false;
        const head =
          ob.mode === "replace"
            ? "叙写区：本场为整段改写预览（扩写层；内容已显示在上方正文，尚未经「并入成稿」写入剧本层）"
            : "叙写区：正文后附 API 续写层（已显示在上方；尚未经「并入成稿」写入剧本层）";
        beb.textContent = ob.rationale ? head + " — " + String(ob.rationale) : head;
      } else {
        beb.hidden = true;
        beb.textContent = "";
      }
    }
    updateViewportUI();
    el("btn-next").disabled = paused;
  }

  const storyBlocked = !!data.storyline_chat_blocked;
  const sg = el("storyline-gate-hint");
  if (sg) {
    if (storyBlocked && !data.ended) {
      sg.hidden = false;
      sg.textContent =
        "须先新建并选中故事线，对话才会记入该线并在流程图中显示。请在「作品与场次」里操作。";
    } else {
      sg.hidden = true;
      sg.textContent = "";
    }
  }

  el("btn-pause").disabled = paused || data.ended;
  el("btn-resume").disabled = !paused || data.ended;
  el("btn-send").disabled = !paused || data.ended || storyBlocked;
  const ta = el("msg");
  if (ta) ta.disabled = !!(data.ended || storyBlocked);

  const sel = el("character");
  sel.innerHTML = "";
  (data.characters || []).forEach((c) => {
    const id = c.id != null ? String(c.id) : "";
    if (!id) return;
    const opt = document.createElement("option");
    opt.value = id;
    opt.textContent = characterOptionLabel(c);
    sel.appendChild(opt);
  });
  const sid = data.selected_character_id != null ? String(data.selected_character_id) : "";
  if (sid && [...sel.options].some((o) => o.value === sid)) sel.value = sid;
  else if (sel.options.length) sel.selectedIndex = 0;
  syncCharacterCard(data);

  const ih = el("character-inference-hint");
  if (ih) {
    if (data.upload_save_error) {
      ih.style.display = "block";
      ih.textContent = "写入磁盘失败：" + data.upload_save_error;
    } else {
      ih.style.display = "none";
      ih.textContent = "";
    }
  }

  const cts = el("character-trust-section");
  const ctr = el("character-trust-row");
  const tlSel = el("trust-level");
  const btnTrust = el("btn-trust-apply");
  const chs = data.characters || [];
  const blocked = !!data.storyline_chat_blocked;
  const ended = !!data.ended;
  const sidSel =
    data.selected_character_id != null && String(data.selected_character_id).trim() !== ""
      ? String(data.selected_character_id).trim()
      : "";
  const hasTrustTarget =
    !!sidSel && chs.some((c) => c && String(c.id != null ? c.id : "").trim() === sidSel);
  /* 有会话且接口返回了人物列表就显示整块（在「人物」栏名片下面），避免误以为没有入口 */
  const showTrustSection = !!(sessionId && chs.length > 0);
  if (cts) cts.hidden = !showTrustSection;
  const canEditTrust = showTrustSection && !ended && !blocked && hasTrustTarget;
  if (tlSel) {
    if (canEditTrust) {
      tlSel.disabled = false;
      tlSel.removeAttribute("title");
      const tsTrust = data.trust_state;
      if (tsTrust && numericTrustLevel(tsTrust) != null) syncTrustLevelSelect(tsTrust);
      else tlSel.value = "3";
    } else if (showTrustSection) {
      tlSel.disabled = true;
      const tsTrust = data.trust_state;
      if (tsTrust && numericTrustLevel(tsTrust) != null) {
        syncTrustLevelSelect(tsTrust);
      } else {
        tlSel.value = "3";
      }
      if (ended) tlSel.title = "剧本已读到结尾，信任度只读展示。";
      else if (blocked) tlSel.title = "当前故事线信道暂不可用，请检查故事线状态。";
      else if (!hasTrustTarget) tlSel.title = "请先选择对话对象。";
      else tlSel.removeAttribute("title");
    } else {
      tlSel.disabled = true;
      tlSel.removeAttribute("title");
    }
  }
  if (btnTrust) {
    btnTrust.disabled = !canEditTrust;
    if (btnTrust.disabled && showTrustSection) {
      btnTrust.title = tlSel && tlSel.title ? String(tlSel.title) : "";
    } else btnTrust.removeAttribute("title");
  }

  const tr = el("transcript");
  if (tr) {
    tr.innerHTML = "";
    const lines = data.transcript || [];
    if (!lines.length) {
      const empty = document.createElement("div");
      empty.className = "im-empty";
      empty.textContent = "尚无信道记录。使用「屏息凝神」后开始对话。";
      tr.appendChild(empty);
    } else {
      lines.forEach((line) => {
        const row = document.createElement("div");
        const isAud = line.role === "audience";
        row.className = "im-row " + (isAud ? "im-row-me" : "im-row-them");
        const bubble = document.createElement("div");
        bubble.className = "im-bubble " + (isAud ? "im-bubble-me" : "im-bubble-them");
        bubble.textContent = line.content != null ? String(line.content) : "";
        row.appendChild(bubble);
        tr.appendChild(row);
      });
    }
    requestAnimationFrame(() => {
      try {
        tr.scrollTop = tr.scrollHeight;
      } catch {
        /* ignore */
      }
    });
  }

  const pipe = el("pipeline");
  if (pipe) {
    pipe.textContent = "";
    if (data.last_send && data.last_send.pipeline) {
      pipe.textContent = data.last_send.pipeline.join("\n");
    }
  }

  if (!preserveFlash) {
    if (data.last_send && !data.last_send.ok) setFlash(data.last_send.error || "发送失败", "err");
    else if (data.last_send && data.last_send.ok) {
      const ls = data.last_send;
      if (ls.beat_has_variant) {
        if (ls.variant_branch_switched) {
          setFlash("已切换到另一版正文。", "ok");
        } else {
          setFlash("已收到；当前场次未切换分支。", "warn");
        }
      } else if (ls.seed_plot_triggered) {
        setFlash("叙事已随对话更新。", "ok");
      } else {
        setFlash("已发送。", "ok");
      }
    } else setFlash("", "");
  }

  renderStorylinesPanel(data);
  renderCreatorBranchesList(data);

  applyNarrativeAtmosphere(data);

  syncEnrichTreeButton();
  requestAnimationFrame(() => {
    renderNarrativeTree(data);
  });
}

/** 按需：DeepSeek 重建剧情树与角色推断（较慢） */
async function enrichSessionWithAi() {
  if (!sessionId || !deepseekConfiguredFlag) return;
  showToast("墨迹在纸背缓缓晕开……深层解析进行中，长篇可能需要几分钟。", "warn", 9000);
  try {
    const data = await api("/api/session/" + sessionId + "/enrich-ai", { method: "POST" });
    renderState(data, { preserveFlash: true });
    const meta = data.narrative_tree_meta || {};
    const src = meta.source || "";
    const n = data.narrative_disk_saved;
    const paths = Array.isArray(data.narrative_cache_paths) ? data.narrative_cache_paths : [];
    const absPaths = Array.isArray(data.narrative_cache_paths_abs) ? data.narrative_cache_paths_abs : [];
    const saveNote = data.narrative_cache_save_note ? String(data.narrative_cache_save_note) : "";
    const pathHint =
      absPaths.length > 0
        ? " 绝对路径：" + absPaths.join("；") + "。"
        : paths.length
          ? " 相对路径：" + paths.join("；") + "。"
          : "";
    if (typeof n === "number" && n > 0) {
      showToast(
        "解析已成稿：角色与脉络已悄悄写回你的作品夹。" + pathHint + " 下方「调查笔记」已更新；需要文件本体时在资源管理器中打开上述路径。",
        "ok",
        12000
      );
    } else if (saveNote) {
      showToast("深度解析结束；缓存：" + saveNote + pathHint, saveNote.indexOf("未检测") >= 0 ? "warn" : "err", 11000);
    } else if (typeof n === "number" && n === 0 && src === "deepseek") {
      showToast(
        "深度解析已完成，但未写入磁盘缓存（原因未知）。请确认用 python run.py 启动、且剧本来自「已存剧本 → 打开」或上传。" + pathHint,
        "warn",
        10000
      );
    } else {
      showToast("深度解析已完成，界面已更新。", "ok", 4500);
    }
  } catch (e) {
    showToast("深度解析失败：" + String(e.message), "err", 9000);
  }
}

async function loadScript(key) {
  if (key === "sample" && hasSuccessfulUploadSession) return;
  const myEpoch = ++sessionOpEpoch;
  try {
    setFlash("", "");
    lastUploadFilename = null;
    const data = await api("/api/session/load-script/" + encodeURIComponent(key), { method: "POST" });
    if (myEpoch !== sessionOpEpoch) return;
    renderState(data);
    setScriptSourceUI("sample", null);
  } catch (e) {
    if (myEpoch !== sessionOpEpoch) return;
    setFlash(String(e.message), "err");
  }
}

async function uploadFile(ev) {
  const file = ev.target.files && ev.target.files[0];
  if (!file) return;
  const nameInput = el("upload-work-name");
  const workName = nameInput && nameInput.value ? String(nameInput.value).trim() : "";
  if (!workName) {
    showToast("请先填写「作品名称」：将在 data/uploads/ 下创建同名文件夹并保存剧本。", "err", 6000);
    ev.target.value = "";
    return;
  }
  try {
    sessionOpEpoch++;
    setFlash("", "");
    showToast("正在上传并解析场次…", "warn", 5000);
    const fd = new FormData();
    fd.append("work_name", workName);
    fd.append("file", file);
    const uploadUrl =
      typeof location !== "undefined" && location.href
        ? new URL("/api/session/upload", location.href).href
        : "/api/session/upload";
    const res = await fetch(uploadUrl, { method: "POST", body: fd });
    const rawBody = await res.text();
    let data = {};
    if (rawBody) {
      try {
        data = JSON.parse(rawBody);
      } catch {
        throw new Error(
          rawBody.slice(0, 400) || `服务器返回非 JSON（HTTP ${res.status} ${res.statusText || ""}）`
        );
      }
    }
    if (!res.ok) {
      const detail = data && (data.detail || data.message);
      throw new Error(
        typeof detail === "string"
          ? detail
          : detail
            ? JSON.stringify(detail)
            : res.statusText || "上传失败"
      );
    }
    lastUploadFilename = file.name;
    hasSuccessfulUploadSession = true;
    sessionOpEpoch++;
    renderState(data);
    setScriptSourceUI("upload", workName);
    showToast("已展示本地解析结果。", "ok", 3500);
    void refreshUploadRecords();
  } catch (e) {
    setFlash(String(e.message), "err");
    showToast(String(e.message), "err", 6500);
  }
  ev.target.value = "";
}

async function pause() {
  if (!sessionId) return;
  try {
    const data = await api("/api/session/" + sessionId + "/pause", { method: "POST" });
    renderState(data);
    rotateWhisperPlaceholder();
    setFlash("时间为你停了一拍。此刻，只有你能往寂静里添一个字。", "ok");
  } catch (e) {
    setFlash(String(e.message), "err");
  }
}

async function resume() {
  if (!sessionId) return;
  try {
    const data = await api("/api/session/" + sessionId + "/resume", { method: "POST" });
    renderState(data);
  } catch (e) {
    setFlash(String(e.message), "err");
  }
}

async function nextBeat() {
  if (!sessionId) return;
  try {
    const data = await api("/api/session/" + sessionId + "/next", { method: "POST" });
    renderState(data);
  } catch (e) {
    setFlash(String(e.message), "err");
  }
}

async function sendMessage() {
  if (!sessionId) return;
  const text = el("msg").value.trim();
  if (!text) {
    setFlash("请输入内容。", "err");
    return;
  }
  try {
    showToast("发送中：正在生成角色回复……", "warn", 12000);
    const data = await api("/api/session/" + sessionId + "/message", {
      method: "POST",
      body: JSON.stringify({
        text,
        character_id: el("character").value,
        viewport_chunk_index: typeof viewIndex === "number" ? viewIndex : 0,
      }),
    });
    el("msg").value = "";
    if (data.last_send && data.last_send.ok) triggerInkRipple();
    renderState(data);
    if (data.last_send && data.last_send.ok) {
      showToast("对话已记入本线。需要时在「故事线」里点「信道并稿」，将信道写入左侧叙写。", "ok", 6200);
    }
  } catch (e) {
    setFlash(String(e.message), "err");
  }
}

function wire() {
  document.querySelectorAll("[data-script]").forEach((btn) => {
    btn.addEventListener("click", () => loadScript(btn.getAttribute("data-script")));
  });
  el("file-input").addEventListener("change", uploadFile);
  const btnSaved = el("btn-saved-scripts");
  if (btnSaved) {
    btnSaved.addEventListener("click", () => {
      const det = el("upload-records-details");
      if (det) {
        det.open = true;
        det.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      void refreshUploadRecords();
    });
  }
  el("character").addEventListener("change", async () => {
    if (!sessionId) return;
    try {
      const data = await api("/api/session/" + sessionId + "/character", {
        method: "POST",
        body: JSON.stringify({ character_id: el("character").value }),
      });
      renderState(data, { preserveFlash: true });
    } catch (e) {
      showToast(String(e.message), "err", 5500);
    }
  });
  const ccb = el("character-card-btn");
  if (ccb) {
    ccb.addEventListener("click", (ev) => {
      ev.stopPropagation();
      toggleCharacterPicker();
    });
  }
  document.addEventListener("click", (ev) => {
    const wrap = document.querySelector(".character-channel-wrap");
    if (wrap && !wrap.contains(ev.target)) closeCharacterPicker();
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") closeCharacterPicker();
  });
  const msgTa = el("msg");
  if (msgTa) {
    msgTa.addEventListener("focus", () => rotateWhisperPlaceholder());
  }
  el("btn-pause").addEventListener("click", pause);
  el("btn-resume").addEventListener("click", resume);
  el("btn-next").addEventListener("click", nextBeat);
  el("btn-send").addEventListener("click", sendMessage);

  el("msg").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      sendMessage();
    }
  });

  const dsSave = el("btn-ds-save");
  const dsReload = el("btn-ds-reload");
  if (dsSave) {
    dsSave.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      saveDeepseekSettings();
    });
  }
  if (dsReload) {
    dsReload.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      loadDeepseekForm().then((ok) => {
        if (ok) showToast("已从服务器重新读取配置。", "ok");
      });
    });
  }

  el("btn-view-prev")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    void goViewPrev();
  });
  el("btn-view-next")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    goViewNext();
  });
  el("btn-enrich-tree")?.addEventListener("click", () => void enrichSessionWithAi());
  el("btn-storyline-create")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    void storylineCreateFromUi();
  });
  el("btn-storyline-merge-dialogue")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    void storylineMergeDialogueFromUi();
  });
  el("btn-storyline-close-arc")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    void storylineCloseArcFromUi();
  });
  document.addEventListener("keydown", onGlobalNavKey);

  el("trust-level")?.addEventListener("click", (ev) => ev.stopPropagation());
  el("trust-level")?.addEventListener("mousedown", (ev) => ev.stopPropagation());
  el("trust-level")?.addEventListener("change", () => scheduleTrustDimSave());
  el("btn-trust-apply")?.addEventListener("click", (ev) => {
    ev.stopPropagation();
    void applyTrustLevelFromUi();
  });
  el("btn-cb-save")?.addEventListener("click", () => void saveCreatorBranchFromForm());

  const deckFold = el("deck-ops-fold");
  if (deckFold) {
    try {
      const saved = localStorage.getItem("deckOpsFoldOpen");
      if (saved === "0") deckFold.removeAttribute("open");
      else if (saved === "1") deckFold.setAttribute("open", "");
    } catch {
      /* ignore */
    }
    deckFold.addEventListener("toggle", () => {
      try {
        localStorage.setItem("deckOpsFoldOpen", deckFold.open ? "1" : "0");
      } catch {
        /* ignore */
      }
    });
  }
}

const fileInputBoot = el("file-input");
if (fileInputBoot) fileInputBoot.disabled = true;

wire();

async function boot() {
  try {
    await loadConfig();
    await loadDeepseekForm();
    void refreshUploadRecords();
    await loadScript("sample");
  } catch (e) {
    setFlash(String(e.message), "err");
  } finally {
    if (fileInputBoot) fileInputBoot.disabled = false;
  }
}
void boot();
