let sessionId = null;
/** 信道批量撤回：勾选中的 turn_id（与 stableTurnIdFromLine 一致） */
const channelBatchUndoSelected = new Set();
let toastTimer = null;

/** 供 localStorage 恢复：无 upload 时表示当前会话来自「内置剧本 load-script」的 key（如 sample） */
let restoreHintIndexedKey = null;

const LINGXI_LS_RESTORE = "lingxi_restore_v1";

function persistSessionRestore(data) {
  if (!data || !data.session_id) return;
  if (typeof location !== "undefined" && location.protocol === "file:") return;
  try {
    const uploadRaw = data.upload_saved_rel_path && String(data.upload_saved_rel_path).trim();
    const uploadRel = uploadRaw ? uploadRaw.replace(/\\/g, "/") : null;
    const indexedKey = uploadRel ? null : restoreHintIndexedKey || null;
    localStorage.setItem(
      LINGXI_LS_RESTORE,
      JSON.stringify({
        v: 1,
        sessionId: data.session_id,
        uploadRelPath: uploadRel,
        indexedKey,
      })
    );
  } catch {
    /* ignore quota / private mode */
  }
}

/**
 * 刷新后恢复：先拉内存会话；若后端已重启则按磁盘 rel 或内置 key 重建会话。
 * @returns {Promise<boolean>}
 */
async function tryRestoreSession() {
  if (typeof location !== "undefined" && location.protocol === "file:") return false;
  let saved = null;
  try {
    const raw = localStorage.getItem(LINGXI_LS_RESTORE);
    if (raw) saved = JSON.parse(raw);
  } catch {
    return false;
  }
  if (!saved || saved.v !== 1 || !saved.sessionId) return false;

  const applyUploadUiAfterRender = (data) => {
    const rel = data && data.upload_saved_rel_path;
    if (rel) {
      const p = String(rel).replace(/\\/g, "/").split("/").filter(Boolean);
      lastUploadFilename = p[p.length - 1] || "script.txt";
      const dn = deriveWorkDisplayName(data);
      setScriptSourceUI("upload", dn === "未绑定作品" ? lastUploadFilename : dn);
    }
  };

  try {
    const data = await apiGet("/api/session/" + encodeURIComponent(saved.sessionId));
    sessionOpEpoch++;
    if (data.upload_saved_rel_path) {
      restoreHintIndexedKey = null;
      hasSuccessfulUploadSession = true;
    } else {
      restoreHintIndexedKey = saved.indexedKey || "sample";
      hasSuccessfulUploadSession = false;
      lastUploadFilename = null;
    }
    renderState(data);
    if (data.upload_saved_rel_path) applyUploadUiAfterRender(data);
    else setScriptSourceUI("sample", null);
    void refreshUploadRecords();
    showToast("已恢复上次的阅读与对话进度。", "ok", 3200);
    return true;
  } catch {
    /* 会话已在服务端失效，尝试磁盘或内置剧本 */
  }

  if (saved.uploadRelPath && String(saved.uploadRelPath).trim()) {
    try {
      sessionOpEpoch++;
      setFlash("", "");
      const data = await apiPostJson("/api/session/load-from-saved", {
        rel_path: String(saved.uploadRelPath).trim(),
      });
      restoreHintIndexedKey = null;
      hasSuccessfulUploadSession = true;
      sessionOpEpoch++;
      renderState(data);
      applyUploadUiAfterRender(data);
      void refreshUploadRecords();
      showToast("后端已重启：已从本机作品自动重新打开。", "ok", 4500);
      return true;
    } catch {
      /* fall through */
    }
  }

  if (saved.indexedKey && String(saved.indexedKey).trim()) {
    const key = String(saved.indexedKey).trim();
    const myEpoch = ++sessionOpEpoch;
    try {
      setFlash("", "");
      lastUploadFilename = null;
      const data = await api("/api/session/load-script/" + encodeURIComponent(key), { method: "POST" });
      if (myEpoch !== sessionOpEpoch) return false;
      restoreHintIndexedKey = key;
      hasSuccessfulUploadSession = false;
      renderState(data);
      setScriptSourceUI("sample", null);
      void refreshUploadRecords();
      showToast("后端已重启：已重新载入内置剧本。", "ok", 3500);
      return true;
    } catch {
      /* fall through */
    }
  }

  try {
    localStorage.removeItem(LINGXI_LS_RESTORE);
  } catch {
    /* ignore */
  }
  return false;
}

/** 与后端 READING_PAGE_CHARS / state.reading_page_chars 同步（默认 400，限制 300～500） */
let VIEW_MAX_CHARS = 400;

function clampReadingChars(n) {
  const x = Number(n);
  if (!Number.isFinite(x)) return 400;
  return Math.max(300, Math.min(500, Math.floor(x)));
}

const LINGXI_LS_APP_MODE = "lingxi_app_mode";
const LINGXI_LS_READ_FONT = "lingxi_read_font";
const LINGXI_LS_READ_FONT_SIZE = "lingxi_read_font_size";
const LINGXI_LS_BG_PRESET = "lingxi_read_bg_preset";

function getAppMode() {
  try {
    const v = localStorage.getItem(LINGXI_LS_APP_MODE);
    if (v === "read" || v === "workbench") return v;
  } catch {
    /* ignore */
  }
  return "workbench";
}

function syncAppModeDom() {
  const mode = getAppMode();
  const wb = el("view-workbench");
  const rd = el("view-read");
  const bW = el("btn-mode-workbench");
  const bR = el("btn-mode-read");
  if (wb) wb.hidden = mode !== "workbench";
  if (rd) rd.hidden = mode !== "read";
  if (bW) bW.classList.toggle("is-active", mode === "workbench");
  if (bR) bR.classList.toggle("is-active", mode === "read");
  document.body.dataset.appMode = mode;
}

function setAppMode(mode) {
  if (mode !== "workbench" && mode !== "read") return;
  closeReadChannelDrawer();
  try {
    localStorage.setItem(LINGXI_LS_APP_MODE, mode);
  } catch {
    /* ignore */
  }
  syncAppModeDom();
  if (lastSessionStateSnapshot) renderState(lastSessionStateSnapshot, { preserveFlash: true });
}

function isReadContinuousView() {
  return getAppMode() === "read";
}

function readChannelDrawerEl() {
  return el("read-channel-drawer");
}

/** 信道插入字符偏移（当前阅读屏正文内）；用于竖标定位 */
let readSpotChannelOffset = null;
/** 点击锚点：插入点前后原文片段 + 回退偏移 + 阅读分段索引，侧栏打开后正文变窄时按原文重算偏移 */
let readSpotAnchor = null;
let readSpotMarkerCleanup = null;
/** 为 true 时：正文点击不再改锚点；侧栏未关闭前仍会因滚动对齐竖线 */
let readSpotInsertLocked = false;
/** 阅读壳 padding 过渡结束监听（与 bindReadSpotMarkerSync 分开，避免被频繁 unbind 误删） */
let readSpotShellTransitionCleanup = null;
/** 「本线收稿」对话框：定稿目标线 id 与展示名 */
let harvestPendingLineId = "";
let harvestPendingDisplayName = "";

function readChannelDrawerIsOpen() {
  const d = readChannelDrawerEl();
  return !!(d && d.classList.contains("is-open"));
}

function syncReadSpotInsertLockUi() {
  const open = readChannelDrawerIsOpen();
  const hasOffset = readSpotChannelOffset != null || readSpotAnchor != null;
  const bc = el("btn-read-spot-confirm");
  const bu = el("btn-read-spot-unlock");
  const m = el("read-spot-marker");
  if (bc) {
    bc.hidden = !(open && !readSpotInsertLocked && hasOffset);
  }
  if (bu) {
    bu.hidden = !(open && readSpotInsertLocked);
  }
  if (m) {
    m.classList.toggle("is-offset-locked", !!(open && readSpotInsertLocked && hasOffset));
  }
  document.body.classList.toggle("read-spot-insert-locked", !!(open && readSpotInsertLocked));
}

function unbindReadSpotMarkerSync() {
  if (typeof readSpotMarkerCleanup === "function") {
    try {
      readSpotMarkerCleanup();
    } catch {
      /* ignore */
    }
    readSpotMarkerCleanup = null;
  }
}

function rangeAtOffsetInPre(pre, offset) {
  if (!pre) return null;
  const text = pre.textContent || "";
  const max = text.length;
  const o = Math.max(0, Math.min(max, Math.floor(Number(offset) || 0)));
  const range = document.createRange();
  let remain = o;
  const w = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT, null);
  let n;
  let lastText = null;
  while ((n = w.nextNode())) {
    lastText = n;
    const len = n.textContent.length;
    if (remain < len) {
      range.setStart(n, remain);
      range.collapse(true);
      return range;
    }
    if (remain === len) {
      range.setStart(n, len);
      range.collapse(true);
      return range;
    }
    remain -= len;
  }
  if (lastText && o === max && max > 0) {
    range.setStart(lastText, lastText.textContent.length);
    range.collapse(true);
    return range;
  }
  return null;
}

function hideReadSpotMarker() {
  if (typeof readSpotShellTransitionCleanup === "function") {
    try {
      readSpotShellTransitionCleanup();
    } catch {
      /* ignore */
    }
    readSpotShellTransitionCleanup = null;
  }
  readSpotChannelOffset = null;
  readSpotAnchor = null;
  readSpotInsertLocked = false;
  unbindReadSpotMarkerSync();
  const m = el("read-spot-marker");
  const rail = el("read-spot-marker-rail");
  if (rail) {
    rail.style.width = "";
    rail.style.height = "";
    rail.style.transform = "";
  }
  if (m) {
    m.hidden = true;
    m.classList.remove("is-visible", "is-offset-locked");
    m.removeAttribute("title");
    m.style.top = "";
    m.style.left = "";
    m.style.height = "";
  }
  document.body.classList.remove("read-spot-insert-locked");
  syncReadSpotInsertLockUi();
}

/** 仅同步滚动平移：插入点在正文内的坐标不变，不把竖线「挪」到别处 */
function syncReadSpotMarkerRail(pre) {
  const rail = el("read-spot-marker-rail");
  if (!rail || !pre) return;
  rail.style.width = pre.scrollWidth + "px";
  rail.style.height = pre.scrollHeight + "px";
  rail.style.transform = "translate(" + -pre.scrollLeft + "px," + -pre.scrollTop + "px)";
}

/** 信道回合稳定 id（新存档有 turn_id；旧档用 legacy- 序号） */
function stableTurnIdFromLine(line, pairIndex) {
  const t = line && line.turn_id;
  if (t != null && String(t).trim() !== "") return String(t);
  return "legacy-" + pairIndex;
}

/** 并入游标：与后端一致的非负整数；兼容 JSON 里以字符串形式出现的数字 */
function mergeTranscriptUptoFromPayload(data) {
  if (!data || data.storyline_merge_transcript_upto == null || data.storyline_merge_transcript_upto === "") return 0;
  const n = Math.floor(Number(data.storyline_merge_transcript_upto));
  return Number.isNaN(n) ? 0 : Math.max(0, n);
}

/** 从当前 DOM 读取已勾选轮次的 turn_id（避免 Set 与 prune 不同步导致批量提交为空） */
function collectCheckedBatchUndoTurnIdsFromDom() {
  const tr = el("transcript");
  const out = [];
  if (!tr) return out;
  tr.querySelectorAll(".im-turn-select-cb:checked").forEach((cb) => {
    if (!(cb instanceof HTMLInputElement) || cb.disabled) return;
    const wrap = cb.closest(".im-turn");
    const tid = wrap && wrap.getAttribute("data-turn-id");
    if (tid) out.push(String(tid));
  });
  return out;
}

function batchUndoMinRoundForTurnIds(data, ids) {
  const want = new Set((ids || []).map((x) => String(x)));
  if (!want.size) return null;
  const lines = (data && data.transcript) || [];
  let pairIndex = 0;
  let minR = null;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line || line.role !== "audience") continue;
    const tid = stableTurnIdFromLine(line, pairIndex);
    pairIndex++;
    if (want.has(tid)) {
      if (minR == null || pairIndex < minR) minR = pairIndex;
    }
    const nxt = i + 1 < lines.length ? lines[i + 1] : null;
    if (nxt && nxt.role === "character") i++;
  }
  return minR;
}

function pruneChannelBatchUndoSelection(data) {
  const lines = (data && data.transcript) || [];
  const mtu = mergeTranscriptUptoFromPayload(data);
  const valid = new Set();
  let pairIndex = 0;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line || line.role !== "audience") continue;
    if (i >= mtu) valid.add(stableTurnIdFromLine(line, pairIndex));
    pairIndex++;
    const nxt = i + 1 < lines.length ? lines[i + 1] : null;
    if (nxt && nxt.role === "character") i++;
  }
  [...channelBatchUndoSelected].forEach((id) => {
    if (!valid.has(id)) channelBatchUndoSelected.delete(id);
  });
}

function syncChannelBatchUndoBar() {
  const data = lastSessionStateSnapshot;
  const bar = el("channel-batch-undo-bar");
  const sum = el("channel-batch-undo-summary");
  const btnDo = el("btn-channel-batch-undo");
  const btnClr = el("btn-channel-batch-clear");
  if (!bar || !sum || !btnDo || !btnClr) return;
  const domIds = collectCheckedBatchUndoTurnIdsFromDom();
  const n = domIds.length > 0 ? domIds.length : channelBatchUndoSelected.size;
  const blocked = !!(data && data.storyline_chat_blocked);
  const ended = !!(data && data.ended);
  const hasTranscript = !!(data && Array.isArray(data.transcript) && data.transcript.length);
  const can = !!sessionId && !blocked && !ended && hasTranscript;
  if (!can || n === 0) {
    bar.hidden = true;
    btnDo.disabled = true;
    btnClr.disabled = true;
    return;
  }
  bar.hidden = false;
  const idsForHint = domIds.length ? domIds : [...channelBatchUndoSelected];
  const minR = data ? batchUndoMinRoundForTurnIds(data, idsForHint) : null;
  sum.textContent =
    minR != null
      ? "已选 " + n + " 轮 · 将从第 " + minR + " 轮起截断至末尾（含该轮及之后）"
      : "已选 " + n + " 轮 · 将截断至末尾";
  btnDo.disabled = n < 1;
  btnClr.disabled = n < 1;
}

