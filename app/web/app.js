/* 微信公众号下载器 5.1 - 前端逻辑（免密钥版） */
const $ = s => document.querySelector(s);
const $$ = s => Array.from(document.querySelectorAll(s));

let PY = null;
let cfg = {};
let lastEv = 0;
let job = null;
let jobKind = "";
let albumItems = [];
let libItems = [];

const PAGE_SUB = {
  download: "粘贴链接，批量保存为 HTML / Word / PDF",
  album: "合集链接无需密钥，解析后勾选下载",
  library: "所有下载过的文章，都在这里",
  settings: "调整下载参数与外观",
};

/* ---------------- 主题 ---------------- */
const THEME_KEY = "wxdl_theme";

function currentTheme() {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

function applyTheme(t, persist) {
  const v = t === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = v;
  const btn = $("#btnTheme");
  if (btn) btn.textContent = v === "light" ? "🌙" : "☀";
  $$('input[name="theme"]').forEach(el => { el.checked = (el.value === v); });
  try { localStorage.setItem(THEME_KEY, v); } catch (e) { }
  if (persist && PY) { try { PY.save_config({ theme: v }); } catch (e) { } }
}

function initTheme() {
  let t = null;
  try { t = localStorage.getItem(THEME_KEY); } catch (e) { }
  if (!t) t = cfg.theme || "dark";
  applyTheme(t, false);
}

function toast(msg, ms = 2400) {
  let t = $(".toast");
  if (!t) { t = document.createElement("div"); t.className = "toast"; document.body.appendChild(t); }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._tm);
  t._tm = setTimeout(() => t.classList.remove("show"), ms);
}

function addLog(text, level) {
  const box = $("#logBody");
  const div = document.createElement("div");
  div.textContent = text;
  if (level === "error" || /失败|错误|异常/.test(text)) div.className = "e";
  else if (/✔|完成|成功|已保存/.test(text)) div.className = "ok";
  box.appendChild(div);
  while (box.childElementCount > 600) box.removeChild(box.firstChild);
  box.scrollTop = box.scrollHeight;
}

function setProgress(pct, text) {
  $("#progBar").style.width = Math.max(0, Math.min(100, pct || 0)) + "%";
  if (text !== undefined) $("#progText").textContent = text;
}

function goTab(name) {
  const nav = $$(".nav-item").find(n => n.dataset.tab === name);
  if (nav) nav.click();
}

/* ---------------- 初始化 ---------------- */
async function init() {
  try {
    const st = await PY.state();
    cfg = st.cfg || {};
    applyCfg();
    initTheme();
    bind();
    setInterval(poll, 700);
  } catch (e) {
    addLog("[启动异常] " + e, "error");
  }
}

function applyCfg() {
  $$("#fmtChips input").forEach(el => {
    el.checked = !!(cfg.formats && cfg.formats[el.dataset.fmt]);
  });
  if (!$$("#fmtChips input").some(el => el.checked)) {
    const h = $('#fmtChips input[data-fmt="HTML"]');
    if (h) h.checked = true;
  }
  $("#outDir").value = cfg.out_dir || "";
  $("#setDir").value = cfg.out_dir || "";
  $("#setThreads").value = cfg.threads ?? 2;
  $("#setInterval").value = cfg.interval ?? 2;
  $("#setRetry").value = cfg.retry ?? 2;
  $("#setName").value = cfg.name_template || "{date}-{title}";
  $("#setGroup").checked = cfg.group_by_account !== false;
  $("#setSkip").checked = cfg.skip_downloaded !== false;
  $("#setImages").checked = cfg.download_images !== false;
  $("#setCover").checked = cfg.download_cover !== false;
  $("#setComments").checked = !!cfg.download_comments;
  $("#setAudio").checked = !!cfg.download_audio;
  $("#setVideo").checked = !!cfg.download_video;
  $("#setMcp").checked = !!cfg.mcp_enabled;
}

/* ---------------- 轮询 ---------------- */
async function poll() {
  try {
    const evs = await PY.get_events(lastEv);
    for (const e of evs) {
      lastEv = e.id;
      if (e.type === "log") addLog(e.text);
      else if (e.type === "progress") {
        const d = e.data;
        const pct = d.total ? Math.round(d.done * 100 / d.total) : 0;
        setProgress(pct, d.running ? `${d.done}/${d.total} · ${d.current || ""}` : `完成 ${d.ok} 成功 / ${d.fail} 失败`);
        $("#btnPause").disabled = !d.running;
        $("#btnStop").disabled = !d.running;
      }
    }
    if (job) await pollJob();
  } catch (e) { /* ignore */ }
}