/** 持久化的 read_context_anchor → resolveReadSpotOffsetFromAnchor 所需结构 */
function normalizeStoredReadAnchor(raw) {
  if (!raw || typeof raw !== "object") return null;
  const before = raw.before != null ? String(raw.before) : "";
  const after = raw.after != null ? String(raw.after) : "";
  const ofb = Math.max(
    0,
    Math.floor(
      Number(raw.o_fallback != null ? raw.o_fallback : raw.oFallback != null ? raw.oFallback : 0)
    )
  );
  let vc = null;
  if (raw.view_chunk != null) vc = Math.floor(Number(raw.view_chunk));
  else if (raw.viewChunk != null) vc = Math.floor(Number(raw.viewChunk));
  if (vc != null && (Number.isNaN(vc) || vc < 0)) vc = null;
  if (!before && !after && ofb === 0 && vc == null) return null;
  return { before: before, after: after, oFallback: ofb, viewChunk: vc };
}

function findAudienceLineByTurnId(turnId) {
  const lines = (lastSessionStateSnapshot && lastSessionStateSnapshot.transcript) || [];
  let pairIndex = 0;
  for (let i = 0; i < lines.length; i++) {
    const a = lines[i];
    if (!a || a.role !== "audience") continue;
    const id = stableTurnIdFromLine(a, pairIndex);
    pairIndex++;
    const b = i + 1 < lines.length ? lines[i + 1] : null;
    if (b && b.role === "character") i++;
    if (String(id) === String(turnId)) return a;
  }
  return null;
}

function formatChannelAnchorLabelFromAud(aud) {
  const bi = Math.floor(Number(aud && aud.beat_index != null ? aud.beat_index : 0));
  const ci = Math.floor(Number(aud && aud.chunk_index != null ? aud.chunk_index : 0));
  const hasCtx = !!(aud && aud.read_context_anchor && (aud.read_context_anchor.before || aud.read_context_anchor.after));
  const coRaw = aud && aud.chunk_char_offset;
  const co = coRaw == null || coRaw === "" ? null : Math.floor(Number(coRaw));
  const seg = bi + 1;
  const page = ci + 1;
  if (hasCtx) return "第 " + seg + " 段 · 第 " + page + " 页 · 文内上下文定位";
  if (co != null && Number.isFinite(co)) return "第 " + seg + " 段 · 第 " + page + " 页 · 约第 " + (co + 1) + " 字";
  return "第 " + seg + " 段 · 第 " + page + " 页 · 页末";
}

function scrollPreToCharOffsetInCurrentChunk(pre, charOffsetOrNull) {
  if (!pre) return;
  const text = pre.textContent || "";
  let o;
  if (charOffsetOrNull == null || charOffsetOrNull === "" || !Number.isFinite(Number(charOffsetOrNull))) {
    o = Math.max(0, text.length > 0 ? text.length - 1 : 0);
  } else {
    o = Math.max(0, Math.min(text.length, Math.floor(Number(charOffsetOrNull))));
  }
  const range = rangeAtOffsetInPre(pre, o);
  if (!range) return;
  const rect = range.getBoundingClientRect();
  const pr = pre.getBoundingClientRect();
  const relTop = rect.top - pr.top + pre.scrollTop;
  const target = relTop - pre.clientHeight * 0.28;
  pre.scrollTop = Math.max(0, Math.min(pre.scrollHeight - pre.clientHeight, target));
}

function pulseReadBodyChannelHighlight() {
  const pre = el("beat-body");
  if (!pre) return;
  pre.classList.remove("read-body--channel-anchor-pulse");
  void pre.offsetWidth;
  pre.classList.add("read-body--channel-anchor-pulse");
  window.setTimeout(() => pre.classList.remove("read-body--channel-anchor-pulse"), 1200);
}

function ensureReadChannelDrawerOpen() {
  const d = readChannelDrawerEl();
  if (!d) return;
  if (!d.classList.contains("is-open")) {
    d.classList.add("is-open");
    d.setAttribute("aria-hidden", "false");
    document.body.classList.add("read-channel-drawer-open");
  }
}

function jumpTranscriptToTurnId(turnId) {
  const tr = el("transcript");
  if (!tr || turnId == null) return;
  const esc = String(turnId).replace(/\\/g, "\\\\").replace(/"/g, '\\"');
  const row = tr.querySelector("[data-turn-id=\"" + esc + "\"]");
  if (!row) {
    showToast("未找到该条对话。", "warn", 3600);
    return;
  }
  ensureReadChannelDrawerOpen();
  row.scrollIntoView({ block: "nearest", behavior: "smooth" });
  row.classList.remove("im-turn--flash");
  void row.offsetWidth;
  row.classList.add("im-turn--flash");
  window.setTimeout(() => row.classList.remove("im-turn--flash"), 1400);
}

function channelTurnsForCurrentReadPage(data) {
  const lines = Array.isArray(data.transcript) ? data.transcript : [];
  const curBi = typeof data.beat_index === "number" ? Math.floor(data.beat_index) : 0;
  const cont = isReadContinuousView();
  const vChunk = cont ? 0 : typeof viewIndex === "number" && !Number.isNaN(viewIndex) ? viewIndex : 0;
  const out = [];
  let pairIndex = 0;
  for (let i = 0; i < lines.length; i++) {
    const a = lines[i];
    if (!a || a.role !== "audience") continue;
    const b = i + 1 < lines.length ? lines[i + 1] : null;
    const bi = Math.floor(Number(a.beat_index != null ? a.beat_index : 0));
    if (bi !== curBi) {
      if (b && b.role === "character") i++;
      continue;
    }
    const ci = Math.floor(Number(a.chunk_index != null ? a.chunk_index : 0));
    if (!cont && ci !== vChunk) {
      if (b && b.role === "character") i++;
      continue;
    }
    const turnId = stableTurnIdFromLine(a, pairIndex);
    out.push({ turnId: turnId, aud: a, ch: b && b.role === "character" ? b : null, pairIndex: pairIndex });
    pairIndex++;
    if (b && b.role === "character") i++;
  }
  return out;
}

function refreshChannelAnchorRail() {
  const host = el("read-channel-anchor-markers");
  const pre = el("beat-body");
  const snap = lastSessionStateSnapshot;
  if (!host || !pre) return;
  host.innerHTML = "";
  if (!snap || lastStateEnded || !snap.current_beat) return;
  const turns = channelTurnsForCurrentReadPage(snap);
  if (!turns.length) return;
  const chunkText = pre.textContent || "";
  const clusters = new Map();
  for (let t = 0; t < turns.length; t++) {
    const item = turns[t];
    const aobj = normalizeStoredReadAnchor(item.aud.read_context_anchor);
    let o = null;
    if (aobj) o = resolveReadSpotOffsetFromAnchor(chunkText, aobj);
    if (o == null) {
      let coff = item.aud.chunk_char_offset;
      if (coff == null || coff === "") {
        o = Math.max(0, chunkText.length > 0 ? chunkText.length - 1 : 0);
      } else {
        o = Math.max(0, Math.min(chunkText.length, Math.floor(Number(coff))));
      }
    }
    const key = String(o);
    if (!clusters.has(key)) clusters.set(key, []);
    clusters.get(key).push({ item: item, offset: o });
  }
  clusters.forEach((list) => {
    if (!list.length) return;
    const offset = list[0].offset;
    const range = rangeAtOffsetInPre(pre, offset);
    if (!range) return;
    const r = range.getBoundingClientRect();
    const pr = pre.getBoundingClientRect();
    const x = pre.scrollLeft + (r.left - pr.left + (r.width || 0) / 2);
    const y = pre.scrollTop + (r.top - pr.top + (r.height || 0) / 2);
    const wrap = document.createElement("div");
    wrap.className = "read-channel-anchor-cluster";
    wrap.style.left = x + "px";
    wrap.style.top = y + "px";
    list.forEach((entry, j) => {
      const item = entry.item;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "read-channel-anchor-marker";
      btn.setAttribute("data-turn-id", item.turnId);
      btn.title =
        "信道对话（第 " +
        (Math.floor(Number(item.aud.beat_index != null ? item.aud.beat_index : 0)) + 1) +
        " 段）· 按保存的正文前后文定位；点此跳转到侧栏";
      btn.textContent = list.length > 1 ? String(j + 1) : "·";
      btn.setAttribute("aria-label", "跳转到信道对话");
      btn.addEventListener("click", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        jumpTranscriptToTurnId(item.turnId);
      });
      wrap.appendChild(btn);
    });
    host.appendChild(wrap);
  });
  syncReadSpotMarkerRail(pre);
}

async function navigateReadFromTranscriptTurnId(turnId) {
  const aud = findAudienceLineByTurnId(turnId);
  const snap = lastSessionStateSnapshot;
  if (!sessionId || !snap || !aud) {
    showToast("未找到该轮对话。", "warn", 3200);
    return;
  }
  const bi = Math.max(0, Math.floor(Number(aud.beat_index != null ? aud.beat_index : 0)));
  const ci = Math.max(0, Math.floor(Number(aud.chunk_index != null ? aud.chunk_index : 0)));
  const curBi = typeof snap.beat_index === "number" ? snap.beat_index : 0;
  try {
    if (bi !== curBi) {
      const data = await apiPostJson("/api/session/" + encodeURIComponent(sessionId) + "/go-beat", {
        beat_index: bi,
      });
      renderState(data, { preserveFlash: true, viewAnchor: "first" });
      scrollMainStoryIntoView();
    }
    const cont = isReadContinuousView();
    const maxC = Math.max(0, viewChunks.length - 1);
    viewIndex = cont ? 0 : Math.max(0, Math.min(maxC, ci));
    updateViewportUI();
    requestAnimationFrame(() => {
      const pre2 = el("beat-body");
      if (!pre2) return;
      const t = pre2.textContent || "";
      const aobj = normalizeStoredReadAnchor(aud.read_context_anchor);
      let off = null;
      if (aobj) off = resolveReadSpotOffsetFromAnchor(t, aobj);
      if (off == null && aud.chunk_char_offset != null && aud.chunk_char_offset !== "") {
        const c = Math.floor(Number(aud.chunk_char_offset));
        if (Number.isFinite(c)) off = Math.max(0, Math.min(t.length, c));
      }
      if (off == null) off = 0;
      scrollPreToCharOffsetInCurrentChunk(pre2, off);
      pulseReadBodyChannelHighlight();
    });
  } catch (e) {
    showToast(String(e.message), "err", 6500);
  }
}

function wireChannelTranscriptBookmarkClicks() {
  const tr = el("transcript");
  if (!tr || tr.dataset.channelChipWired === "1") return;
  tr.dataset.channelChipWired = "1";
  tr.addEventListener("click", (ev) => {
    const chip = ev.target.closest(".im-anchor-chip");
    if (!chip) return;
    ev.preventDefault();
    const turn = chip.closest(".im-turn");
    const tid = turn && turn.getAttribute("data-turn-id");
    if (!tid) return;
    void navigateReadFromTranscriptTurnId(tid);
  });
}

/**
 * 竖线锚定在「当前阅读屏正文」内的字符偏移（与点击解析一致；连续阅读模式下发消息仍传 viewport_chunk_index=0，后端按整段正文处理）。
 */
function positionReadSpotMarker(pre, offset) {
  const m = el("read-spot-marker");
  const rail = el("read-spot-marker-rail");
  if (!m || !pre || !rail) return;
  const range = rangeAtOffsetInPre(pre, offset);
  if (!range) {
    if (m) {
      m.hidden = true;
      m.classList.remove("is-visible");
    }
    return;
  }
  const r = range.getBoundingClientRect();
  const preRect = pre.getBoundingClientRect();
  const x = pre.scrollLeft + r.left - preRect.left;
  const y = pre.scrollTop + r.top - preRect.top;
  const h = Math.max(r.height || 0, 16);

  syncReadSpotMarkerRail(pre);
  m.style.left = x + "px";
  m.style.top = y + "px";
  m.style.height = h + "px";
  m.hidden = false;
  m.classList.add("is-visible");
  const ord = Math.floor(Number(offset) || 0) + 1;
  m.setAttribute(
    "title",
    "插入锚点：正文第 " +
      ord +
      " 字处（当前屏内偏移）。发送对话时会传给服务器；「本线收稿」并稿时界定符优先插在此坐标（与分页算法一致）。滚动时竖线随文移动。"
  );
}

const READ_SPOT_CTX_BEFORE = 48;
const READ_SPOT_CTX_AFTER = 48;

function buildReadSpotAnchor(text, offset) {
  const t = text != null ? String(text) : "";
  const o = Math.max(0, Math.min(t.length, Math.floor(Number(offset) || 0)));
  const vc = isReadContinuousView() ? 0 : typeof viewIndex === "number" && !Number.isNaN(viewIndex) ? viewIndex : 0;
  return {
    before: t.slice(Math.max(0, o - READ_SPOT_CTX_BEFORE), o),
    after: t.slice(o, Math.min(t.length, o + READ_SPOT_CTX_AFTER)),
    oFallback: o,
    viewChunk: vc,
  };
}

/**
 * 在「当前 #beat-body 全文」中根据插入点前后原文找回偏移；多解时取离 oFallback 最近者。
 * 用于侧栏打开后 padding/重排导致像素定位漂移时，仍以语义位置为准。
 */
function resolveReadSpotOffsetFromAnchor(text, anchor) {
  if (!anchor || text == null) return null;
  const t = String(text);
  const fb = Math.max(0, Math.min(t.length, Math.floor(Number(anchor.oFallback) || 0)));
  if (!isReadContinuousView() && anchor.viewChunk != null && typeof viewIndex === "number" && !Number.isNaN(viewIndex)) {
    if (Math.floor(Number(anchor.viewChunk)) !== Math.floor(viewIndex)) {
      return null;
    }
  }
  const before = anchor.before != null ? String(anchor.before) : "";
  const after = anchor.after != null ? String(anchor.after) : "";
  if (!before && !after) return fb;
  const cands = [];
  for (let i = 0; i <= t.length; i++) {
    const okAfter = !after || t.slice(i, i + after.length) === after;
    const okBefore = !before || (i >= before.length && t.slice(i - before.length, i) === before);
    if (okAfter && okBefore) cands.push(i);
  }
  if (!cands.length) return fb;
  if (cands.includes(fb)) return fb;
  if (cands.length === 1) return cands[0];
  cands.sort((a, b) => {
    const da = Math.abs(a - fb) - Math.abs(b - fb);
    if (da !== 0) return da;
    return a - b;
  });
  return cands[0];
}