async function pollJob() {
  const st = await PY.job_status(job);
  if (!st || st.status === "missing") { job = null; return; }
  if (st.progress) setProgress(st.percent || 0, st.progress);
  if (st.status === "running") return;
  const kind = jobKind;
  job = null; jobKind = "";
  if (st.status === "error") {
    setProgress(0, "任务失败");
    toast("任务失败：" + st.error, 6000);
    addLog("[错误] " + st.error, "error");
    return;
  }
  if (kind === "album") {
    const res = st.result || {};
    albumItems = res.items || [];
    renderAlbum();
    $("#albumHint").textContent = `合集：${res.title || "未命名"} · ${albumItems.length} 篇`;
    setProgress(100, `合集解析完成：${albumItems.length} 篇`);
    toast(`合集共 ${albumItems.length} 篇`);
  } else if (kind === "download") {
    const r = st.result || {};
    setProgress(100, `下载完成：成功 ${r.ok || 0} 篇，失败 ${r.fail || 0} 篇`);
    if (r.fail) {
      toast(`有 ${r.fail} 篇失败：${r.last_error || "详见日志"}`, 7000);
      addLog(`[提示] ${r.last_error || "下载失败"}`, "error");
    } else {
      toast(`下载完成：成功 ${r.ok || 0} 篇`);
    }
    if ($("#tab-library").classList.contains("active")) queryLib();
  }
}

/* ---------------- 事件绑定 ---------------- */
function bind() {
  $$(".nav-item").forEach(el => el.onclick = () => {
    $$(".nav-item").forEach(n => n.classList.remove("active"));
    el.classList.add("active");
    $$(".panel").forEach(p => p.classList.remove("active"));
    $("#tab-" + el.dataset.tab).classList.add("active");
    const name = el.dataset.title || "文章下载";
    $("#pageTitle").textContent = name;
    $("#pageSub").textContent = PAGE_SUB[el.dataset.tab] || "";
    if (el.dataset.tab === "library") queryLib();
  });

  $("#btnOpenDir").onclick = () => PY.open_path("");
  $("#btnPickDir").onclick = async () => {
    const r = await PY.choose_dir();
    if (r && r.ok) { cfg.out_dir = r.path; $("#outDir").value = r.path; $("#setDir").value = r.path; }
  };
  $("#urlInput").oninput = () => {
    const n = $("#urlInput").value.split(/\n/).filter(s => s.trim()).length;
    $("#linkCount").textContent = n + " 条链接";
  };
  $("#btnClearUrl").onclick = () => { $("#urlInput").value = ""; $("#linkCount").textContent = "0 条链接"; };
  $("#btnStartDl").onclick = startDownload;
  $("#btnPause").onclick = async () => {
    const r = await PY.pause_download();
    $("#btnPause").textContent = (r.state && r.state.paused) ? "继续" : "暂停";
  };
  $("#btnStop").onclick = () => PY.stop_download();

  $("#btnHelp").onclick = () => $("#modalHelp").classList.add("show");
  $("#btnHelpClose").onclick = () => $("#modalHelp").classList.remove("show");
  $("#btnGoHist2").onclick = () => { $("#modalHelp").classList.remove("show"); openHist(); };
  $("#btnGoAlbum").onclick = () => { $("#modalHelp").classList.remove("show"); goTab("album"); };
  $("#btnQuickHist").onclick = openHist;
  $("#btnQuickAlbum").onclick = () => goTab("album");
  $("#btnTheme").onclick = () => applyTheme(currentTheme() === "light" ? "dark" : "light", true);

  // 从微信记录导入
  $("#btnGetKey").onclick = openHist;
  $("#btnHistClose").onclick = () => $("#modalHist").classList.remove("show");
  $("#btnHistReload").onclick = loadHist;
  $("#btnHistDl").onclick = downloadHist;
  $("#btnHistDelSel").onclick = deleteSelHist;
  $("#btnHistClearAll").onclick = clearAllHist;
  $("#histList").addEventListener("click", onHistListClick);
  $("#btnHistAll").onclick = () => $$("#histList input[type=checkbox]").forEach(c => c.checked = true);
  $("#btnHistNone").onclick = () => $$("#histList input[type=checkbox]").forEach(c => c.checked = false);
  $("#histKw").oninput = () => {
    clearTimeout($("#histKw")._tm);
    $("#histKw")._tm = setTimeout(loadHist, 400);
  };

  // 合集
  $("#btnAlbumParse").onclick = parseAlbum;
  $("#btnAlbumDlAll").onclick = () => downloadItems(albumItems);
  $("#btnAlbumDlSel").onclick = () => downloadItems(pickSelected("albumTable", albumItems));

  // 文章库
  $("#btnLibQuery").onclick = queryLib;
  $("#btnLibExport").onclick = () => exportTable(libItems, "文章库");
  $("#btnLibDl").onclick = () => downloadItems(pickSelected("libTable", libItems));

  // 设置
  $("#btnSaveCfg").onclick = saveCfg;
  $$('input[name="theme"]').forEach(el => {
    el.onchange = () => { if (el.checked) applyTheme(el.value, true); };
  });
  $("#setMcp").onchange = async () => {
    const r = await PY.mcp_toggle($("#setMcp").checked);
    if (!r.ok) { toast(r.error || "MCP 启动失败"); $("#setMcp").checked = false; }
    else toast(r.msg || "已更新");
  };

  $("#btnClearLog").onclick = () => { $("#logBody").innerHTML = ""; };
  $("#btnCopyLog").onclick = async () => {
    const txt = ($("#logBody").innerText || "").trim();
    if (!txt) return toast("日志是空的");
    const r = await PY.copy_text(txt);
    toast(r.ok ? "日志已复制到剪贴板" : (r.error || "复制失败"));
  };
  $("#btnToggleLog").onclick = () => {
    $(".logs").classList.toggle("collapsed");
    $("#btnToggleLog").textContent = $(".logs").classList.contains("collapsed") ? "展开" : "收起";
  };
}