function syncReadSpotFromAnchor(pre) {
  if (!pre) return;
  const t = pre.textContent || "";
  if (readSpotAnchor) {
    readSpotChannelOffset = resolveReadSpotOffsetFromAnchor(t, readSpotAnchor);
  }
  if (readSpotChannelOffset == null) {
    const m = el("read-spot-marker");
    if (m) {
      m.hidden = true;
      m.classList.remove("is-visible");
    }
    return;
  }
  positionReadSpotMarker(pre, readSpotChannelOffset);
}

function bindReadSpotMarkerSync(pre) {
  unbindReadSpotMarkerSync();
  if (!pre) return;
  let resizeTimer = 0;
  let roTimer = 0;
  let ro = null;
  const onScroll = () => {
    syncReadSpotMarkerRail(pre);
    if (readSpotChannelOffset == null && readSpotAnchor == null) return;
    if (readSpotAnchor) syncReadSpotFromAnchor(pre);
    else if (readSpotChannelOffset != null) positionReadSpotMarker(pre, readSpotChannelOffset);
  };
  const onResize = () => {
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = window.setTimeout(() => {
      resizeTimer = 0;
      if (readSpotAnchor) syncReadSpotFromAnchor(pre);
      else if (readSpotChannelOffset != null) positionReadSpotMarker(pre, readSpotChannelOffset);
      const ax = el("read-channel-anchor-markers");
      if (ax && ax.childElementCount) refreshChannelAnchorRail();
      syncReadSpotMarkerRail(pre);
    }, 60);
  };
  pre.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("resize", onResize, { passive: true });
  if (typeof ResizeObserver !== "undefined") {
    ro = new ResizeObserver(() => {
      if (roTimer) clearTimeout(roTimer);
      roTimer = window.setTimeout(() => {
        roTimer = 0;
        if (readSpotAnchor) syncReadSpotFromAnchor(pre);
        else if (readSpotChannelOffset != null) positionReadSpotMarker(pre, readSpotChannelOffset);
        const ax = el("read-channel-anchor-markers");
        if (ax && ax.childElementCount) refreshChannelAnchorRail();
        syncReadSpotMarkerRail(pre);
      }, 20);
    });
    ro.observe(pre);
  }
  readSpotMarkerCleanup = () => {
    if (resizeTimer) clearTimeout(resizeTimer);
    if (roTimer) clearTimeout(roTimer);
    if (ro) {
      try {
        ro.disconnect();
      } catch {
        /* ignore */
      }
      ro = null;
    }
    pre.removeEventListener("scroll", onScroll);
    window.removeEventListener("resize", onResize);
  };
}

/** @param {number|undefined} fromCharOffset 在正文内的字符偏移；省略则不显示插入标记 */
function openReadChannelDrawer(fromCharOffset) {
  const d = readChannelDrawerEl();
  if (!d) return;
  if (typeof readSpotShellTransitionCleanup === "function") {
    try {
      readSpotShellTransitionCleanup();
    } catch {
      /* ignore */
    }
    readSpotShellTransitionCleanup = null;
  }
  readSpotInsertLocked = false;
  d.classList.add("is-open");
  d.setAttribute("aria-hidden", "false");
  document.body.classList.add("read-channel-drawer-open");
  const pre = el("beat-body");
  if (typeof fromCharOffset === "number" && !Number.isNaN(fromCharOffset) && pre) {
    const T = pre.textContent || "";
    const oRaw = Math.max(0, Math.min(T.length, Math.floor(fromCharOffset)));
    readSpotAnchor = buildReadSpotAnchor(T, oRaw);
    readSpotChannelOffset = oRaw;
    const place = () => {
      if (!readChannelDrawerIsOpen()) return;
      if (readSpotChannelOffset == null && readSpotAnchor == null) return;
      syncReadSpotFromAnchor(pre);
      bindReadSpotMarkerSync(pre);
      syncReadSpotInsertLockUi();
    };
    requestAnimationFrame(() => {
      place();
      requestAnimationFrame(() => {
        place();
        window.setTimeout(place, 40);
        window.setTimeout(place, 120);
        window.setTimeout(place, 340);
      });
    });
    const shell = document.querySelector("#view-read .panel-read-shell");
    if (shell) {
      const onTransEnd = (ev) => {
        if (ev.target !== shell || ev.propertyName !== "padding-right") return;
        if ((readSpotChannelOffset != null || readSpotAnchor != null) && pre && readChannelDrawerIsOpen()) {
          syncReadSpotFromAnchor(pre);
          syncReadSpotMarkerRail(pre);
        }
      };
      shell.addEventListener("transitionend", onTransEnd);
      readSpotShellTransitionCleanup = () => {
        shell.removeEventListener("transitionend", onTransEnd);
      };
    }
  } else {
    hideReadSpotMarker();
  }
  syncReadSpotInsertLockUi();
  const ta = el("msg");
  if (ta) window.setTimeout(() => ta.focus(), 380);
}

function closeReadChannelDrawer() {
  hideReadSpotMarker();
  const d = readChannelDrawerEl();
  if (!d) return;
  d.classList.remove("is-open");
  d.setAttribute("aria-hidden", "true");
  document.body.classList.remove("read-channel-drawer-open");
  closeCharacterPicker();
}

/** 根据点击坐标得到在 #beat-body 全文中的字符偏移；用于判定点在正文字符间隙内 */
function caretOffsetInPre(pre, clientX, clientY) {
  if (!pre) return null;
  const text = pre.textContent || "";
  if (!text.length) return null;
  const rect = pre.getBoundingClientRect();
  if (rect.width < 2 || rect.height < 2) return null;
  const px = Math.max(rect.left + 1, Math.min(rect.right - 1, clientX));
  const py = Math.max(rect.top + 1, Math.min(rect.bottom - 1, clientY));
  let r = null;
  try {
    if (document.caretRangeFromPoint) r = document.caretRangeFromPoint(px, py);
    else if (document.caretPositionFromPoint) {
      const p = document.caretPositionFromPoint(px, py);
      if (p && p.offsetNode) {
        r = document.createRange();
        const node = p.offsetNode;
        const maxOff = node.nodeType === Node.TEXT_NODE ? node.length : 0;
        const off = Math.max(0, Math.min(maxOff, p.offset));
        r.setStart(node, off);
        r.collapse(true);
      }
    }
  } catch {
    return null;
  }
  if (!r) return null;
  const sc = r.startContainer;
  const so = r.startOffset;
  if (sc === pre) {
    if (so >= pre.childNodes.length) return null;
    const cn = pre.childNodes[so];
    if (cn.nodeType !== Node.TEXT_NODE) return null;
    return 0;
  }
  if (sc.nodeType !== Node.TEXT_NODE) return null;
  if (!pre.contains(sc)) return null;
  let pos = 0;
  const w = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT, null);
  let n;
  while ((n = w.nextNode())) {
    if (n === sc) return Math.max(0, Math.min(text.length, pos + so));
    pos += n.textContent.length;
  }
  return null;
}

/** 折叠插入点：与 caretOffsetInPre 相同的 DOM 映射 */
function rangeAtCollapsedOffsetInPre(pre, offset) {
  const text = pre.textContent || "";
  const o = Math.max(0, Math.min(text.length, Math.floor(Number(offset) || 0)));
  if (!text.length) return null;
  const range = document.createRange();
  const w = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT, null);
  let pos = 0;
  let n;
  while ((n = w.nextNode())) {
    const ln = n.length;
    if (pos + ln >= o) {
      range.setStart(n, o - pos);
      range.collapse(true);
      return range;
    }
    pos += ln;
  }
  let lastText = null;
  const w2 = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT, null);
  while ((n = w2.nextNode())) lastText = n;
  if (lastText && lastText.nodeType === Node.TEXT_NODE) {
    range.setStart(lastText, lastText.length);
    range.collapse(true);
    return range;
  }
  return null;
}

function pointInRectExpanded(clientX, clientY, r, padX, padY) {
  return (
    clientX >= r.left - padX &&
    clientX <= r.right + padX &&
    clientY >= r.top - padY &&
    clientY <= r.bottom + padY
  );
}

/**
 * 仅在点击点落在字形/插入 caret 的可视范围内时返回偏移（排除段间空白、行尾外侧空白等）。
 */
function caretOffsetInPreForInsert(pre, clientX, clientY) {
  const off = caretOffsetInPre(pre, clientX, clientY);
  if (off == null) return null;
  const rng = rangeAtCollapsedOffsetInPre(pre, off);
  if (!rng) return null;
  const padX = 4;
  const padY = 4;
  const rects = rng.getClientRects();
  for (let i = 0; i < rects.length; i++) {
    if (pointInRectExpanded(clientX, clientY, rects[i], padX, padY)) return off;
  }
  const br = rng.getBoundingClientRect();
  if (br.width > 1 && br.height > 0 && pointInRectExpanded(clientX, clientY, br, padX, padY)) return off;
  if (br.width <= 1 && br.height > 0) {
    if (
      Math.abs(clientX - br.left) <= 6 &&
      clientY >= br.top - padY &&
      clientY <= br.bottom + padY
    ) {
      return off;
    }
  }
  return null;
}

function applyAppearanceFromStorage() {
  let font = "sans";
  let size = 17;
  let preset = "paper";
  try {
    font = localStorage.getItem(LINGXI_LS_READ_FONT) || font;
    const sz = parseInt(localStorage.getItem(LINGXI_LS_READ_FONT_SIZE), 10);
    if (Number.isFinite(sz)) size = Math.max(14, Math.min(22, sz));
    preset = localStorage.getItem(LINGXI_LS_BG_PRESET) || preset;
  } catch {
    /* ignore */
  }
  document.documentElement.dataset.readFont = font;
  document.documentElement.style.setProperty("--read-font-size", size + "px");
  if (preset === "paper") {
    try {
      delete document.body.dataset.bgPreset;
    } catch {
      document.body.removeAttribute("data-bg-preset");
    }
  } else {
    document.body.dataset.bgPreset = preset;
  }
}

function updateFontPreviewSample() {
  const sample = el("font-preview-sample");
  const sel = el("appearance-font");
  const range = el("appearance-font-size");
  if (!sample) return;
  const font = sel ? sel.value : "sans";
  const sizeRaw = range ? parseInt(range.value, 10) : 17;
  const size = Number.isFinite(sizeRaw) ? Math.max(14, Math.min(22, sizeRaw)) : 17;
  sample.dataset.readFont = font;
  sample.style.fontSize = size + "px";
}

function syncAppearanceFormFromStorage() {
  const sel = el("appearance-font");
  const range = el("appearance-font-size");
  const preset = el("appearance-bg-preset");
  const label = el("appearance-font-size-label");
  let font = "sans";
  let size = 17;
  let pr = "paper";
  try {
    font = localStorage.getItem(LINGXI_LS_READ_FONT) || font;
    const sz = parseInt(localStorage.getItem(LINGXI_LS_READ_FONT_SIZE), 10);
    if (Number.isFinite(sz)) size = Math.max(14, Math.min(22, sz));
    pr = localStorage.getItem(LINGXI_LS_BG_PRESET) || pr;
  } catch {
    /* ignore */
  }
  if (sel && (font === "serif" || font === "system" || font === "sans")) sel.value = font;
  if (range) range.value = String(size);
  if (label) label.textContent = String(size);
  if (preset && ["paper", "ink", "sepia", "forest"].includes(pr)) preset.value = pr;
  updateFontPreviewSample();
}

function persistAppearanceFromForm() {
  const sel = el("appearance-font");
  const range = el("appearance-font-size");
  const preset = el("appearance-bg-preset");
  try {
    if (sel) localStorage.setItem(LINGXI_LS_READ_FONT, sel.value);
    if (range) localStorage.setItem(LINGXI_LS_READ_FONT_SIZE, String(parseInt(range.value, 10) || 17));
    if (preset) localStorage.setItem(LINGXI_LS_BG_PRESET, preset.value);
  } catch {
    /* ignore */
  }
  applyAppearanceFromStorage();
  updateFontPreviewSample();
}

function wireAppearanceForm() {
  const sel = el("appearance-font");
  const range = el("appearance-font-size");
  const preset = el("appearance-bg-preset");
  const label = el("appearance-font-size-label");
  if (range && label) {
    range.addEventListener("input", () => {
      label.textContent = String(range.value);
      updateFontPreviewSample();
      persistAppearanceFromForm();
    });
  }
  if (sel) sel.addEventListener("change", () => persistAppearanceFromForm());
  if (preset) preset.addEventListener("change", () => persistAppearanceFromForm());
}

function applyReadingSettingsFromPayload(data) {
  if (!data || typeof data !== "object") return;
  if (typeof data.reading_page_chars === "number") VIEW_MAX_CHARS = clampReadingChars(data.reading_page_chars);
}
let viewChunks = [""];
let viewIndex = 0;
let lastViewBeatKey = "";
/** 与「上一段」在首段时是否可回退阅读位置有关 */
let lastBeatIndex = 0;
let lastTotalBeats = 0;
let lastStateEnded = false;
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
/** 与纸本主题协调的 Mermaid 暗色变量（仍用 theme: dark，避免默认高对比青绿） */
const MERMAID_INIT_OPTIONS = {
  startOnLoad: false,
  theme: "dark",
  securityLevel: "loose",
  flowchart: { htmlLabels: false, curve: "basis", padding: 10, nodeSpacing: 50, rankSpacing: 55 },
  themeVariables: {
    darkMode: true,
    background: "#1c1a16",
    mainBkg: "#2a2620",
    secondBkg: "#242218",
    tertiaryColor: "#1c1a16",
    primaryColor: "#3a3631",
    primaryTextColor: "#ebe6dc",
    primaryBorderColor: "#768e7a",
    lineColor: "#8a8478",
    textColor: "#ebe6dc",
    nodeTextColor: "#ebe6dc",
    clusterBkg: "#242218",
    clusterBorder: "#768e7a",
    edgeLabelBackground: "#2a2620",
  },
};
/** 用于「世界线」氛围：信任支切换时轻微震动正文窗 */
let lastVariantTrusted = null;
let prevSessionIdForWorldline = null;
/** 用于正文顶栏「正在讲述……」上下文行 */
let lastSessionStateSnapshot = null;
/** 线索脉络流程图不再绑定节点点击跳转正文（仅展示结构）。保留空实现以免旧图缓存等偶发回调报错。 */
window.__narrativeBeatByNodeId = Object.create(null);
window.__narrativePageByNodeId = Object.create(null);
window.__narrativeFlowClick = function (_nodeId) {};
function formatBytes(n) {
  const x = Number(n) || 0;
  if (x < 1024) return x + " B";
  if (x < 1048576) {
    const kb = Math.round((x / 1024) * 10) / 10;
    return String(kb).replace(",", ".") + " KB";
  }
  const mb = Math.round((x / 1048576) * 10) / 10;
  return String(mb).replace(",", ".") + " MB";
}

/** 故事线等：国内展示为北京时间，如「5月9日 23:48」 */
function formatBeijingDateTime(tsSec) {
  const t = Number(tsSec);
  if (!Number.isFinite(t)) return "";
  const d = new Date(t * 1000);
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      timeZone: "Asia/Shanghai",
      month: "long",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(d);
  } catch {
    return d.toLocaleString("zh-CN");
  }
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

function fillUploadRecordsList(ups, list, st, statusLine) {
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
  const listRead = el("read-upload-records-list");
  const stRead = el("read-upload-records-status");

  const applyFileProtocol = () => {
    const msg =
      "当前是本地文件 (file://)，无法请求接口。请在文件夹 h:\\demo_tengxun 下运行 python run.py，再用浏览器打开终端里显示的 http://127.0.0.1:端口（不要用双击打开 html）。";
    if (list && st) {
      st.textContent = msg;
      list.innerHTML = "";
    }
    if (listRead && stRead) {
      stRead.textContent = msg;
      listRead.innerHTML = "";
    }
  };

  if (!list && !listRead) return;
  if (typeof location !== "undefined" && location.protocol === "file:") {
    applyFileProtocol();
    return;
  }

  const fillBoth = (ups, line) => {
    if (list && st) fillUploadRecordsList(ups, list, st, line);
    if (listRead && stRead) fillUploadRecordsList(ups, listRead, stRead, line);
  };

  const bootUps = parseBootSavedScripts();
  if (bootUps.length) {
    fillBoth(bootUps, "");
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
    fillBoth(ups, "");
  } catch (e) {
    if (bootUps.length) {
      const line =
        "服务器列表接口不可用（" +
        String(e.message).replace(/\s+/g, " ").slice(0, 200) +
        "）。上方列表来自打开页面时的内嵌数据，一般仍可用；点「打开」同样需要当前地址下的后端。请关闭旧终端后重新执行 python run.py 并强制刷新本页 (Ctrl+F5)。";
      if (list && st) st.textContent = line;
      if (listRead && stRead) stRead.textContent = line;
    } else {
      const err = "上传记录加载失败：" + String(e.message);
      if (list && st) st.textContent = err;
      if (listRead && stRead) stRead.textContent = err;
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
    restoreHintIndexedKey = null;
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
    el("dlg-read-load-script")?.close();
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
    line.textContent = `正在讲述：${work} · 已读至文末`;
    return;
  }
  if (isReadContinuousView()) {
    line.textContent = `正在讲述：${work} · 全文（阅读模式不分页）`;
    return;
  }
  const total = Math.max(1, viewChunks.length);
  const ci = Math.min(viewIndex + 1, total);
  line.textContent = `正在讲述：${work} · ${ci}/${total} · 每段约 ${VIEW_MAX_CHARS} 字（本地分页）`;
}

function updateViewportUI() {
  const keepAnchor =
    readChannelDrawerIsOpen() &&
    (readSpotAnchor != null ||
      (readSpotChannelOffset != null && readSpotChannelOffset !== undefined));
  if (!keepAnchor) {
    hideReadSpotMarker();
  }
  const pre = el("beat-body");
  const ind = el("view-indicator");
  const prevBtn = el("btn-view-prev");
  const nextBtn = el("btn-view-next");
  if (!pre) return;
  const total = Math.max(1, viewChunks.length);
  viewIndex = Math.max(0, Math.min(viewIndex, total - 1));
  pre.textContent = viewChunks[viewIndex] || "";
  const wcc = el("beat-body-char-count");
  if (wcc) {
    const chunk = viewChunks[viewIndex] || "";
    const n = [...chunk].length;
    wcc.textContent = n.toLocaleString("zh-CN") + " 字";
    const total = viewChunks.reduce((acc, c) => acc + [...c].length, 0);
    if (viewChunks.length > 1) {
      wcc.title =
        "第 " +
        (viewIndex + 1) +
        "/" +
        viewChunks.length +
        " 段 · 正文共 " +
        total.toLocaleString("zh-CN") +
        " 字";
    } else if (isReadContinuousView()) {
      wcc.title = "正文全文（阅读模式不分页）";
    } else {
      wcc.title = total ? "正文共 " + total.toLocaleString("zh-CN") + " 字" : "";
    }
  }
  if (ind) {
    if (isReadContinuousView()) {
      ind.textContent = "全文";
      ind.title = "阅读模式：正文一次性展示，不按字数分页";
    } else {
      ind.textContent = `${viewIndex + 1}/${total}`;
      ind.title = `正文分段 ${viewIndex + 1}/${total} · 每段至多约 ${VIEW_MAX_CHARS} 字（按句切分，本地计算）`;
    }
  }
  const canPrevChunk = viewIndex > 0;
  const canPrevBeat = !!sessionId && lastTotalBeats > 0 && (lastBeatIndex > 0 || lastStateEnded);
  if (prevBtn) prevBtn.disabled = !(canPrevChunk || (viewIndex <= 0 && canPrevBeat));
  if (nextBtn) nextBtn.disabled = !!lastStateEnded;
  updateBeatContextRail();
  requestAnimationFrame(() => {
    if (keepAnchor && (readSpotChannelOffset != null || readSpotAnchor != null)) {
      syncReadSpotFromAnchor(pre);
      syncReadSpotInsertLockUi();
    }
    refreshChannelAnchorRail();
    syncReadSpotMarkerRail(pre);
    bindReadSpotMarkerSync(pre);
  });
}

async function goViewPrev() {
  if (viewIndex > 0) {
    viewIndex -= 1;
    updateViewportUI();
    return;
  }
  if (!sessionId) return;
  const canPrevBeat = lastTotalBeats > 0 && (lastBeatIndex > 0 || lastStateEnded);
  if (!canPrevBeat) {
    showToast("已在本段开头，没有更早的内容可回退。", "warn", 3800);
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
  if (getAppMode() !== "read") return;
  const tag = (ev.target && ev.target.tagName) || "";
  if (tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT") return;
  if (ev.target && ev.target.closest && ev.target.closest("#read-channel-drawer")) return;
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
        ? "（本次请求含阅读回退接口 /prev，旧版后端没有该路由时会 404。）"
        : "";
      msg =
        `接口返回 404（Not Found）。${pathHint}常见原因：① 页面不是由本项目的 FastAPI 提供（静态预览、Live Server、只打开磁盘上的 html 等）；② 后端仍是旧进程，不含当前前端所需的接口（例如 .../prev、DeepSeek 网页保存等）。\n\n请在项目根目录执行：python run.py，用浏览器打开与当前页同一地址（一般为 ${origin}，端口以终端输出为准）。若服务已在跑，请关掉旧进程后重新执行一次 python run.py。`;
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

/** 信道并稿 / 定稿等为单次 HTTP，无服务端百分比；用不确定进度条 + 已耗时提示 */
let longOpElapsedTimer = null;
let longOpStartedMs = 0;

function showLongOperationOverlay(title, hint) {
  const root = document.getElementById("long-op-overlay");
  if (!root) return;
  const tEl = document.getElementById("long-op-title");
  const hEl = document.getElementById("long-op-hint");
  const eEl = document.getElementById("long-op-elapsed");
  if (tEl) tEl.textContent = title || "处理中…";
  if (hEl) {
    const h = (hint || "").trim();
    hEl.textContent = h;
    hEl.style.display = h ? "block" : "none";
  }
  if (eEl) eEl.textContent = "0.0 s";
  const fill = root.querySelector(".long-op-bar-fill");
  if (fill) {
    fill.style.animation = "none";
    void fill.offsetWidth;
    fill.style.removeProperty("animation");
  }
  root.hidden = false;
  longOpStartedMs = typeof performance !== "undefined" ? performance.now() : Date.now();
  if (longOpElapsedTimer) clearInterval(longOpElapsedTimer);
  longOpElapsedTimer = setInterval(() => {
    const now = typeof performance !== "undefined" ? performance.now() : Date.now();
    const sec = ((now - longOpStartedMs) / 1000).toFixed(1);
    const elp = document.getElementById("long-op-elapsed");
    if (elp) elp.textContent = sec + " s";
  }, 100);
}

function hideLongOperationOverlay() {
  const root = document.getElementById("long-op-overlay");
  if (root) root.hidden = true;
  if (longOpElapsedTimer) clearInterval(longOpElapsedTimer);
  longOpElapsedTimer = null;
}

function setStorylineHeavyBusy(busy) {
  const create = el("btn-storyline-create");
  if (create) create.disabled = !!busy;
  document.querySelectorAll("#storylines-list button").forEach((b) => {
    b.disabled = !!busy;
  });
  if (busy) {
    const ch = el("btn-channel-undo");
    if (ch) ch.disabled = true;
    const ch2 = el("btn-channel-undo-seq");
    if (ch2) ch2.disabled = true;
    const bd = el("btn-channel-batch-undo");
    if (bd) bd.disabled = true;
    const bc = el("btn-channel-batch-clear");
    if (bc) bc.disabled = true;
  } else {
    syncChannelUndoButton(lastSessionStateSnapshot);
    syncChannelUndoSeqButton(lastSessionStateSnapshot);
    syncChannelBatchUndoBar();
  }
}

/** 对话区「撤回末条」：依赖最近一次 renderState 的快照字段 */
function syncChannelUndoButton(data) {
  const btnUndoCh = el("btn-channel-undo");
  if (!btnUndoCh) return;
  if (!data) {
    btnUndoCh.disabled = true;
    btnUndoCh.removeAttribute("title");
    return;
  }
  const trLines = Array.isArray(data.transcript) ? data.transcript : [];
  const storyBlocked = !!data.storyline_chat_blocked;
  const ended = !!data.ended;
  const canUndo = !!sessionId && !storyBlocked && !ended && trLines.length >= 1;
  btnUndoCh.disabled = !canUndo;
  if (canUndo) {
    btnUndoCh.title =
      "仅撤回最后一轮观众+角色。也可在每条对话上点「从此条撤回」跳到任意位置，或点「按序号」输入轮次。";
  } else if (!sessionId) {
    btnUndoCh.removeAttribute("title");
  } else if (storyBlocked) {
    btnUndoCh.title = "请先选中一条改写故事线。";
  } else if (ended) {
    btnUndoCh.title = "剧本已读到结尾。";
  } else {
    btnUndoCh.title = "至少需要一轮完整对话后才可撤回。";
  }
}

/** 「按序号」：输入从第几轮起截断（含该轮及之后） */
function syncChannelUndoSeqButton(data) {
  const b = el("btn-channel-undo-seq");
  if (!b) return;
  if (!data) {
    b.disabled = true;
    b.removeAttribute("title");
    return;
  }
  const trLines = Array.isArray(data.transcript) ? data.transcript : [];
  const storyBlocked = !!data.storyline_chat_blocked;
  const ended = !!data.ended;
  let aud = 0;
  for (let i = 0; i < trLines.length; i++) {
    const ln = trLines[i];
    if (ln && ln.role === "audience") {
      aud++;
      const nx = i + 1 < trLines.length ? trLines[i + 1] : null;
      if (nx && nx.role === "character") i++;
    }
  }
  const can = !!sessionId && !storyBlocked && !ended && aud >= 1;
  b.disabled = !can;
  if (can) {
    b.title =
      "按轮次序号撤回：输入从第几轮开始删除（含该轮及之后所有信道记录）。已并入成稿的前若干轮不能越过；不影响左侧成稿。";
  } else if (!sessionId) {
    b.removeAttribute("title");
  } else if (storyBlocked) {
    b.title = "请先选中一条改写故事线。";
  } else if (ended) {
    b.title = "剧本已读到结尾。";
  } else {
    b.removeAttribute("title");
  }
}

/** 当前会话是否有未并入成稿的信道轮次（切换线 / 新建线时后端可能先并稿） */
function storylineHasPendingMergeOnServer() {
  const snap = lastSessionStateSnapshot;
  return !!(snap && typeof snap.storyline_merge_pending_turns === "number" && snap.storyline_merge_pending_turns > 0);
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

/** 与后端摘要清洗一致：去掉干扰阅读的括注；去掉仅在 UI 展示的场次抬头（第 N 场 / 场 N / markdown ##） */
function cleanFlowDisplayText(s) {
  let t = String(s || "")
    .replace(/（剧中人）/g, "")
    .replace(/\(剧中人\)/g, "")
    .replace(/（旁白）/g, "")
    .replace(/\(旁白\)/g, "")
    .replace(/\s+/g, " ")
    .trim();
  t = t.replace(/^#{1,6}\s+/, "");
  t = t.replace(/^第\s*\d+\s*场\s*/, "").replace(/^场\s*\d+\s*/, "").trim();
  return t;
}

function isLocationPlaceholderSummary(s) {
  const t = String(s || "").trim();
  if (!t) return true;
  return (
    /^第\s*\d+\s*段$/.test(t) ||
    /^第\d+段$/.test(t) ||
    /^第\s*\d+\s*屏$/.test(t) ||
    /^第\d+屏$/.test(t) ||
    /^第\s*\d+\s*场$/.test(t) ||
    /^第\d+场$/.test(t) ||
    /^场\s*\d+\s*$/.test(t)
  );
}

/** 剧情递进区主文案：以本段梗概为主；仅占位时退回正文节选 */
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

/** 信道记录里角色气泡前缀：对应当前条 character_id 的剧中称呼 */
function transcriptSpeakerLabel(data, line) {
  const chars = (data && data.characters) || [];
  let cid =
    line && line.character_id != null && String(line.character_id).trim() !== ""
      ? String(line.character_id).trim()
      : "";
  if (!cid && data && data.selected_character_id != null) {
    cid = String(data.selected_character_id).trim();
  }
  if (!cid) return "对方";
  const c = chars.find((x) => String(x.id) === cid);
  return c ? characterOptionLabel(c) : cid;
}

function updateCharacterNovelProfile(data, cid) {
  const wrap = el("character-novel-profile");
  const bodyHost = el("character-novel-profile-body");
  if (!wrap || !bodyHost) return;
  while (bodyHost.firstChild) bodyHost.removeChild(bodyHost.firstChild);
  const chars = (data && data.characters) || [];
  if (!chars.length) {
    wrap.setAttribute("hidden", "");
    return;
  }
  const selId = cid != null && String(cid).trim() !== "" ? String(cid) : "";
  const c = chars.find((x) => String(x.id) === selId) || chars[0];
  if (!c) {
    wrap.setAttribute("hidden", "");
    return;
  }
  wrap.removeAttribute("hidden");

  const addFold = (label, text) => {
    const t = String(text || "").trim();
    if (!t) return;
    const det = document.createElement("details");
    det.className = "character-novel-profile-fold";
    const sum = document.createElement("summary");
    sum.className = "character-novel-profile-fold-summary";
    sum.textContent = label + " · 点击展开";
    const inner = document.createElement("div");
    inner.className = "character-novel-profile-fold-body";
    inner.textContent = t;
    det.appendChild(sum);
    det.appendChild(inner);
    bodyHost.appendChild(det);
  };

  addFold("性格与话风", c.persona);
  addFold("所知与处境", c.local_memory);
  if (!bodyHost.firstChild) {
    const p = document.createElement("p");
    p.className = "hint";
    p.style.margin = "0";
    p.textContent =
      "暂无性格档案字段。配置 DeepSeek 并完成解析后可在档案中写入 persona；若从磁盘打开旧作，需当时已保存过含 persona 的 characters.json。";
    bodyHost.appendChild(p);
  }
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
    return;
  }
  const lines = Array.isArray(data.storylines) ? data.storylines : [];
  const aid = data.active_storyline_id != null ? String(data.active_storyline_id) : "";
  ul.innerHTML = "";
  if (!lines.length) {
    st.textContent = "尚无故事线：请先「新建故事线」，选中后方可对话。";
    return;
  }
  const arcOpen = data.storyline_arc_open !== false;
  const arcLine = aid && !arcOpen ? " 本线已定稿；点「继续本线」可再改。" : "";
  const pend =
    typeof data.storyline_merge_pending_turns === "number" && data.storyline_merge_pending_turns > 0
      ? " 有 " + data.storyline_merge_pending_turns + " 条信道未并入（当前行可点「本线收稿」或载入时的「并入成稿」）。"
      : "";
  const onOriginal = !!data.active_storyline_is_baseline;
  const originalHint = onOriginal ? " 对照线不可对话；请载入一条改写线。" : "";
  st.textContent =
    (aid ? "当前：" + String(data.active_storyline_name || "所选故事线") + "。" : "请载入一条故事线。") +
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
    let subBase = statusTag + (ts ? " · " + formatBeijingDateTime(ts) : "");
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
    acts.className = "storyline-row-actions storyline-row-actions--split";
    const actsPrimary = document.createElement("div");
    actsPrimary.className = "storyline-row-actions-primary";
    const actsDanger = document.createElement("div");
    actsDanger.className = "storyline-row-actions-danger";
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
    let bHarvest = null;
    let bMergeUndo = null;
    if (sameLine && !isBaseline) {
      const blocked = !!data.storyline_chat_blocked;
      const ds = !!(data.deepseek_configured != null ? data.deepseek_configured : deepseekConfiguredFlag);
      bHarvest = document.createElement("button");
      bHarvest.type = "button";
      bHarvest.className = "btn ghost btn-storyline-harvest";
      bHarvest.textContent = "本线收稿";
      bHarvest.disabled = blocked || !ds || !rowArc;
      bHarvest.title = ds
        ? rowArc
          ? "并入信道到左侧成稿，或定稿收尾（生成长篇终稿并结束本线创作）。"
          : "本条已定稿；点「继续本线」后再收稿。"
        : "须配置 DeepSeek 后方可收稿。";
      bHarvest.addEventListener("click", (ev) => {
        ev.preventDefault();
        if (!rowArc) return;
        harvestPendingLineId = id;
        harvestPendingDisplayName = String(row.name || id);
        const dlg = el("dlg-storyline-harvest");
        if (dlg && typeof dlg.showModal === "function") dlg.showModal();
      });
      const canUndo = !!(!blocked && data.storyline_merge_undo_available);
      bMergeUndo = document.createElement("button");
      bMergeUndo.type = "button";
      bMergeUndo.className = "btn ghost btn-storyline-merge-undo";
      bMergeUndo.textContent = "撤销上次并稿";
      bMergeUndo.disabled = !canUndo || blocked;
      bMergeUndo.title = canUndo
        ? "恢复上一次「信道并稿」前的左侧成稿与并入游标（信道聊天记录不删）。"
        : "尚无成功的并稿可撤销；成功并稿一次后可使用。";
      bMergeUndo.addEventListener("click", (ev) => {
        ev.preventDefault();
        void storylineUndoMergeFromUi();
      });
    }
    const bDel = document.createElement("button");
    bDel.type = "button";
    bDel.className = "btn ghost btn-storyline-delete btn-storyline-delete--compact";
    bDel.textContent = "删";
    bDel.setAttribute("aria-label", "删除此故事线");
    bDel.disabled = isBaseline;
    bDel.title = isBaseline ? "原作对照线不可删除" : "删除此故事线（将二次确认）";
    bDel.addEventListener("click", (ev) => {
      ev.preventDefault();
      if (isBaseline) return;
      if (!window.confirm("确定删除该故事线？其聊天记录、信任、流程支线将一并清除，不可恢复。")) return;
      void storylineDeleteApi(id);
    });
    actsPrimary.appendChild(bSel);
    if (bHarvest) actsPrimary.appendChild(bHarvest);
    if (bMergeUndo) actsPrimary.appendChild(bMergeUndo);
    actsDanger.appendChild(bDel);
    acts.appendChild(actsPrimary);
    acts.appendChild(actsDanger);
    li.appendChild(info);
    li.appendChild(acts);
    ul.appendChild(li);
  });
}

function toastForStorylineMergeResponse(data, baseMsg) {
  const m = data && data.storyline_merge_on_select;
  let msg = baseMsg;
  if (m && m.ok && !m.skipped) {
    msg += " 本线新增信道已并入左侧成稿（可改变事件链），调查笔记与流程已刷新。";
    if (m.merge_api_payload_path) {
      const p = String(m.merge_api_payload_path);
      msg += " 并稿 API 请求已写入：" + (p.length > 200 ? p.slice(0, 200) + "…" : p);
    }
  } else if (m && m.ok && m.skipped && m.reason === "no_deepseek") {
    msg += " （未配置 DeepSeek，无法在切换前并稿。）";
  } else if (m && !m.ok && !m.skipped) {
    msg += " （并入成稿失败：" + String(m.error || "").slice(0, 120) + "）";
  }
  showToast(msg, m && !m.ok && !m.skipped ? "err" : "ok", m && !m.ok && !m.skipped ? 8000 : 5200);
}

async function storylineSelectApi(lineId) {
  if (!sessionId) return;
  const showOv = storylineHasPendingMergeOnServer();
  if (showOv) {
    showLongOperationOverlay(
      "切换故事线",
      "当前线有未并稿信道，服务器会先并入成稿再切换，可能需要数十秒至数分钟。"
    );
    setStorylineHeavyBusy(true);
  }
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/storylines/select", { storyline_id: lineId });
    renderState(data, { preserveFlash: true });
    toastForStorylineMergeResponse(data, "已切换到所选故事线。");
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  } finally {
    if (showOv) {
      hideLongOperationOverlay();
      setStorylineHeavyBusy(false);
    }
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
  showLongOperationOverlay(
    "并入信道",
    "正在调用模型将信道对话并入左侧成稿；耗时会随剧本长度变化，请耐心等待。"
  );
  setStorylineHeavyBusy(true);
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/storylines/merge-dialogue", {});
    renderState(data, { preserveFlash: true });
    const r = data.storyline_merge_dialogue;
    if (r && r.ok && !r.skipped) {
      let okMsg = "信道已并入左侧叙写（从首次开口处起改）。";
      if (r.merge_api_payload_path) {
        const p = String(r.merge_api_payload_path);
        okMsg += " 并稿 API 请求已写入：" + (p.length > 200 ? p.slice(0, 200) + "…" : p);
      }
      showToast(okMsg, "ok", r.merge_api_payload_path ? 9000 : 5600);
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
  } finally {
    hideLongOperationOverlay();
    setStorylineHeavyBusy(false);
  }
}

async function storylineUndoMergeFromUi() {
  if (!sessionId) return;
  if (
    !confirm(
      "确定撤销上一次「信道并稿」？将恢复并稿前的左侧成稿与并入游标；右侧信道记录不会删除，可再次并稿。"
    )
  )
    return;
  setStorylineHeavyBusy(true);
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/storylines/undo-merge-dialogue", {});
    renderState(data, { preserveFlash: true });
    const r = data.storyline_merge_undo;
    if (r && r.ok) showToast("已撤销上次并稿，左侧叙写与线索脉络已按旧稿刷新。", "ok", 5200);
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  } finally {
    setStorylineHeavyBusy(false);
  }
}

async function channelUndoLastTurnFromUi() {
  if (!sessionId) return;
  if (
    !confirm(
      "确定撤回最后一轮信道对话？将移除最近一条观众发言与对应角色回复；左侧已成稿正文不会自动回退。"
    )
  )
    return;
  setStorylineHeavyBusy(true);
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/channel/undo-last-turn", {});
    renderState(data, { preserveFlash: true });
    const r = data.channel_undo_last_turn;
    if (r && r.ok) showToast("已撤回最后一轮信道对话。", "ok", 4200);
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  } finally {
    setStorylineHeavyBusy(false);
  }
}

async function channelUndoFromTurnFromUi(turnId, roundDisplay) {
  if (!sessionId || !turnId) return;
  const hint = roundDisplay != null ? "第 " + roundDisplay + " 轮" : "该条";
  if (
    !confirm(
      "确定从「" +
        hint +
        "」起撤回？将删除该条观众消息及之后的所有信道记录（含对应角色回复）；左侧已成稿正文不会自动回退。"
    )
  )
    return;
  setStorylineHeavyBusy(true);
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/channel/undo-from-turn", {
      turn_id: String(turnId),
    });
    renderState(data, { preserveFlash: true });
    const r = data.channel_undo_from_turn;
    if (r && r.ok) showToast("已按所选消息截断信道记录。", "ok", 4200);
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  } finally {
    setStorylineHeavyBusy(false);
  }
}