/* ---------------- 下载 ---------------- */
function currentFormats() {
  const f = {};
  $$("#fmtChips input").forEach(el => f[el.dataset.fmt] = el.checked);
  return f;
}

async function startDownload() {
  const txt = $("#urlInput").value.trim();
  if (!txt) return toast("请先粘贴文章链接");
  const formats = currentFormats();
  if (!Object.values(formats).some(Boolean)) return toast("请至少选择一种导出格式");
  await PY.save_config({ formats, out_dir: $("#outDir").value });
  const r = await PY.start_download({ urls: txt });
  if (!r.ok) return toast(r.error || "启动失败");
  job = r.job; jobKind = "download";
  $("#btnPause").disabled = false; $("#btnStop").disabled = false;
  $("#btnPause").textContent = "暂停";
  toast(`已开始下载 ${r.count} 篇`);
  setProgress(0, "准备中…");
}

async function downloadItems(items) {
  if (!items || !items.length) return toast("请先勾选文章");
  const formats = currentFormats();
  await PY.save_config({ formats, out_dir: $("#outDir").value });
  const r = await PY.start_download({ items });
  if (!r.ok) return toast(r.error || "启动失败");
  job = r.job; jobKind = "download";
  $("#btnPause").disabled = false; $("#btnStop").disabled = false;
  $("#btnPause").textContent = "暂停";
  toast(`已开始下载 ${r.count} 篇`);
  setProgress(0, "准备中…");
}

function pickSelected(tableId, arr) {
  const out = [];
  $$(`#${tableId} tbody tr`).forEach(tr => {
    const cb = tr.querySelector("input[type=checkbox]");
    if (cb && cb.checked) {
      const it = arr[Number(tr.dataset.i)];
      if (it) out.push(it);
    }
  });
  return out;
}

/* ---------------- 从微信记录导入 ---------------- */
let histItems = [];

async function openHist() {
  $("#modalHist").classList.add("show");
  await loadHist();
}

async function loadHist() {
  $("#histList").innerHTML = '<div class="hist-empty">正在读取微信浏览记录…</div>';
  const r = await PY.wx_history_scan({ limit: 400, keyword: $("#histKw").value.trim() });
  if (!r.ok) {
    $("#histList").innerHTML = '<div class="hist-empty">' + esc(r.error || "读取失败") + "</div>";
    return;
  }
  histItems = r.items || [];
  renderHist();
  fillHistTitles();
}