async function channelUndoBySeqFromUi() {
  if (!sessionId) return;
  const raw = window.prompt(
    "从第几轮开始撤回（含该轮及之后）？\n轮次与对话列表左侧 # 序号一致；输入 1 表示清空本线全部信道记录。",
    ""
  );
  if (raw == null) return;
  const r = parseInt(String(raw).trim(), 10);
  if (!Number.isFinite(r) || r < 1) {
    showToast("请输入不小于 1 的整数轮次。", "warn", 3800);
    return;
  }
  if (
    !confirm(
      "确定从第 " +
        r +
        " 轮起撤回？将删除该轮及之后所有信道记录；左侧已成稿正文不会自动回退。若该轮已并入成稿，服务器会拒绝并提示先撤销并稿。"
    )
  )
    return;
  setStorylineHeavyBusy(true);
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/channel/undo-from-turn", {
      from_round_1based: r,
    });
    renderState(data, { preserveFlash: true });
    const res = data.channel_undo_from_turn;
    if (res && res.ok) showToast("已按序号截断信道记录。", "ok", 4200);
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  } finally {
    setStorylineHeavyBusy(false);
  }
}

async function channelBatchUndoFromUi() {
  if (!sessionId) return;
  let ids = collectCheckedBatchUndoTurnIdsFromDom();
  if (!ids.length) ids = [...channelBatchUndoSelected];
  if (!ids.length) {
    showToast("请先勾选要撤回的信道轮次。", "warn", 4500);
    return;
  }
  const snap = lastSessionStateSnapshot;
  const minR = snap ? batchUndoMinRoundForTurnIds(snap, ids) : null;
  const n = ids.length;
  const hint =
    minR != null
      ? "已选 " + n + " 轮，将从第 " + minR + " 轮起删除至列表末尾（含该轮及之后）；左侧已成稿正文不会自动回退。"
      : "已选 " + n + " 轮，将从所选中最早的一条起删除至列表末尾；左侧已成稿正文不会自动回退。";
  if (!confirm("确定批量撤回？\n\n" + hint)) return;
  setStorylineHeavyBusy(true);
  try {
    const data = await apiPostJson(
      "/api/session/" + encodeURIComponent(String(sessionId)) + "/channel/undo-from-turns",
      {
        turn_ids: ids,
      }
    );
    channelBatchUndoSelected.clear();
    renderState(data, { preserveFlash: true });
    const r = data.channel_undo_from_turns;
    if (r && r.ok) showToast("已按勾选批量截断信道记录。", "ok", 4200);
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  } finally {
    setStorylineHeavyBusy(false);
  }
}

function channelBatchUndoClearFromUi() {
  const tr = el("transcript");
  if (tr) {
    tr.querySelectorAll(".im-turn-select-cb").forEach((cb) => {
      if (cb instanceof HTMLInputElement) cb.checked = false;
    });
  }
  channelBatchUndoSelected.clear();
  syncChannelBatchUndoBar();
}