let histTitleBusy = false;
async function fillHistTitles() {
  if (histTitleBusy) return;
  const need = histItems.filter(it => !it.title).slice(0, 6).map(it => it.url);
  if (!need.length) return;
  histTitleBusy = true;
  try {
    const r = await PY.wx_history_titles(need);
    if (r && r.ok && r.titles) {
      let changed = false;
      histItems.forEach(it => {
        if (!it.title && r.titles[it.url]) { it.title = r.titles[it.url]; changed = true; }
      });
      if (changed) renderHist();
    }
  } catch (e) { /* 忽略 */ }
  finally { histTitleBusy = false; }
}

function renderHist() {
  const box = $("#histList");
  if (!histItems.length) {
    box.innerHTML = '<div class="hist-empty">没有找到公众号文章记录。先在电脑版微信里打开几篇文章，再点「重新扫描」。</div>';
    $("#histTip").textContent = "读取微信内置浏览器的本地访问记录，不需要密钥";
    return;
  }
  box.innerHTML = histItems.map((it, i) =>
    '<div class="hist-item">' +
    '<input type="checkbox" data-i="' + i + '" checked>' +
    '<span class="ht"><span class="hn">' + esc(it.title || "（未取标题，下载时自动识别）") + "</span>" +
    '<span class="hu">' + esc(it.url) + "</span></span>" +
    '<span class="hd">' + esc(it.time || "") + "</span>" +
    '<button class="hx" data-del="' + i + '" title="从微信本地记录中删除这一条">×</button>' +
    "</div>").join("");
  $("#histTip").textContent = "共 " + histItems.length + " 篇（浏览历史 + 图标库），默认全选";
}

function pickHist() {
  return $$("#histList input[type=checkbox]").filter(c => c.checked)
    .map(c => histItems[+c.dataset.i]).filter(Boolean);
}

function onHistListClick(e) {
  const b = e.target.closest(".hx");
  if (!b) return;
  e.preventDefault();
  e.stopPropagation();
  const it = histItems[Number(b.dataset.del)];
  if (it) deleteHistUrls([it.url]);
}

async function deleteHistUrls(urls) {
  urls = (urls || []).filter(Boolean);
  if (!urls.length) return toast("没有要删除的记录");
  const yes = window.confirm("确定要从微信本地记录中真正删除这 " + urls.length +
    " 条吗？\n\n删除后无法恢复；只清理本机浏览记录，不影响微信聊天。");
  if (!yes) return;
  const r = await PY.wx_history_delete(urls);
  if (!r || !r.ok) return toast((r && r.error) || "删除失败");
  const gone = new Set(urls);
  histItems = histItems.filter(it => !gone.has(it.url));
  renderHist();
  if (r.removed) toast("已从微信记录中删除 " + r.removed + " 条");
  else toast("没有删到：数据库正被微信占用，退出电脑版微信后再试", 5600);
}

async function deleteSelHist() {
  const picked = pickHist().map(it => it.url);
  if (!picked.length) return toast("请先勾选要删除的记录");
  await deleteHistUrls(picked);
}

async function clearAllHist() {
  if (!histItems.length) return toast("列表已经是空的");
  await deleteHistUrls(histItems.map(it => it.url));
}

async function downloadHist() {
  const picked = pickHist();
  if (!picked.length) return toast("请先勾选要下载的文章");
  $("#modalHist").classList.remove("show");
  const r = await PY.start_download({ urls: picked.map(i => i.url).join("\n") });
  if (!r.ok) return toast(r.error || "下载启动失败", 4200);
  toast("已加入下载队列：" + (r.count || picked.length) + " 篇");
  goTab("download");
}

/* ---------------- 合集 ---------------- */
async function parseAlbum() {
  const url = $("#albumUrl").value.trim();
  if (!url) return toast("请粘贴合集链接");
  const r = await PY.album_fetch({ url });
  if (!r.ok) return toast(r.error || "解析失败");
  job = r.job; jobKind = "album";
  $("#albumHint").textContent = "解析中…";
  toast("正在解析合集");
}

/* ---------------- 渲染 ---------------- */
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function renderAlbum() {
  const tb = $("#albumTable tbody");
  $("#albumCount").textContent = albumItems.length;
  $("#btnAlbumDlAll").style.display = albumItems.length ? "" : "none";
  if (!albumItems.length) { tb.innerHTML = `<tr><td colspan="4" class="empty">没有解析到文章</td></tr>`; return; }
  tb.innerHTML = albumItems.map((it, i) => `
    <tr data-i="${i}">
      <td><input type="checkbox" ${it.downloaded ? "" : "checked"}></td>
      <td class="title" title="${esc(it.title)}">${esc(it.title) || "（无标题）"}</td>
      <td>${esc(it.date || "")}</td>
      <td><span class="tag ${it.downloaded ? "ok" : "no"}">${it.downloaded ? "已下载" : "未下载"}</span></td>
    </tr>`).join("");
}

async function queryLib() {
  const r = await PY.db_query({ keyword: $("#libKeyword").value.trim(), only_undownloaded: $("#libUnfinished").checked });
  libItems = r.items || [];
  $("#libCount").textContent = `共 ${libItems.length} 篇`;
  const tb = $("#libTable tbody");
  if (!libItems.length) { tb.innerHTML = `<tr><td colspan="5" class="empty">暂无记录</td></tr>`; return; }
  tb.innerHTML = libItems.slice(0, 800).map((it, i) => `
    <tr data-i="${i}">
      <td><input type="checkbox" ${it.downloaded ? "" : "checked"}></td>
      <td class="title" title="${esc(it.title)}">${esc(it.title)}</td>
      <td>${esc(it.account || "")}</td>
      <td>${esc(it.date || "")}</td>
      <td><span class="tag ${it.downloaded ? "ok" : "no"}">${it.downloaded ? "已下载" : "未下载"}</span></td>
    </tr>`).join("");
}

/* ---------------- 导出 / 设置 ---------------- */
async function exportTable(items, name) {
  if (!items || !items.length) return toast("没有数据可导出");
  const r = await PY.export_table({ items, name: name || "导出" });
  if (r.ok) { toast(`已导出 ${r.count} 条：${r.path.split("\\").pop()}`, 3200); }
  else toast(r.error || "导出失败");
}

async function saveCfg() {
  const patch = {
    out_dir: $("#outDir").value,
    threads: Number($("#setThreads").value) || 2,
    interval: Number($("#setInterval").value) || 0,
    retry: Number($("#setRetry").value) || 0,
    name_template: $("#setName").value || "{date}-{title}",
    group_by_account: $("#setGroup").checked,
    skip_downloaded: $("#setSkip").checked,
    download_images: $("#setImages").checked,
    download_cover: $("#setCover").checked,
    download_comments: $("#setComments").checked,
    download_audio: $("#setAudio").checked,
    download_video: $("#setVideo").checked,
  };
  const r = await PY.save_config(patch);
  cfg = r.cfg || cfg;
  $("#saveHint").textContent = "已保存 " + new Date().toLocaleTimeString();
  toast("设置已保存");
}

/* pywebview 的桥就绪前 window.pywebview.api 就已是空对象（truthy），
   只判断“存在”会拿到空壳，之后所有 PY.xxx() 全报 is not a function。
   这里改为等具体方法可用，最多 15 秒。 */
function apiReady() {
  const a = window.pywebview && window.pywebview.api;
  return a && typeof a.state === "function" ? a : null;
}

function waitBridge(timeout = 15000) {
  return new Promise(resolve => {
    const t0 = Date.now();
    (function tick() {
      const a = apiReady();
      if (a) { resolve(a); return; }
      if (Date.now() - t0 > timeout) { resolve(null); return; }
      setTimeout(tick, 100);
    })();
  });
}

window.addEventListener("pywebviewready", () => {
  const a = apiReady();
  if (a && !PY) { PY = a; init(); }
});

waitBridge().then(api => {
  if (!api) {
    document.body.insertAdjacentHTML("beforeend",
      '<div style="position:fixed;left:0;right:0;bottom:0;padding:10px 16px;' +
      'background:#7a1f1f;color:#fff;font-size:13px;z-index:9999">' +
      "界面服务未就绪，请关闭程序后重新打开。</div>");
    return;
  }
  if (!PY) { PY = api; init(); }
});