async function storylineCloseArcFromUi(lineId, displayName) {
  if (!sessionId) return;
  const targetId = lineId != null && String(lineId).trim() !== "" ? String(lineId).trim() : "";
  const nm = displayName != null && String(displayName).trim() !== "" ? String(displayName).trim() : "所选故事线";
  const msg = targetId
    ? `确定对「${nm}」这一条故事线定稿？\n\n仅该线的成稿与调查笔记/线索流程会更新；其他平行线不受影响。若已配置 DeepSeek，将依该线信道对话生成长篇终稿（体量接近原作）。之后可对该线点「继续本线」再改。`
    : `确定对当前活动故事线定稿？\n\n仅这一条线的成稿与调查笔记/线索流程会更新。若已配置 DeepSeek，将依该线对话生成长篇终稿。`;
  if (!window.confirm(msg)) return;
  showLongOperationOverlay(
    "定稿收尾",
    "可能先并入未保存的信道，再生成终稿并刷新流程；若已配置 API，通常需较长时间。"
  );
  setStorylineHeavyBusy(true);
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
  } finally {
    hideLongOperationOverlay();
    setStorylineHeavyBusy(false);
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
  const showOv = storylineHasPendingMergeOnServer();
  if (showOv) {
    showLongOperationOverlay(
      "新建故事线",
      "正在将当前线的未并稿信道并入成稿，完成后会创建新线（可能需要较长时间）。"
    );
    setStorylineHeavyBusy(true);
  }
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
      "已新建故事线并设为当前线（从正文开头、空白对话开始）。若上一条线有未并稿的信道，已尝试先并入该线成稿。"
    );
  } catch (e) {
    showToast(String(e.message), "err", 7000);
  } finally {
    if (showOv) {
      hideLongOperationOverlay();
      setStorylineHeavyBusy(false);
    }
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
  if (!ta) return;
  /* placeholder 在 HTML 中已固定为输入引导；此处可轮换补充提示 */
  const hints = [
    "输入要对角色说的话…（Shift+Enter 换行，Enter 发送）",
    "可描述动作、提问或接话；发送后请稍候角色回复。",
  ];
  const i = Math.floor(Date.now() / 8000) % hints.length;
  ta.placeholder = hints[i];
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
    updateCharacterNovelProfile(data, "");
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

  const list = el("character-picker-flyout-list");
  if (list && sel) {
    list.innerHTML = "";
    chars.forEach((c) => {
      const oid = String(c.id);
      const optBtn = document.createElement("button");
      optBtn.type = "button";
      optBtn.setAttribute("role", "option");
      optBtn.className =
        "character-picker-option character-picker-option--stacked character-picker-flyout-option" +
        (oid === String(sel.value) ? " is-selected" : "");
      const nm = document.createElement("span");
      nm.className = "character-picker-option-name";
      nm.textContent = characterOptionLabel(c);
      const sn = document.createElement("span");
      sn.className = "character-picker-option-snippet";
      const pv = String(c.persona || "").trim();
      sn.textContent = pv ? (pv.length > 56 ? pv.slice(0, 56) + "…" : pv) : "选中后下方展示性格与处境";
      optBtn.appendChild(nm);
      optBtn.appendChild(sn);
      optBtn.addEventListener("click", () => {
        sel.value = oid;
        updateCharacterNovelProfile(data, oid);
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        closeCharacterPicker();
      });
      list.appendChild(optBtn);
    });
  }
  updateCharacterNovelProfile(data, sel && sel.value ? String(sel.value) : "");
}

function onCharacterFlyoutPlace() {
  const fly = el("character-picker-flyout");
  const card = el("character-card-btn");
  if (!fly || !card || fly.hasAttribute("hidden")) return;
  const r = card.getBoundingClientRect();
  if (r.width < 2 || r.height < 2) return;
  const vw = window.innerWidth || document.documentElement.clientWidth || 800;
  const vh = window.innerHeight || document.documentElement.clientHeight || 600;
  const margin = 12;
  const maxW = Math.min(320, Math.max(200, Math.floor(r.left - margin - 8)));
  const w = Math.max(180, Math.min(maxW, 300));
  const idealLeft = Math.floor(r.left - w - margin);
  const left = Math.max(8, Math.min(idealLeft, vw - w - 8));
  const top = Math.max(8, Math.min(Math.floor(r.top), vh - 48));
  fly.style.left = left + "px";
  fly.style.top = top + "px";
  fly.style.right = "auto";
  fly.style.width = w + "px";
  fly.style.maxHeight = Math.min(380, Math.floor(vh - top - 8)) + "px";
}

let characterFlyoutScrollEl = null;
/** 侧栏带 transform 时内部 fixed 会错位，浮层打开时挂到 body，关闭时插回 */
let characterFlyoutSlotParent = null;
let characterFlyoutSlotBefore = null;

function attachCharacterFlyoutToBody() {
  const fly = el("character-picker-flyout");
  if (!fly || fly.parentElement === document.body) return;
  characterFlyoutSlotParent = fly.parentElement;
  characterFlyoutSlotBefore = fly.nextSibling;
  document.body.appendChild(fly);
}

function restoreCharacterFlyoutToSlot() {
  const fly = el("character-picker-flyout");
  if (!fly || !characterFlyoutSlotParent) return;
  try {
    if (
      characterFlyoutSlotBefore &&
      characterFlyoutSlotBefore.parentNode === characterFlyoutSlotParent
    ) {
      characterFlyoutSlotParent.insertBefore(fly, characterFlyoutSlotBefore);
    } else {
      characterFlyoutSlotParent.appendChild(fly);
    }
  } catch {
    /* ignore */
  }
  characterFlyoutSlotParent = null;
  characterFlyoutSlotBefore = null;
}

function syncCharacterFlyoutListFromDomSelect() {
  const list = el("character-picker-flyout-list");
  const sel = el("character");
  if (!list || !sel) return;
  list.innerHTML = "";
  if (!sel.options.length) {
    const p = document.createElement("p");
    p.className = "text-quiet";
    p.style.padding = "12px";
    p.textContent = "暂无可选角色。请先载入剧本或等待会话数据返回。";
    list.appendChild(p);
    return;
  }
  [...sel.options].forEach((opt) => {
    const oid = String(opt.value);
    if (!oid) return;
    const optBtn = document.createElement("button");
    optBtn.type = "button";
    optBtn.setAttribute("role", "option");
    optBtn.className =
      "character-picker-option character-picker-option--stacked character-picker-flyout-option" +
      (oid === String(sel.value) ? " is-selected" : "");
    const nm = document.createElement("span");
    nm.className = "character-picker-option-name";
    nm.textContent = opt.textContent || oid;
    const sn = document.createElement("span");
    sn.className = "character-picker-option-snippet";
    sn.textContent = "点击切换对话对象";
    optBtn.appendChild(nm);
    optBtn.appendChild(sn);
    optBtn.addEventListener("click", () => {
      sel.value = oid;
      sel.dispatchEvent(new Event("change", { bubbles: true }));
      closeCharacterPicker();
    });
    list.appendChild(optBtn);
  });
}

function openCharacterPicker() {
  const fly = el("character-picker-flyout");
  const btn = el("character-card-btn");
  if (!fly || !btn) return;
  if (lastSessionStateSnapshot) {
    syncCharacterCard(lastSessionStateSnapshot);
  } else {
    syncCharacterFlyoutListFromDomSelect();
  }
  attachCharacterFlyoutToBody();
  fly.removeAttribute("hidden");
  try {
    fly.hidden = false;
  } catch {
    /* ignore */
  }
  btn.setAttribute("aria-expanded", "true");
  btn.classList.add("is-picker-open");
  const sel = el("character");
  if (lastSessionStateSnapshot && sel) {
    updateCharacterNovelProfile(lastSessionStateSnapshot, sel.value ? String(sel.value) : "");
  }
  window.addEventListener("resize", onCharacterFlyoutPlace);
  characterFlyoutScrollEl = document.querySelector(".read-channel-drawer-inner");
  if (characterFlyoutScrollEl) {
    characterFlyoutScrollEl.addEventListener("scroll", onCharacterFlyoutPlace, { passive: true });
  }
  requestAnimationFrame(() => {
    onCharacterFlyoutPlace();
    requestAnimationFrame(() => onCharacterFlyoutPlace());
  });
}

function closeCharacterPicker() {
  window.removeEventListener("resize", onCharacterFlyoutPlace);
  if (characterFlyoutScrollEl) {
    try {
      characterFlyoutScrollEl.removeEventListener("scroll", onCharacterFlyoutPlace);
    } catch {
      /* ignore */
    }
    characterFlyoutScrollEl = null;
  }
  const fly = el("character-picker-flyout");
  const btn = el("character-card-btn");
  if (fly) {
    fly.setAttribute("hidden", "");
    try {
      fly.hidden = true;
    } catch {
      /* ignore */
    }
    fly.style.top = "";
    fly.style.right = "";
    fly.style.left = "";
    fly.style.width = "";
    fly.style.maxHeight = "";
    restoreCharacterFlyoutToSlot();
  }
  if (btn) {
    btn.setAttribute("aria-expanded", "false");
    btn.classList.remove("is-picker-open");
  }
}

function toggleCharacterPicker() {
  const fly = el("character-picker-flyout");
  if (!fly) return;
  if (fly.hasAttribute("hidden")) openCharacterPicker();
  else closeCharacterPicker();
}

function applyNarrativeAtmosphere(data) {
  const root = document.body;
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
      lines.push(`  ${lastArcId} -.->|与下一段正文可对照·不必同归| ${nextPg}`);
    }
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

  function visit(node) {
    const id = "N" + nid++;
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
  return { definition: lines.join("\n"), beatByNodeId: Object.create(null) };
}

async function loadMermaidOnce() {
  if (typeof mermaid !== "undefined") {
    if (!mermaidInitialized) {
      mermaid.initialize(MERMAID_INIT_OPTIONS);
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
        mermaid.initialize(MERMAID_INIT_OPTIONS);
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
      "笔记上还是空白。上传或打开作品后，点「唤醒深层解析」，各段故事梗概才会在纸上显出轮廓。";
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
    p.textContent = "流程图渲染失败，请展开下方列表查看各段梗概。";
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

function syncTrustLevelSlider(ts) {
  const h = el("trust-level-value");
  if (!h || !ts) return;
  const n = numericTrustLevel(ts);
  if (n == null) return;
  h.value = String(n);
  syncTrustTierVisuals();
}

/** 与当前信任档位同步：五档小字 + 五颗离散节点高亮 */
function syncTrustTierVisuals() {
  const h = el("trust-level-value");
  const v = Math.max(1, Math.min(5, parseInt(String(h && h.value ? h.value : "3"), 10) || 3));
  document.querySelectorAll(".trust-tier-axis-lbl").forEach((lbl) => {
    const t = parseInt(String(lbl.getAttribute("data-tier") || "0"), 10);
    lbl.classList.toggle("is-active", t === v && t >= 1);
  });
  document.querySelectorAll(".trust-tier-node").forEach((node) => {
    const t = parseInt(String(node.getAttribute("data-tier") || "0"), 10);
    const on = t === v && t >= 1;
    node.classList.toggle("is-selected", on);
    node.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

function scheduleTrustDimSave() {
  if (trustDimSaveTimer) clearTimeout(trustDimSaveTimer);
  trustDimSaveTimer = setTimeout(() => void applyTrustLevelFromUi(), 480);
}

async function applyTrustLevelFromUi() {
  if (!sessionId) return;
  const raw = el("trust-level-value")?.value;
  const lv = parseInt(String(raw ?? "3"), 10);
  const trust_level = Math.max(1, Math.min(5, Number.isFinite(lv) ? lv : 3));
  try {
    const data = await apiPostJson("/api/session/" + sessionId + "/trust-set", { trust_level });
    renderState(data, { preserveFlash: true });
    showToast("信任度已更新。", "ok", 2200);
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
    const fp = data.narrative_state && data.narrative_state.flow_pages;
    let globalPage = null;
    if (Array.isArray(fp)) {
      const idx = fp.findIndex(
        (p) => p && typeof p.beat_index === "number" && p.beat_index === bi && p.chunk_index === ci
      );
      if (idx >= 0) globalPage = idx + 1;
    }
    showToast(
      globalPage != null ? "已定位到第 " + globalPage + " 段。" : "已定位到第 " + (ci + 1) + " 段。",
      "ok",
      2800
    );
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
    showToast("已跳转。", "ok", 3200);
  } catch (e) {
    showToast(String(e.message), "err", 6500);
  }
}

/** 调查笔记：只展示与线索流程图一致的因果链（去掉主线/副线综述与主题尾巴；与后端 _extract_causal_chain_clue_vein 对齐）。 */
function extractClueVeinCausalChainOnly(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  const m = s.match(/因果链\s*[：:]\s*([\s\S]*)/);
  if (m && m[1]) {
    let t = m[1].trim();
    const cuts = [
      "全文围绕",
      "全文主旨",
      "主题思想",
      "主题：",
      "\n\n主线",
      "\n\n副线",
      "\n\n悬念",
      "\n悬念与伏笔",
    ];
    for (let i = 0; i < cuts.length; i++) {
      const k = cuts[i];
      const j = t.indexOf(k);
      if (j >= 0) t = t.slice(0, j).trim();
    }
    return t.replace(/[。．]\s*$/, "").trim();
  }
  if (s.includes("→") || s.includes("->")) {
    const lines = s.split(/\n/).filter((ln) => ln.includes("→") || ln.includes("->"));
    if (lines.length) return lines.map((ln) => ln.trim()).join("\n").trim();
    return s;
  }
  return "";
}

function renderNarrativeTree(data) {
  const host = el("narrative-tree-host");
  if (!host) return;

  const nt = data.narrative_tree;
  const tree = nt && nt.tree;
  const bi = typeof data.beat_index === "number" ? data.beat_index : 0;
  const ended = !!(data.ended || !data.current_beat);
  const ns = data.narrative_state || {};
  const flowPages = ns.flow_pages;
  const hasFlowPages = Array.isArray(flowPages) && flowPages.length > 0;

  host.innerHTML = "";
  if (!hasFlowPages && !tree) {
    const p = document.createElement("p");
    p.className = "hint";
    p.textContent = "暂无流程数据。请载入剧本或切换故事线后由服务端刷新线索流程。";
    host.appendChild(p);
  } else {
    narrativeChartGen++;
    const gen = narrativeChartGen;
    const clueRaw = ns.flow_clue_vein;
    const clueOnly = clueRaw ? extractClueVeinCausalChainOnly(clueRaw) : "";
    if (clueOnly) {
      const clueWrap = document.createElement("div");
      clueWrap.className = "flow-clue-vein-wrap";
      const clueH = document.createElement("h3");
      clueH.className = "flow-clue-vein-heading";
      clueH.textContent = "因果链";
      const cluePre = document.createElement("pre");
      cluePre.className = "flow-clue-vein-body scroll-chromeless";
      cluePre.textContent = clueOnly;
      clueWrap.appendChild(clueH);
      clueWrap.appendChild(cluePre);
      host.appendChild(clueWrap);
    }
    const flowWrap = document.createElement("div");
    flowWrap.className = "narrative-flow-wrap scroll-chromeless";
    host.appendChild(flowWrap);
    if (hasFlowPages) {
      void renderStoryFlowchart(flowWrap, data, gen);
    } else {
      const jump = document.createElement("details");
      jump.className = "narrative-beat-jumps";
      const sum = document.createElement("summary");
      sum.textContent = "树状列表（与上图同一剧情）";
      jump.appendChild(sum);
      const listInner = document.createElement("div");
      jump.appendChild(listInner);
      host.appendChild(jump);
      void renderStoryFlowchart(flowWrap, data, gen);
      mountListTreeFallback(listInner, tree, bi, ended);
    }
  }
}

function setFlash(text, kind) {
  const f = el("flash");
  if (!f) return;
  f.className = "flash " + (kind || "");
  f.textContent = text || "";
  f.style.display = text ? "block" : "none";
}

async function loadConfig() {
  try {
    const cfg = await api("/api/config");
    deepseekConfiguredFlag = !!cfg.deepseek_configured;
    applyReadingSettingsFromPayload(cfg);
  } catch {
    deepseekConfiguredFlag = false;
  }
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
    if (keyEl) {
      keyEl.value = "";
      keyEl.type = "password";
    }
    const keyToggle = el("btn-ds-api-key-toggle");
    if (keyToggle) {
      keyToggle.textContent = "显示";
      keyToggle.setAttribute("aria-pressed", "false");
    }
    if (clrEl) clrEl.checked = false;
    const ev = s.env_overrides || {};
    const parts = [];
    if (ev.key) parts.push("DEEPSEEK_API_KEY");
    if (ev.base) parts.push("DEEPSEEK_API_BASE");
    if (ev.model) parts.push("DEEPSEEK_MODEL");
    const hint = el("ds-env-hint");
    if (hint) {
      if (parts.length) {
        hint.textContent = "环境变量已覆盖：" + parts.join("、") + "（优先于本地文件）。";
        hint.style.display = "block";
        hint.style.color = "#ffd4a8";
      } else {
        hint.textContent = "";
        hint.style.display = "none";
      }
    }
    const lp = s.llm_presets || {};
    const setLlm = (pre, tempId, hanziId) => {
      const row = lp[pre];
      const te = el(tempId);
      const hz = el(hanziId);
      if (te && row && typeof row.temperature === "number") te.value = String(row.temperature);
      if (hz && row && typeof row.max_output_hanzi === "number") hz.value = String(row.max_output_hanzi);
    };
    setLlm("clue_flow", "ds-llm-clue-temp", "ds-llm-clue-hanzi");
    setLlm("dialogue", "ds-llm-dialogue-temp", "ds-llm-dialogue-hanzi");
    setLlm("article_gen", "ds-llm-article-temp", "ds-llm-article-hanzi");
    const guardEl = el("ds-generation-guard-prompt");
    if (guardEl) guardEl.value = String(s.generation_guard_prompt || "");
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
    const fold = el("ds-settings-wrap");
    if (fold && fold.tagName === "DETAILS") fold.open = true;

    const payload = { clear_api_key: el("ds-clear-key").checked };
    const k = el("ds-api-key").value.trim();
    if (k) payload.api_key = k;
    const customApiFold = el("ds-custom-api-fold");
    if (customApiFold && customApiFold.open) {
      payload.api_base = el("ds-api-base").value.trim();
      payload.model = el("ds-model").value.trim();
    }

    const num = (id, asInt) => {
      const raw = el(id) && el(id).value != null ? String(el(id).value).trim() : "";
      if (raw === "") return null;
      const v = asInt ? parseInt(raw, 10) : parseFloat(raw);
      return Number.isFinite(v) ? v : null;
    };
    const ct = num("ds-llm-clue-temp", false);
    const chz = num("ds-llm-clue-hanzi", true);
    const dt = num("ds-llm-dialogue-temp", false);
    const dhz = num("ds-llm-dialogue-hanzi", true);
    const at = num("ds-llm-article-temp", false);
    const ahz = num("ds-llm-article-hanzi", true);
    if (ct !== null) payload.llm_clue_flow_temperature = ct;
    if (chz !== null) payload.llm_clue_flow_max_output_hanzi = chz;
    if (dt !== null) payload.llm_dialogue_temperature = dt;
    if (dhz !== null) payload.llm_dialogue_max_output_hanzi = dhz;
    if (at !== null) payload.llm_article_gen_temperature = at;
    if (ahz !== null) payload.llm_article_gen_max_output_hanzi = ahz;

    const guardEl = el("ds-generation-guard-prompt");
    if (guardEl) payload.generation_guard_prompt = guardEl.value;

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
  applyReadingSettingsFromPayload(data);
  lastSessionStateSnapshot = data;
  lastBeatIndex = typeof data.beat_index === "number" ? data.beat_index : 0;
  lastTotalBeats = typeof data.total_beats === "number" ? data.total_beats : 0;
  lastStateEnded = !!(data.ended || !data.current_beat);
  sessionId = data.session_id;
  if (prevSessionIdForWorldline !== null && prevSessionIdForWorldline !== sessionId) {
    lastVariantTrusted = null;
    channelBatchUndoSelected.clear();
  }
  prevSessionIdForWorldline = sessionId;

  const cur = data.current_beat;
  if (data.ended || !cur) {
    const beb0 = el("beat-expand-badge");
    if (beb0) {
      beb0.hidden = true;
      beb0.textContent = "";
    }
    viewChunks = ["正文已读至终。可切换剧本或上传新的 .txt。"];
    viewIndex = 0;
    lastViewBeatKey = "";
    updateViewportUI();
    if (el("btn-view-next")) el("btn-view-next").disabled = true;
  } else {
    const key = beatKey(data.session_id, data.beat_index, cur.body);
    if (isReadContinuousView()) {
      lastViewBeatKey = key;
      viewChunks = [cur.body || ""];
      viewIndex = 0;
    } else if (key !== lastViewBeatKey) {
      lastViewBeatKey = key;
      viewChunks = splitIntoWindows(cur.body, VIEW_MAX_CHARS);
      viewIndex = viewAnchor === "last" ? Math.max(0, viewChunks.length - 1) : 0;
    } else {
      viewChunks = splitIntoWindows(cur.body, VIEW_MAX_CHARS);
      if (viewIndex >= viewChunks.length) viewIndex = Math.max(0, viewChunks.length - 1);
      if (viewAnchor === "last") viewIndex = Math.max(0, viewChunks.length - 1);
    }
    if (!isReadContinuousView() && typeof data.view_chunk_index === "number" && !Number.isNaN(data.view_chunk_index)) {
      const cap = Math.max(0, viewChunks.length - 1);
      viewIndex = Math.max(0, Math.min(cap, Math.floor(data.view_chunk_index)));
    }
    const beb = el("beat-expand-badge");
    if (beb) {
      const ob = cur.body_overlay;
      if (ob && ob.mode) {
        beb.hidden = false;
        const head =
          ob.mode === "replace"
            ? "叙写区：整段改写预览（扩写层；内容已显示在上方正文，尚未经「并入成稿」写入剧本层）"
            : "叙写区：正文后附 API 续写层（已显示在上方；尚未经「并入成稿」写入剧本层）";
        beb.textContent = ob.rationale ? head + " — " + String(ob.rationale) : head;
      } else {
        beb.hidden = true;
        beb.textContent = "";
      }
    }
    updateViewportUI();
  }

  const storyBlocked = !!data.storyline_chat_blocked;

  const btnSend = el("btn-send");
  if (btnSend) btnSend.disabled = data.ended || storyBlocked;
  syncChannelUndoButton(data);
  syncChannelUndoSeqButton(data);
  const ta = el("msg");
  if (ta) ta.disabled = !!(data.ended || storyBlocked);

  const sel = el("character");
  if (sel) {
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
  }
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
  const trustHidden = el("trust-level-value");
  const btnTrust = el("btn-trust-apply");
  const chs = data.characters || [];
  const blocked = !!data.storyline_chat_blocked;
  const ended = !!data.ended;
  const sidFromApi =
    data.selected_character_id != null && String(data.selected_character_id).trim() !== ""
      ? String(data.selected_character_id).trim()
      : "";
  const sidFromUi = sel && sel.value ? String(sel.value).trim() : "";
  const sidSel = sidFromApi || sidFromUi;
  const hasTrustTarget =
    !!sidSel && chs.some((c) => c && String(c.id != null ? c.id : "").trim() === sidSel);
  /* 有会话且接口返回了人物列表就显示整块（在「人物」栏名片下面），避免误以为没有入口 */
  const showTrustSection = !!(sessionId && chs.length > 0);
  if (cts) cts.hidden = !showTrustSection;
  const canEditTrust = showTrustSection && !ended && !blocked && hasTrustTarget;
  let trustUiTitle = "";
  if (trustHidden) {
    if (canEditTrust) {
      trustHidden.removeAttribute("title");
      const tsTrust = data.trust_state;
      if (tsTrust && numericTrustLevel(tsTrust) != null) syncTrustLevelSlider(tsTrust);
      else {
        trustHidden.value = "3";
        syncTrustTierVisuals();
      }
    } else if (showTrustSection) {
      const tsTrust = data.trust_state;
      if (tsTrust && numericTrustLevel(tsTrust) != null) {
        syncTrustLevelSlider(tsTrust);
      } else {
        trustHidden.value = "3";
        syncTrustTierVisuals();
      }
      if (ended) trustUiTitle = "剧本已读到结尾，信任度只读展示。";
      else if (blocked) trustUiTitle = "当前故事线信道暂不可用，请检查故事线状态。";
      else if (!hasTrustTarget) trustUiTitle = "请先选择对话对象。";
    } else {
      trustHidden.value = "3";
      syncTrustTierVisuals();
    }
  }
  document.querySelectorAll(".trust-tier-node").forEach((node) => {
    node.disabled = !canEditTrust;
    if (!canEditTrust && showTrustSection && trustUiTitle) node.title = trustUiTitle;
    else node.removeAttribute("title");
  });
  if (btnTrust) {
    btnTrust.disabled = !canEditTrust;
    if (btnTrust.disabled && showTrustSection && trustUiTitle) btnTrust.title = trustUiTitle;
    else btnTrust.removeAttribute("title");
  }

  const tr = el("transcript");
  pruneChannelBatchUndoSelection(data);
  if (tr) {
    tr.innerHTML = "";
    const lines = data.transcript || [];
    if (!lines.length) {
      const empty = document.createElement("div");
      empty.className = "im-empty";
      empty.textContent =
        "尚无信道记录。在正文的字迹上点击打开本面板（段间空白、行尾外侧空白不会打开），输入并发送即可开始对话。";
      tr.appendChild(empty);
    } else {
      let pairIndex = 0;
      const mtu = mergeTranscriptUptoFromPayload(data);
      for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        if (!line) continue;
        if (line.role === "audience") {
          const nxt = i + 1 < lines.length ? lines[i + 1] : null;
          const hasCh = !!(nxt && nxt.role === "character");
          const turnId = stableTurnIdFromLine(line, pairIndex);
          pairIndex++;

          const canRowUndo = !!sessionId && !blocked && !ended && i >= mtu;

          const turnWrap = document.createElement("div");
          turnWrap.className = "im-turn";
          turnWrap.setAttribute("data-turn-id", turnId);
          turnWrap.setAttribute("data-audience-line-index", String(i));

          const turnHead = document.createElement("div");
          turnHead.className = "im-turn-head";
          const lab = document.createElement("label");
          lab.className = "im-turn-select";
          const cb = document.createElement("input");
          cb.type = "checkbox";
          cb.className = "im-turn-select-cb";
          cb.setAttribute("aria-label", "勾选以参与批量撤回");
          cb.disabled = !canRowUndo;
          if (canRowUndo && channelBatchUndoSelected.has(String(turnId))) cb.checked = true;
          cb.addEventListener("click", (ev) => {
            ev.stopPropagation();
          });
          cb.addEventListener("change", () => {
            if (!canRowUndo) return;
            if (cb.checked) channelBatchUndoSelected.add(String(turnId));
            else channelBatchUndoSelected.delete(String(turnId));
            syncChannelBatchUndoBar();
          });
          lab.appendChild(cb);
          turnHead.appendChild(lab);
          const seq = document.createElement("span");
          seq.className = "im-turn-seq";
          seq.textContent = "#" + String(pairIndex);
          const undoRow = document.createElement("button");
          undoRow.type = "button";
          undoRow.className = "btn ghost im-turn-undo";
          undoRow.textContent = "从此条撤回";
          undoRow.disabled = !canRowUndo;
          undoRow.title = canRowUndo
            ? "删除本条及之后的所有信道记录（左侧成稿不自动回退）。"
            : "该轮及更早的信道已计入「并入成稿」范围，不能从此处截断；请先「撤销上次并稿」。";
          undoRow.addEventListener("click", (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            if (undoRow.disabled) return;
            void channelUndoFromTurnFromUi(turnId, pairIndex);
          });
          turnHead.appendChild(seq);
          turnHead.appendChild(undoRow);
          turnWrap.appendChild(turnHead);

          const rowMe = document.createElement("div");
          rowMe.className = "im-row im-row-me";
          const stack = document.createElement("div");
          stack.className = "im-bubble-stack";
          const bubble = document.createElement("div");
          bubble.className = "im-bubble im-bubble-me";
          bubble.removeAttribute("data-speaker");
          bubble.textContent = line.content != null ? String(line.content) : "";

          const chip = document.createElement("button");
          chip.type = "button";
          chip.className = "im-anchor-chip";
          chip.textContent = "↗ " + formatChannelAnchorLabelFromAud(line);
          chip.title = "切换到对应段/页后，按保存的正文前后文在当前屏内搜索并滚动到该位置（无上下文时退回数字偏移）";
          stack.appendChild(bubble);
          stack.appendChild(chip);
          rowMe.appendChild(stack);
          turnWrap.appendChild(rowMe);

          if (hasCh) {
            const rowThem = document.createElement("div");
            rowThem.className = "im-row im-row-them";
            const bubbleThem = document.createElement("div");
            bubbleThem.className = "im-bubble im-bubble-them";
            bubbleThem.setAttribute("data-speaker", transcriptSpeakerLabel(data, nxt));
            bubbleThem.textContent = nxt.content != null ? String(nxt.content) : "";
            rowThem.appendChild(bubbleThem);
            turnWrap.appendChild(rowThem);
            i++;
          }
          tr.appendChild(turnWrap);
        } else {
          const row = document.createElement("div");
          row.className = "im-row im-row-them";
          const bubble = document.createElement("div");
          bubble.className = "im-bubble im-bubble-them";
          bubble.setAttribute("data-speaker", transcriptSpeakerLabel(data, line));
          bubble.textContent = line.content != null ? String(line.content) : "";
          row.appendChild(bubble);
          tr.appendChild(row);
        }
      }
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
          setFlash("已收到；当前未切换分支。", "warn");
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

  requestAnimationFrame(() => {
    renderNarrativeTree(data);
    refreshChannelAnchorRail();
  });

  syncChannelBatchUndoBar();

  persistSessionRestore(data);
}

async function loadScript(key) {
  if (key === "sample" && hasSuccessfulUploadSession) return;
  restoreHintIndexedKey = String(key || "").trim() || null;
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
    restoreHintIndexedKey = null;
    sessionOpEpoch++;
    setFlash("", "");
    showToast("正在上传并解析正文…", "warn", 5000);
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

function setChannelReplyWaitingUi(active) {
  const bar = el("channel-reply-wait-bar");
  const comp = el("im-composer");
  const send = el("btn-send");
  if (bar) bar.hidden = !active;
  if (comp) comp.classList.toggle("is-channel-awaiting", !!active);
  if (send) send.disabled = !!active;
}

async function sendMessage() {
  if (!sessionId) return;
  const msgEl = el("msg");
  if (!msgEl) return;
  const text = msgEl.value.trim();
  if (!text) {
    setFlash("请输入内容。", "err");
    return;
  }
  setChannelReplyWaitingUi(true);
  try {
    showToast("发送中：正在生成角色回复……", "warn", 12000);
    const vChunk = isReadContinuousView() ? 0 : typeof viewIndex === "number" ? viewIndex : 0;
    const preMsg = el("beat-body");
    const chunkText = preMsg ? String(preMsg.textContent || "") : "";
    if (readSpotAnchor) {
      readSpotChannelOffset = resolveReadSpotOffsetFromAnchor(chunkText, readSpotAnchor);
    }
    const payload = {
      text,
      character_id: el("character").value,
      viewport_chunk_index: vChunk,
    };
    if (
      readSpotChannelOffset != null &&
      typeof readSpotChannelOffset === "number" &&
      !Number.isNaN(readSpotChannelOffset)
    ) {
      payload.viewport_char_offset = Math.max(0, Math.floor(readSpotChannelOffset));
    }
    if (chunkText) {
      let anchorObj = null;
      if (readSpotAnchor) {
        anchorObj = readSpotAnchor;
      } else if (readSpotChannelOffset != null && typeof readSpotChannelOffset === "number" && !Number.isNaN(readSpotChannelOffset)) {
        anchorObj = buildReadSpotAnchor(chunkText, readSpotChannelOffset);
      } else {
        anchorObj = buildReadSpotAnchor(chunkText, 0);
      }
      if (anchorObj) {
        payload.read_context_anchor = {
          before: anchorObj.before != null ? String(anchorObj.before) : "",
          after: anchorObj.after != null ? String(anchorObj.after) : "",
          o_fallback: Math.max(0, Math.floor(Number(anchorObj.oFallback != null ? anchorObj.oFallback : 0))),
          view_chunk:
            anchorObj.viewChunk != null && !Number.isNaN(Number(anchorObj.viewChunk))
              ? Math.floor(Number(anchorObj.viewChunk))
              : 0,
        };
      }
    }
    const data = await api("/api/session/" + sessionId + "/message", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    msgEl.value = "";
    if (data.last_send && data.last_send.ok) triggerInkRipple();
    renderState(data);
    if (data.last_send && data.last_send.ok) {
      showToast(
        "对话已记入本线。需要时在「故事线」列表当前行点「本线收稿」→「仅并入信道」，将信道写入左侧叙写；竖标位置会一并记入并稿坐标。",
        "ok",
        7200
      );
    }
  } catch (e) {
    setFlash(String(e.message), "err");
  } finally {
    setChannelReplyWaitingUi(false);
  }
}

function wire() {
  syncAppModeDom();
  wireAppearanceForm();
  wireChannelTranscriptBookmarkClicks();
  document.querySelectorAll("[data-script]").forEach((btn) => {
    btn.addEventListener("click", () => loadScript(btn.getAttribute("data-script")));
  });
  el("file-input")?.addEventListener("change", uploadFile);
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
  el("character")?.addEventListener("change", async () => {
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
  el("character-picker-flyout-close")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    closeCharacterPicker();
  });
  document.addEventListener(
    "click",
    (ev) => {
      const fly = el("character-picker-flyout");
      if (!fly || fly.hasAttribute("hidden")) return;
      const anchor = document.querySelector(".character-picker-flyout-anchor");
      if (anchor && anchor.contains(ev.target)) return;
      if (fly.contains(ev.target)) return;
      closeCharacterPicker();
    },
    true
  );
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape") return;
    const fly = el("character-picker-flyout");
    if (fly && !fly.hasAttribute("hidden")) {
      closeCharacterPicker();
      ev.preventDefault();
      return;
    }
    const drawer = el("read-channel-drawer");
    if (drawer && drawer.classList.contains("is-open")) {
      closeReadChannelDrawer();
      ev.preventDefault();
    }
  });
  const msgTa = el("msg");
  if (msgTa) {
    msgTa.addEventListener("focus", () => rotateWhisperPlaceholder());
  }
  el("btn-send")?.addEventListener("click", sendMessage);

  el("msg")?.addEventListener("keydown", (ev) => {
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

  const keyToggle = el("btn-ds-api-key-toggle");
  const keyInput = el("ds-api-key");
  if (keyToggle && keyInput) {
    keyToggle.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const show = keyInput.type === "password";
      keyInput.type = show ? "text" : "password";
      keyToggle.textContent = show ? "隐藏" : "显示";
      keyToggle.setAttribute("aria-pressed", show ? "true" : "false");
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
  el("btn-storyline-create")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    void storylineCreateFromUi();
  });
  el("btn-channel-undo")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    void channelUndoLastTurnFromUi();
  });
  el("btn-channel-undo-seq")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    void channelUndoBySeqFromUi();
  });
  el("btn-channel-batch-undo")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    void channelBatchUndoFromUi();
  });
  el("btn-channel-batch-clear")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    channelBatchUndoClearFromUi();
  });

  el("btn-mode-workbench")?.addEventListener("click", () => setAppMode("workbench"));
  el("btn-mode-read")?.addEventListener("click", () => setAppMode("read"));

  const dlgPlot = el("dlg-read-plot");
  const dlgStory = el("dlg-read-storylines");
  function refreshReadPlotDialogCharts() {
    if (!lastSessionStateSnapshot) return;
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        renderNarrativeTree(lastSessionStateSnapshot);
      });
    });
  }

  el("btn-read-open-plot")?.addEventListener("click", () => {
    dlgPlot?.showModal();
    /* 对话框刚显示时才有正确布局；此处重绘使 Mermaid / 列表与磁盘恢复的 narrative_state 完整呈现 */
    refreshReadPlotDialogCharts();
  });
  el("btn-read-open-storylines")?.addEventListener("click", () => {
    dlgStory?.showModal();
  });
  el("dlg-read-plot-close")?.addEventListener("click", () => dlgPlot?.close());
  el("dlg-read-storylines-close")?.addEventListener("click", () => dlgStory?.close());

  const dlgLoad = el("dlg-read-load-script");
  el("btn-read-open-load-script")?.addEventListener("click", () => {
    dlgLoad?.showModal();
    void refreshUploadRecords();
  });
  el("dlg-read-load-script-close")?.addEventListener("click", () => dlgLoad?.close());

  async function refreshScriptPromptDialog() {
    const status = el("read-script-prompt-status");
    const bodyTa = el("read-script-prompt-body");
    const saveBtn = el("btn-read-script-prompt-save");
    if (!sessionId) {
      if (status) status.textContent = "请先载入或打开剧本以建立会话。";
      if (bodyTa) bodyTa.value = "";
      if (saveBtn) saveBtn.disabled = true;
      return;
    }
    if (saveBtn) saveBtn.disabled = false;
    if (status) status.textContent = "加载中……";
    try {
      const r = await api("/api/session/" + encodeURIComponent(sessionId) + "/script-generation-prompt");
      if (bodyTa) bodyTa.value = String(r.text || "");
      if (status) {
        if (r.upload_saved_rel_path) {
          const work = deriveWorkDisplayName({ upload_saved_rel_path: r.upload_saved_rel_path });
          status.textContent =
            work && work !== "未绑定作品" ? "已绑定作品：" + work : "已绑定当前作品的存档。";
        } else {
          status.textContent =
            "当前会话未绑定已保存的作品。请在工作台用「已存剧本」打开作品，或上传后再编辑提示词。";
          if (saveBtn) saveBtn.disabled = true;
        }
      }
    } catch (e) {
      if (status) {
        const m = String(e.message || e || "");
        status.textContent =
          /\b404\b|Not Found/i.test(m) || m.includes("接口返回 404")
            ? "无法连接服务或接口不可用。"
            : m.length > 160
              ? m.slice(0, 160) + "…"
              : m;
      }
      if (saveBtn) saveBtn.disabled = true;
    }
  }

  const dlgScriptPrompt = el("dlg-read-script-prompt");
  el("btn-read-open-script-prompt")?.addEventListener("click", () => {
    dlgScriptPrompt?.showModal();
    void refreshScriptPromptDialog();
  });
  el("dlg-read-script-prompt-close")?.addEventListener("click", () => dlgScriptPrompt?.close());
  el("btn-read-script-prompt-cancel")?.addEventListener("click", () => dlgScriptPrompt?.close());
  el("btn-read-script-prompt-save")?.addEventListener("click", async () => {
    if (!sessionId) {
      showToast("无有效会话。", "warn", 4000);
      return;
    }
    const bodyTa = el("read-script-prompt-body");
    const text = bodyTa ? String(bodyTa.value || "") : "";
    try {
      await apiPostJson("/api/session/" + encodeURIComponent(sessionId) + "/script-generation-prompt", {
        text,
      });
      showToast("已写入本作品目录下的 script_generation_prompt.txt。", "ok", 4800);
    } catch (e) {
      const m = String(e.message || e || "");
      showToast(
        /\b404\b|Not Found/i.test(m) || m.includes("接口返回 404")
          ? "无法保存：服务或接口不可用。"
          : m.length > 200
            ? m.slice(0, 200) + "…"
            : m,
        "err",
        6500
      );
    }
  });

  const dlgHarvest = el("dlg-storyline-harvest");
  el("dlg-storyline-harvest-close")?.addEventListener("click", () => dlgHarvest?.close());
  el("btn-storyline-harvest-merge")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    dlgHarvest?.close();
    void storylineMergeDialogueFromUi();
  });
  el("btn-storyline-harvest-seal")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    dlgHarvest?.close();
    void storylineCloseArcFromUi(harvestPendingLineId, harvestPendingDisplayName);
  });

  el("btn-read-goto-workbench-upload")?.addEventListener("click", () => {
    dlgLoad?.close();
    setAppMode("workbench");
    const fold = el("deck-ops-fold");
    if (fold) {
      fold.setAttribute("open", "");
      requestAnimationFrame(() => fold.scrollIntoView({ behavior: "smooth", block: "nearest" }));
    }
  });

  el("btn-read-drawer-close")?.addEventListener("click", () => closeReadChannelDrawer());

  el("btn-read-spot-confirm")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    if (!readChannelDrawerIsOpen()) return;
    const preLock = el("beat-body");
    if (readSpotAnchor && preLock) syncReadSpotFromAnchor(preLock);
    if (readSpotChannelOffset == null) return;
    readSpotInsertLocked = true;
    syncReadSpotInsertLockUi();
    showToast("已锁定插入位置；正文点击不再改变锚点，直至解除锁定或关闭侧栏。", "ok", 4200);
  });
  el("btn-read-spot-unlock")?.addEventListener("click", (ev) => {
    ev.preventDefault();
    readSpotInsertLocked = false;
    syncReadSpotInsertLockUi();
    showToast("已解除锁定，可再次点击正文调整插入位置。", "ok", 3200);
  });

  let beatBodyPointerDown = null;
  const beatBody = el("beat-body");
  if (beatBody) {
    beatBody.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      beatBodyPointerDown = { x: e.clientX, y: e.clientY };
    });
    beatBody.addEventListener("click", (e) => {
      if (getAppMode() !== "read" || lastStateEnded) return;
      if (e.button !== 0) return;
      if (readSpotInsertLocked && readChannelDrawerIsOpen()) {
        showToast("插入点已锁定。请点击侧栏「解除锁定」或关闭接通对象后再点击正文调整位置。", "warn", 4800);
        return;
      }
      if (beatBodyPointerDown) {
        const dx = e.clientX - beatBodyPointerDown.x;
        const dy = e.clientY - beatBodyPointerDown.y;
        if (dx * dx + dy * dy > 64) {
          beatBodyPointerDown = null;
          return;
        }
      }
      beatBodyPointerDown = null;
      const sel = typeof window.getSelection === "function" ? window.getSelection() : null;
      if (sel && String(sel.toString()).trim()) return;
      const off = caretOffsetInPreForInsert(beatBody, e.clientX, e.clientY);
      if (off == null) return;
      openReadChannelDrawer(off);
    });
  }

  document.addEventListener("keydown", onGlobalNavKey);

  document.querySelectorAll(".trust-tier-node").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (btn.disabled) return;
      const t = parseInt(String(btn.getAttribute("data-tier") || "3"), 10);
      const h = el("trust-level-value");
      if (h) h.value = String(Math.max(1, Math.min(5, t)));
      syncTrustTierVisuals();
      scheduleTrustDimSave();
    });
  });
  syncTrustTierVisuals();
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
    applyAppearanceFromStorage();
    await loadConfig();
    await loadDeepseekForm();
    syncAppearanceFormFromStorage();
    void refreshUploadRecords();
    const restored = await tryRestoreSession();
    if (!restored) await loadScript("sample");
  } catch (e) {
    setFlash(String(e.message), "err");
  } finally {
    if (fileInputBoot) fileInputBoot.disabled = false;
  }
}
void boot();
