import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";

const app = new App({ name: "antigravity-dev-helper", version: "0.2.0" }, {});

const $ = (id) => document.getElementById(id);

let packs = [];
let dashboard = null;
let activeView = "gallery"; // "gallery" | "detail"
let currentTab = "handoff";
let viewMode = "preview"; // "preview" | "edit"
let isDirty = false;
let isMounted = false;
let canAttachContext = false;
let isGlobalSurface = false;
let toastTimer = null;
let pendingArchiveId = null;
let pendingReset = false;
let openedArchive = { filename: "", content: "" };
let hostEnvState = null;
let pendingEnvDeleteId = null;
let bootstrapSelectedTags = new Set(["global"]);
let bootstrapAvailableTags = ["global"];
let bootstrapPreviewState = null;
let bootstrapRefreshTimer = null;
let bootstrapCopyResetTimer = null;
let pitfallsModalItems = [];
let pitfallsModalTags = ["global"];
let pendingPfmDeleteId = null;

function showToast(msg, duration = 2600) {
  const el = $("toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.add("show");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), duration);
}

/**
 * Matches Python `cli.token_utils.estimate_tokens`:
 * ceil(CJK chars * 0.72 + non-CJK chars / 3.7).
 */
function estimateTokens(text) {
  if (!text) return 0;
  let cjk = 0;
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i);
    if (
      (code >= 0x4e00 && code <= 0x9fff) ||
      (code >= 0x3400 && code <= 0x4dbf) ||
      (code >= 0x3000 && code <= 0x303f) ||
      (code >= 0xf900 && code <= 0xfaff) ||
      (code >= 0xff00 && code <= 0xffef)
    ) {
      cjk++;
    }
  }
  const other = text.length - cjk;
  return Math.max(1, Math.ceil(cjk * 0.72 + other / 3.7));
}

function tokenColor(est, maxTok) {
  if (est <= 0) return "var(--color-text-tertiary, #7f8799)";
  if (est > maxTok) return "var(--danger)";
  if (est > maxTok * 0.8) return "var(--warn)";
  return "var(--ok)";
}

function formatTime(unixSec) {
  if (!unixSec) return "未记录";
  const d = new Date(unixSec * 1000);
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  return `${mm}-${dd} ${hh}:${mi}`;
}

function escapeHtml(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderInlineMd(raw) {
  let s = escapeHtml(raw);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  return s;
}

function renderMarkdown(md) {
  const lines = String(md || "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let inCode = false;
  let codeBuf = [];
  let listType = null;

  const closeList = () => {
    if (listType) {
      out.push(`</${listType}>`);
      listType = null;
    }
  };

  for (const line of lines) {
    if (line.trim().startsWith("```")) {
      closeList();
      if (!inCode) {
        inCode = true;
        codeBuf = [];
      } else {
        out.push(`<pre><code>${escapeHtml(codeBuf.join("\n"))}</code></pre>`);
        inCode = false;
        codeBuf = [];
      }
      continue;
    }
    if (inCode) {
      codeBuf.push(line);
      continue;
    }

    const trimmed = line.trim();
    if (!trimmed) {
      closeList();
      continue;
    }

    const hMatch = trimmed.match(/^(#{1,3})\s+(.*)$/);
    if (hMatch) {
      closeList();
      const lvl = hMatch[1].length;
      out.push(`<h${lvl}>${renderInlineMd(hMatch[2])}</h${lvl}>`);
      continue;
    }

    if (trimmed.startsWith("> ")) {
      closeList();
      out.push(`<blockquote>${renderInlineMd(trimmed.slice(2))}</blockquote>`);
      continue;
    }

    const ulMatch = line.match(/^\s*[-*]\s+(.*)$/);
    if (ulMatch) {
      if (listType !== "ul") {
        closeList();
        listType = "ul";
        out.push("<ul>");
      }
      out.push(`<li>${renderInlineMd(ulMatch[1])}</li>`);
      continue;
    }

    const olMatch = line.match(/^\s*\d+\.\s+(.*)$/);
    if (olMatch) {
      if (listType !== "ol") {
        closeList();
        listType = "ol";
        out.push("<ol>");
      }
      out.push(`<li>${renderInlineMd(olMatch[1])}</li>`);
      continue;
    }

    closeList();
    out.push(`<p>${renderInlineMd(line)}</p>`);
  }

  if (inCode) {
    out.push(`<pre><code>${escapeHtml(codeBuf.join("\n"))}</code></pre>`);
  }
  closeList();
  return out.join("\n");
}

function switchView(view) {
  activeView = view;
  $("gallery-view").classList.toggle("active", view === "gallery");
  $("detail-view").classList.toggle("active", view === "detail");
}

function getCurrentMarkdown() {
  if (isDirty || viewMode === "edit") {
    return $("md-editor").value;
  }
  return (dashboard && dashboard.handoff_markdown) || "";
}

function updateBudgetBar(mdText) {
  const maxTok = (dashboard && dashboard.max_tokens) || 4000;
  const est = mdText ? estimateTokens(mdText) : 0;
  const pct = Math.min(100, Math.round((est / maxTok) * 100));
  const rawPct = Math.round((est / maxTok) * 100);
  const color = tokenColor(est, maxTok);

  $("budget-text").textContent = `HANDOFF.md ~${est.toLocaleString()} / ${maxTok.toLocaleString()} tokens`;
  $("budget-pct").textContent = `${rawPct}%`;
  $("budget-pct").style.color = color;
  const fill = $("budget-fill");
  fill.style.width = `${pct}%`;
  fill.style.background = color;
}

function setDirty(flag) {
  isDirty = !!flag;
  $("dirty-indicator").classList.toggle("show", isDirty);
  $("btn-save-md").disabled = !isDirty || !(dashboard && dashboard.has_workspace);
}

function switchTab(tab) {
  currentTab = tab;
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `panel-${tab}`);
  });
}

function setViewMode(mode) {
  viewMode = mode;
  $("btn-mode-preview").classList.toggle("active", mode === "preview");
  $("btn-mode-edit").classList.toggle("active", mode === "edit");

  const hasContent = !!getCurrentMarkdown().trim();
  if (mode === "edit") {
    $("handoff-empty").style.display = "none";
    $("md-preview").style.display = "none";
    $("md-editor").style.display = "block";
    $("md-editor").focus();
  } else {
    $("md-editor").style.display = "none";
    if (!hasContent && !(dashboard && dashboard.handoff_exists)) {
      $("md-preview").style.display = "none";
      $("handoff-empty").style.display = "flex";
    } else {
      $("handoff-empty").style.display = "none";
      $("md-preview").style.display = "block";
      $("md-preview").innerHTML = renderMarkdown(getCurrentMarkdown());
    }
  }
}

/* =========================================================
   Gallery Card Rendering
   ========================================================= */
function renderGallery() {
  const q = ($("gal-search").value || "").trim().toLowerCase();
  const filtered = (packs || []).filter((p) => {
    if (!q) return true;
    const hay = `${p.conversation_title || ""} ${p.workspace_name || ""} ${p.workspace_root || ""} ${p.current_task || ""}`.toLowerCase();
    return hay.includes(q);
  });

  $("gal-pack-count").textContent = `${filtered.length} 个`;
  const grid = $("pack-grid");
  grid.innerHTML = "";

  if (!filtered.length) {
    $("gal-empty").style.display = "flex";
    return;
  }
  $("gal-empty").style.display = "none";

  for (const pack of filtered) {
    const card = document.createElement("div");
    card.className = "pack-card";
    card.setAttribute("role", "button");
    card.setAttribute("tabindex", "0");
    card.style.setProperty("--card-accent", pack.accent || "#3b82f6");

    // Cover section
    const cover = document.createElement("div");
    cover.className = "pack-cover";

    const coverTop = document.createElement("div");
    coverTop.className = "pack-cover-top";

    const badges = document.createElement("div");
    badges.className = "pack-badges";

    const rChip = document.createElement("span");
    rChip.className = "round-chip";
    rChip.textContent = pack.current_round > 0 ? `Round ${pack.current_round}` : "未初始化";
    badges.appendChild(rChip);

    if (pack.git_branch) {
      const bChip = document.createElement("span");
      bChip.className = "branch-chip";
      bChip.textContent = pack.git_branch;
      bChip.title = `${pack.git_branch}${pack.git_head ? " @ " + pack.git_head : ""}`;
      badges.appendChild(bChip);
    }
    coverTop.appendChild(badges);

    if (pack.handoff_exists) {
      const quickCopy = document.createElement("button");
      quickCopy.type = "button";
      quickCopy.className = "cover-quick-btn";
      quickCopy.textContent = "复制";
      quickCopy.title = "直接复制此交接包到剪贴板（不自动发送）";
      quickCopy.addEventListener("click", (e) => {
        e.stopPropagation();
        handleQuickCopyPack(pack);
      });
      coverTop.appendChild(quickCopy);
    }
    cover.appendChild(coverTop);

    // Conversation Title on Cover
    const convBlock = document.createElement("div");
    convBlock.className = "pack-conv-block";

    const convLabel = document.createElement("div");
    convLabel.className = "pack-conv-label";
    convLabel.textContent =
      pack.conversation_title_source === "pb" ? "对话名" :
      pack.conversation_title_source === "task" ? "当前任务" : "工作区";
    convBlock.appendChild(convLabel);

    const convTitle = document.createElement("div");
    convTitle.className = "pack-conv-title";
    convTitle.textContent = pack.conversation_title || pack.workspace_name;
    convTitle.title = pack.conversation_title || pack.workspace_name;
    convBlock.appendChild(convTitle);
    cover.appendChild(convBlock);

    // Token Budget Meter on Cover
    const meter = document.createElement("div");
    meter.className = "cover-meter";

    const est = pack.total_tokens_est || 0;
    const maxTok = pack.max_tokens || 4000;
    const rawPct = maxTok > 0 ? Math.round((est / maxTok) * 100) : 0;
    const barPct = Math.min(100, rawPct);
    const barColor = tokenColor(est, maxTok);

    const meterTop = document.createElement("div");
    meterTop.className = "cover-meter-top";

    const meterNum = document.createElement("span");
    meterNum.className = "cover-meter-num";
    meterNum.textContent = pack.handoff_exists
      ? `~${est.toLocaleString()} / ${maxTok.toLocaleString()} tok`
      : "尚未生成 HANDOFF.md";

    const meterPct = document.createElement("span");
    meterPct.className = "cover-meter-pct";
    meterPct.style.color = barColor;
    meterPct.textContent = pack.handoff_exists ? `${rawPct}%` : "—";

    meterTop.appendChild(meterNum);
    meterTop.appendChild(meterPct);

    const track = document.createElement("div");
    track.className = "cover-meter-track";
    const fill = document.createElement("div");
    fill.className = "cover-meter-fill";
    fill.style.width = `${pack.handoff_exists ? barPct : 0}%`;
    fill.style.background = barColor;
    track.appendChild(fill);

    meter.appendChild(meterTop);
    meter.appendChild(track);
    cover.appendChild(meter);

    card.appendChild(cover);

    // Card Footer
    const foot = document.createElement("div");
    foot.className = "pack-foot";

    const footTop = document.createElement("div");
    footTop.className = "pack-foot-top";

    const wsName = document.createElement("span");
    wsName.className = "pack-ws-name";
    wsName.textContent = pack.workspace_name;
    wsName.title = pack.workspace_root;

    const tm = document.createElement("span");
    tm.className = "pack-time";
    tm.textContent = formatTime(pack.updated_at);

    footTop.appendChild(wsName);
    footTop.appendChild(tm);

    const footSub = document.createElement("div");
    footSub.className = "pack-foot-sub";
    const pfBit = `避坑 ${pack.pitfall_total || 0} 条` + (pack.pitfall_pinned ? ` (${pack.pitfall_pinned} Pin)` : "");
    footSub.textContent = pack.current_task ? `${pfBit} · ${pack.current_task}` : pfBit;
    footSub.title = pack.current_task || pack.workspace_root;

    foot.appendChild(footTop);
    foot.appendChild(footSub);
    card.appendChild(foot);

    const openCard = () => openPackDetail(pack.workspace_root);
    card.addEventListener("click", openCard);
    card.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openCard();
      }
    });

    grid.appendChild(card);
  }
}

/* =========================================================
   Detail View Rendering
   ========================================================= */
function renderDashboard(data, preserveEditor = false) {
  if (!data) return;
  dashboard = data;
  if (Array.isArray(data.packs)) {
    packs = data.packs;
    renderGallery();
  }

  $("detail-conv-title").textContent = data.conversation_title || data.workspace_name || "Dev Handoff";
  $("detail-conv-title").title = data.conversation_title || "";
  $("detail-ws-sub").textContent = data.workspace_root || "";
  $("detail-ws-sub").title = data.workspace_root || "";

  $("pill-round").textContent = `Round ${data.current_round || 0}`;
  const git = data.git || {};
  const gitPill = $("pill-git");
  if (git.is_git_repo) {
    const branch = git.branch || "HEAD";
    const head = git.head_commit || "unborn";
    const dirty = git.dirty_count > 0 ? ` · ${git.dirty_count} 变更` : " · clean";
    gitPill.textContent = `${branch} @ ${head}${dirty}`;
    gitPill.className = "pill" + (git.dirty_count > 0 ? " pill-warn" : " pill-ok");
  } else {
    gitPill.textContent = data.has_workspace ? "非 Git 目录" : "未选择工作区";
    gitPill.className = "pill";
  }

  const pstats = data.pitfall_stats || { active: 0, sleeping: 0, global_count: 0, global_cap: 4 };
  $("pill-pf").textContent = `避坑 ${pstats.active} 激活 / ${pstats.sleeping} 休眠`;
  $("badge-pf").textContent = String((data.pitfalls || []).length);
  $("badge-arch").textContent = String((data.archives || []).length);

  if (!preserveEditor || !isDirty) {
    $("md-editor").value = data.handoff_markdown || "";
    setDirty(false);
  }
  updateBudgetBar(getCurrentMarkdown());
  setViewMode(viewMode);

  $("btn-empty-rerender").style.display = data.state_exists ? "inline-flex" : "none";
  $("btn-rerender").disabled = !data.has_workspace;
  $("btn-open-dir").disabled = !data.has_workspace;

  const hasMd = !!getCurrentMarkdown().trim();
  $("btn-copy-handoff").disabled = !hasMd;
  $("btn-attach-ctx").disabled = !hasMd;

  renderPitfalls(data);
  renderArchives(data);
}

function renderPitfalls(data) {
  const pstats = data.pitfall_stats || { active: 0, sleeping: 0, global_count: 0, global_cap: 4 };
  const gCapEl = $("pf-global-cap");
  gCapEl.textContent = `Global ${pstats.global_count} / ${pstats.global_cap}`;
  gCapEl.className = "pill" + (pstats.global_count >= pstats.global_cap ? " pill-warn" : "");

  const all = data.pitfalls || [];
  const active = all.filter((p) => p.status === "active");
  const sleeping = all.filter((p) => p.status !== "active");

  $("pf-active-count").textContent = `${active.length} 条`;
  $("pf-sleep-count").textContent = `${sleeping.length} 条`;

  renderPitfallList($("pf-active-list"), active, false);
  renderPitfallList($("pf-sleep-list"), sleeping, true);
}

function renderPitfallList(container, items, isSleeping) {
  container.innerHTML = "";
  if (!items.length) {
    const empty = document.createElement("div");
    empty.style.cssText = "font-size:11px;color:var(--color-text-tertiary,#7f8799);padding:4px 2px;";
    empty.textContent = isSleeping ? "暂无休眠中的 file 级避坑。" : "暂无激活避坑。";
    container.appendChild(empty);
    return;
  }

  for (const p of items) {
    const card = document.createElement("div");
    card.className = "pf-card" + (isSleeping ? " sleeping" : "");

    const head = document.createElement("div");
    head.className = "pf-head";

    const dot = document.createElement("span");
    dot.className = "dot " + (isSleeping ? "dot-sleep" : "dot-active");
    head.appendChild(dot);

    const idSpan = document.createElement("span");
    idSpan.className = "pf-id";
    idSpan.textContent = p.id;
    head.appendChild(idSpan);

    const scopeTag = document.createElement("span");
    scopeTag.className = "pf-tag" + (p.scope === "global" ? " pf-tag-global" : "");
    scopeTag.textContent =
      p.scope === "global"
        ? "global"
        : `file: ${(p.files || []).join(", ") || "(unscoped)"}`;
    head.appendChild(scopeTag);

    if (p.pinned) {
      const pinTag = document.createElement("span");
      pinTag.className = "pf-tag pf-tag-pin";
      pinTag.textContent = "PIN";
      head.appendChild(pinTag);
    }

    const rule = document.createElement("div");
    rule.className = "pf-rule";
    rule.textContent = p.rule;

    const foot = document.createElement("div");
    foot.className = "pf-foot";

    const meta = document.createElement("span");
    if (p.pinned) {
      meta.textContent = `R${p.created_round} 创建 · 已置顶（永不过期）`;
    } else if (p.scope === "global") {
      meta.textContent = `R${p.created_round} 创建 · 全局常驻`;
    } else {
      meta.textContent = `最近激活 R${p.last_active_round} · 剩余 TTL ${p.ttl_remaining ?? 0} 轮`;
    }
    foot.appendChild(meta);

    const actions = document.createElement("div");
    actions.className = "pf-actions";

    const pinBtn = document.createElement("button");
    pinBtn.type = "button";
    pinBtn.className = "btn btn-sm";
    pinBtn.textContent = p.pinned ? "取消 Pin" : "Pin";
    pinBtn.addEventListener("click", () => handleMutatePitfall({ action: "toggle_pin", id: p.id }));
    actions.appendChild(pinBtn);

    const archBtn = document.createElement("button");
    archBtn.type = "button";
    archBtn.className = "btn btn-sm btn-danger";
    const confirming = pendingArchiveId === p.id;
    archBtn.textContent = confirming ? "确认归档?" : "归档";
    archBtn.addEventListener("click", () => {
      if (pendingArchiveId !== p.id) {
        pendingArchiveId = p.id;
        renderPitfalls(dashboard);
        setTimeout(() => {
          if (pendingArchiveId === p.id) {
            pendingArchiveId = null;
            if (dashboard) renderPitfalls(dashboard);
          }
        }, 4000);
        return;
      }
      pendingArchiveId = null;
      handleMutatePitfall({ action: "archive", id: p.id, reason: "Archived from Dev Handoff panel" });
    });
    actions.appendChild(archBtn);

    foot.appendChild(actions);
    card.appendChild(head);
    card.appendChild(rule);
    card.appendChild(foot);
    container.appendChild(card);
  }
}

function renderArchives(data) {
  const archives = data.archives || [];
  $("arch-count").textContent = `${archives.length} 份`;
  const list = $("arch-list");
  list.innerHTML = "";

  if (!archives.length) {
    const empty = document.createElement("div");
    empty.style.cssText = "font-size:11px;color:var(--color-text-tertiary,#7f8799);padding:4px 2px;";
    empty.textContent = "尚无历史归档文件（Round 2+ 滚动或归档避坑后自动生成）。";
    list.appendChild(empty);
    return;
  }

  for (const item of archives) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "arch-item" + (openedArchive.filename === item.name ? " active" : "");

    const left = document.createElement("span");
    left.className = "arch-name";
    left.textContent = item.name;

    const right = document.createElement("span");
    right.className = "arch-meta";
    const kb = (item.size_bytes / 1024).toFixed(1);
    right.textContent = `${kb} KB`;

    btn.appendChild(left);
    btn.appendChild(right);
    btn.addEventListener("click", () => handleReadArchive(item.name));
    list.appendChild(btn);
  }
}

/* =========================================================
   Server Tool Invocations
   ========================================================= */
async function callTool(name, args = {}) {
  const res = await app.callServerTool({ name, arguments: args });
  if (res && res.isError) {
    const errText = (res.content && res.content[0] && res.content[0].text) || "操作失败";
    throw new Error(errText);
  }
  return res;
}

async function refreshGallery(silent = false) {
  try {
    const res = await callTool("list_packs", {});
    const sc = res && res.structuredContent;
    if (sc && Array.isArray(sc.packs)) {
      packs = sc.packs;
      renderGallery();
      if (!silent) showToast(`已刷新（共 ${packs.length} 个交接包）`);
    }
  } catch (err) {
    showToast(err.message || "刷新交接包库失败");
  }
}

async function openPackDetail(workspaceRoot) {
  try {
    const res = await callTool("set_workspace", { workspace: workspaceRoot });
    if (res && res.structuredContent) {
      openedArchive = { filename: "", content: "" };
      $("arch-viewer").classList.remove("open");
      viewMode = "preview";
      switchTab("handoff");
      renderDashboard(res.structuredContent, false);
      switchView("detail");
    }
  } catch (err) {
    showToast(err.message || "加载交接包失败");
  }
}

async function handleQuickCopyPack(pack) {
  try {
    const res = await callTool("copy_handoff", { workspace: pack.workspace_root });
    const sc = res && res.structuredContent;
    if (sc && sc.copied) {
      showToast(`已复制「${pack.workspace_name}」（~${(sc.est_tokens || 0).toLocaleString()} tok），切新对话按 Ctrl+V 粘贴`);
      return;
    }
    if (sc && sc.text) {
      const ok = await tryBrowserClipboard(sc.text);
      if (ok) {
        showToast(`已复制「${pack.workspace_name}」（~${(sc.est_tokens || 0).toLocaleString()} tok）`);
      } else {
        openCopyModal(sc.text);
      }
    }
  } catch (err) {
    showToast(err.message || "复制失败");
  }
}

async function handleAddWorkspaceFromGallery() {
  const raw = $("gal-ws-input").value.trim();
  if (!raw) {
    showToast("请输入目标项目目录路径");
    return;
  }
  try {
    const res = await callTool("set_workspace", { workspace: raw });
    if (res && res.structuredContent) {
      $("gal-ws-input").value = "";
      $("gal-add-bar").classList.remove("open");
      renderDashboard(res.structuredContent, false);
      switchView("detail");
      showToast(`已打开工作区：${res.structuredContent.workspace_name}`);
    }
  } catch (err) {
    showToast(err.message || "添加工作区失败");
  }
}

async function refreshDetail(preserveEditor = false) {
  try {
    const ws = (dashboard && dashboard.workspace_root) || "";
    const res = await callTool("get_dashboard", ws ? { workspace: ws } : {});
    if (res && res.structuredContent) {
      renderDashboard(res.structuredContent, preserveEditor);
    }
  } catch (err) {
    showToast(err.message || "刷新失败");
  }
}

async function handleSaveHandoff() {
  if (!dashboard || !dashboard.has_workspace) return;
  const md = $("md-editor").value;
  $("btn-save-md").disabled = true;
  try {
    const res = await callTool("save_handoff", {
      workspace: dashboard.workspace_root,
      markdown: md,
    });
    if (res && res.structuredContent) {
      renderDashboard(res.structuredContent, false);
      showToast(`已保存 HANDOFF.md（~${res.structuredContent.total_tokens_est.toLocaleString()} tok）`);
    }
  } catch (err) {
    $("btn-save-md").disabled = false;
    showToast(err.message || "保存失败");
  }
}

async function handleRerender() {
  if (!dashboard || !dashboard.has_workspace) return;
  $("btn-rerender").disabled = true;
  try {
    const res = await callTool("rerender_handoff", { workspace: dashboard.workspace_root });
    if (res && res.structuredContent) {
      renderDashboard(res.structuredContent, false);
      showToast(`已重渲 HANDOFF.md（~${res.structuredContent.total_tokens_est.toLocaleString()} tok）`);
    }
  } catch (err) {
    showToast(err.message || "重渲失败");
  } finally {
    $("btn-rerender").disabled = false;
  }
}

async function handleMutatePitfall(payload) {
  if (!dashboard || !dashboard.has_workspace) return;
  try {
    const res = await callTool("mutate_pitfall", {
      workspace: dashboard.workspace_root,
      auto_render: true,
      ...payload,
    });
    if (res && res.structuredContent) {
      renderDashboard(res.structuredContent, false);
      showToast(res.structuredContent.notice || "避坑库已更新");
    }
  } catch (err) {
    showToast(err.message || "避坑更新失败");
  }
}

async function handleAddPitfallSubmit(e) {
  e.preventDefault();
  const scope = $("pf-scope").value;
  const rule = $("pf-rule").value.trim();
  const filesRaw = $("pf-files").value.trim();
  const pinned = $("pf-pinned").checked;

  if (!rule) {
    showToast("请输入避坑规则内容");
    $("pf-rule").focus();
    return;
  }
  if (scope === "file" && !filesRaw) {
    showToast("file 级避坑请填写相对路径或目录前缀");
    $("pf-files").focus();
    return;
  }

  const files = filesRaw
    ? filesRaw.split(/[,，]/).map((s) => s.trim()).filter(Boolean)
    : [];

  await handleMutatePitfall({ action: "add", scope, files, rule, pinned });
  $("pf-rule").value = "";
  $("pf-files").value = "";
  $("pf-pinned").checked = false;
  $("pf-add-form").classList.remove("open");
}

async function handleReadArchive(filename) {
  if (!dashboard || !dashboard.has_workspace) return;
  try {
    const res = await callTool("read_archive", {
      workspace: dashboard.workspace_root,
      filename,
    });
    const sc = res && res.structuredContent;
    if (sc) {
      openedArchive = { filename: sc.filename, content: sc.content };
      $("arch-viewer-title").textContent = `${sc.filename} (~${(sc.est_tokens || 0).toLocaleString()} tok)`;
      $("arch-viewer-body").textContent = sc.content;
      $("arch-viewer").classList.add("open");
      renderArchives(dashboard);
    }
  } catch (err) {
    showToast(err.message || "读取归档失败");
  }
}

async function handleResetState() {
  if (!dashboard || !dashboard.has_workspace) return;
  const btn = $("btn-reset-state");
  if (!pendingReset) {
    pendingReset = true;
    btn.textContent = "再次点击确认重置";
    setTimeout(() => {
      if (pendingReset) {
        pendingReset = false;
        btn.textContent = "重置交接状态";
      }
    }, 4500);
    return;
  }
  pendingReset = false;
  btn.textContent = "重置交接状态";
  try {
    const keepArchives = $("chk-keep-arch").checked;
    const res = await callTool("reset_handoff", {
      workspace: dashboard.workspace_root,
      keep_archives: keepArchives,
    });
    if (res && res.structuredContent) {
      openedArchive = { filename: "", content: "" };
      $("arch-viewer").classList.remove("open");
      renderDashboard(res.structuredContent, false);
      showToast(res.structuredContent.notice || "已重置工作记忆");
    }
  } catch (err) {
    showToast(err.message || "重置失败");
  }
}

async function tryBrowserClipboard(text) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {}
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    ta.style.top = "0";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return !!ok;
  } catch {
    return false;
  }
}

function openCopyModal(text) {
  $("copy-modal-text").value = text || "";
  $("copy-modal").classList.add("open");
  setTimeout(() => {
    const ta = $("copy-modal-text");
    ta.focus();
    ta.select();
  }, 30);
}

// =========================================================================
// Persistent Host Environment Editor Modal
// =========================================================================

const PRESET_SCOPES = new Set([
  "always",
  "stack:python",
  "stack:java",
  "stack:cpp",
  "stack:node",
  "stack:rust",
  "stack:go",
]);

function getActiveHostEnvWorkspace() {
  if (activeView === "detail" && dashboard && dashboard.has_workspace && dashboard.workspace_root) {
    return dashboard.workspace_root;
  }
  return "";
}

function resetEnvEntryForm() {
  $("env-edit-id").value = "";
  $("env-cat-input").value = "";
  $("env-val-input").value = "";
  $("env-scope-select").value = "always";
  $("env-scope-custom").value = "";
  $("env-scope-custom").style.display = "none";
  $("env-pin-check").checked = true;
  $("btn-env-form-submit").textContent = "保存条目";
}

function openEnvEntryFormForEdit(entry) {
  $("env-edit-id").value = entry.id || "";
  $("env-cat-input").value = entry.category || "";
  $("env-val-input").value = entry.value || "";
  const sc = (entry.scope || "always").toLowerCase();
  if (PRESET_SCOPES.has(sc)) {
    $("env-scope-select").value = sc;
    $("env-scope-custom").value = "";
    $("env-scope-custom").style.display = "none";
  } else {
    $("env-scope-select").value = "custom";
    $("env-scope-custom").value = sc;
    $("env-scope-custom").style.display = "block";
  }
  $("env-pin-check").checked = !!entry.pinned;
  $("btn-env-form-submit").textContent = "更新条目";
  $("env-entry-form").classList.add("open");
  $("env-val-input").focus();
}

function renderHostEnvModal(data) {
  if (!data) return;
  hostEnvState = data;

  const preview = data.preview || {};
  const est = Number(preview.tokens_est || 0);
  const budget = Number(preview.budget || 500);
  const pct = budget > 0 ? Math.min(100, Math.round((est / budget) * 100)) : 0;
  const col = tokenColor(est, budget);

  const pill = $("env-budget-pill");
  pill.textContent = `~${est} / ${budget} tok${preview.trimmed ? " (已裁剪)" : ""}`;
  pill.style.borderColor = col;
  pill.style.color = col;

  const fill = $("env-budget-fill");
  fill.style.width = `${pct}%`;
  fill.style.background = col;

  // Git identity section
  const gid = data.git_identity || {};
  const eff = gid.effective || {};
  const def = gid.profile_default || data.git_identity_default || {};
  const loc = gid.repo_local || {};
  const sourceLabels = {
    repo_local: "项目局部优先",
    profile_default: "本机默认",
    git_global: "Git 全局",
    unset: "未配置",
  };
  const effPill = $("env-git-eff-pill");
  const srcLabel = sourceLabels[eff.source] || "未配置";
  effPill.textContent = eff.display ? `${srcLabel}：${eff.display}` : "未配置";
  effPill.style.color = eff.source === "repo_local" ? "var(--ok)" : "";
  effPill.style.borderColor = eff.source === "repo_local" ? "var(--ok)" : "";

  $("env-git-def-name").value = def.name || "";
  $("env-git-def-email").value = def.email || "";
  $("chk-env-auto-detect").checked = data.auto_detect !== false;

  const repoBox = $("env-repo-git-box");
  if (data.has_workspace && data.is_git_repo) {
    repoBox.style.display = "flex";
    $("env-repo-ws-tag").textContent = data.workspace_name || data.workspace_root;
    $("env-git-loc-name").value = loc.name || "";
    $("env-git-loc-email").value = loc.email || "";
    $("btn-env-reset-git-loc").disabled = !(loc.name || loc.email);
  } else {
    repoBox.style.display = "none";
  }

  // Entries list
  const entries = Array.isArray(data.entries) ? data.entries : [];
  const enabledCnt = entries.filter((e) => e.enabled !== false).length;
  const sleepingCnt = Number(preview.sleeping_count || 0);
  $("env-entry-count").textContent = `${entries.length} 条${sleepingCnt ? `（${sleepingCnt} 条按栈休眠）` : ""}`;

  const listEl = $("env-entry-list");
  listEl.innerHTML = "";

  if (!entries.length) {
    listEl.innerHTML = `
      <div class="empty-state" style="padding:14px 10px;">
        <strong>尚未添加本机常驻环境</strong>
        <div>点击上方「自动探测」一键识别 Python/Git，或点击「+ 新增条目」录入 Java / C++ / 代理等环境。</div>
      </div>
    `;
  } else {
    for (const e of entries) {
      const enabled = e.enabled !== false;
      const isActive = enabled && e.is_active !== false;
      const card = document.createElement("div");
      card.className = `env-card${isActive ? "" : " inactive"}`;

      const scope = e.scope || "always";
      const scopeTag = scope === "always"
        ? `<span class="pf-tag pf-tag-global">always</span>`
        : `<span class="pf-tag">${escapeHtml(scope)}</span>`;
      const pinTag = e.pinned ? `<span class="pf-tag pf-tag-pin">PIN</span>` : "";
      const stateText = !enabled
        ? "已停用"
        : isActive
          ? "当前生效"
          : "按栈休眠 (0 tok)";
      const isConfirmDel = pendingEnvDeleteId === e.id;

      card.innerHTML = `
        <div class="pf-head">
          <span class="dot ${isActive ? "dot-active" : "dot-sleep"}"></span>
          <span class="pf-id">${escapeHtml(e.category)}</span>
          ${scopeTag}
          ${pinTag}
          <span class="spacer"></span>
          <span class="arch-meta">${stateText}</span>
        </div>
        <div class="pf-rule">${escapeHtml(e.value)}</div>
        <div class="pf-foot">
          <span class="pf-tag">${escapeHtml(e.id)}</span>
          <div class="pf-actions">
            <button class="btn btn-sm" data-env-act="edit" type="button">编辑</button>
            <button class="btn btn-sm" data-env-act="pin" type="button">${e.pinned ? "取消 Pin" : "Pin"}</button>
            <button class="btn btn-sm" data-env-act="toggle" type="button">${enabled ? "停用" : "启用"}</button>
            <button class="btn btn-sm btn-danger" data-env-act="remove" type="button">${isConfirmDel ? "确认删除?" : "删除"}</button>
          </div>
        </div>
      `;

      card.querySelector('[data-env-act="edit"]').addEventListener("click", () => {
        openEnvEntryFormForEdit(e);
      });
      card.querySelector('[data-env-act="pin"]').addEventListener("click", () => {
        handleMutateHostEnv({ action: "toggle_pin", id: e.id });
      });
      card.querySelector('[data-env-act="toggle"]').addEventListener("click", () => {
        handleMutateHostEnv({ action: "toggle_enabled", id: e.id });
      });
      card.querySelector('[data-env-act="remove"]').addEventListener("click", () => {
        if (pendingEnvDeleteId === e.id) {
          pendingEnvDeleteId = null;
          handleMutateHostEnv({ action: "remove", id: e.id });
        } else {
          pendingEnvDeleteId = e.id;
          renderHostEnvModal(hostEnvState);
          setTimeout(() => {
            if (pendingEnvDeleteId === e.id) {
              pendingEnvDeleteId = null;
              if (hostEnvState) renderHostEnvModal(hostEnvState);
            }
          }, 4000);
        }
      });

      listEl.appendChild(card);
    }
  }

  // Preview section
  const mdPreview = (preview.markdown || "").trim();
  $("env-preview-summary").textContent = `展开实时注入预览（Section 1 · ${preview.active_count || 0} 项 · ~${est} tok）`;
  $("env-preview-pre").textContent = mdPreview || "（当前无激活的本机常驻环境条目）";
  $("env-path-note").textContent = `档案位置：${data.profile_path || ""}`;

  // If backend also re-rendered current workspace's HANDOFF.md, sync detail workbench immediately
  if (data.dashboard && activeView === "detail") {
    renderDashboard(data.dashboard, false);
  }
}

async function openHostEnvModal() {
  pendingEnvDeleteId = null;
  resetEnvEntryForm();
  $("env-entry-form").classList.remove("open");
  $("env-modal").classList.add("open");
  try {
    const res = await callTool("get_host_env", { workspace: getActiveHostEnvWorkspace() });
    if (res && res.structuredContent) {
      renderHostEnvModal(res.structuredContent);
    }
  } catch (err) {
    showToast(err.message || "加载本机环境档案失败");
  }
}

function closeHostEnvModal() {
  pendingEnvDeleteId = null;
  $("env-modal").classList.remove("open");
}

async function handleMutateHostEnv(payload) {
  try {
    const res = await callTool("mutate_host_env", {
      workspace: getActiveHostEnvWorkspace(),
      auto_render: true,
      ...payload,
    });
    if (res && res.structuredContent) {
      renderHostEnvModal(res.structuredContent);
      if (res.structuredContent.notice) {
        showToast(res.structuredContent.notice);
      }
    }
  } catch (err) {
    showToast(err.message || "更新本机环境失败");
  }
}

async function handleMutateRepoGitIdentity(payload) {
  const ws = getActiveHostEnvWorkspace();
  if (!ws) {
    showToast("请先打开一个 Git 工作区详情页");
    return;
  }
  try {
    const res = await callTool("mutate_repo_git_identity", {
      workspace: ws,
      auto_render: true,
      ...payload,
    });
    if (res && res.structuredContent) {
      renderHostEnvModal(res.structuredContent);
      if (res.structuredContent.notice) {
        showToast(res.structuredContent.notice);
      }
    }
  } catch (err) {
    showToast(err.message || "更新当前仓库 Git 身份失败");
  }
}

async function handleEnvEntryFormSubmit(e) {
  e.preventDefault();
  const category = $("env-cat-input").value.trim();
  const value = $("env-val-input").value.trim();
  if (!category) {
    showToast("请填写环境分类（如 Python / Java / C++）");
    $("env-cat-input").focus();
    return;
  }
  if (!value) {
    showToast("请填写具体环境描述");
    $("env-val-input").focus();
    return;
  }
  const selScope = $("env-scope-select").value;
  const scope = selScope === "custom"
    ? ($("env-scope-custom").value.trim() || "always")
    : selScope;
  const entryId = $("env-edit-id").value.trim();
  const pinned = $("env-pin-check").checked;

  await handleMutateHostEnv({
    action: "upsert",
    id: entryId || undefined,
    category,
    value,
    scope,
    pinned,
  });
  resetEnvEntryForm();
  $("env-entry-form").classList.remove("open");
}

// =========================================================================
// New Project Bootstrap Card & Global Pitfalls Manager Modal
// =========================================================================

function getSelectedBootstrapTags() {
  const out = [];
  for (const t of bootstrapSelectedTags) {
    if (t && t !== "global") out.push(t);
  }
  return out;
}

function renderBootstrapTags() {
  const bar = $("boot-tags-bar");
  if (!bar) return;
  bar.innerHTML = "";

  const lockChip = document.createElement("button");
  lockChip.type = "button";
  lockChip.className = "boot-chip locked";
  lockChip.disabled = true;
  lockChip.title = "global 红线规则默认始终包含";
  lockChip.textContent = "🔒 global";
  bar.appendChild(lockChip);

  const rest = (bootstrapAvailableTags || []).filter((t) => t && t !== "global");
  for (const tag of rest) {
    const btn = document.createElement("button");
    btn.type = "button";
    const active = bootstrapSelectedTags.has(tag);
    btn.className = `boot-chip${active ? " selected" : ""}`;
    btn.textContent = `${active ? "✓ " : ""}${tag}`;
    btn.addEventListener("click", () => {
      if (bootstrapSelectedTags.has(tag)) {
        bootstrapSelectedTags.delete(tag);
      } else {
        bootstrapSelectedTags.add(tag);
      }
      renderBootstrapTags();
      refreshBootstrapPreview();
    });
    bar.appendChild(btn);
  }
}

function renderBootstrapCardState(data) {
  if (!data) return;
  bootstrapPreviewState = data;
  if (Array.isArray(data.available_tags) && data.available_tags.length) {
    bootstrapAvailableTags = data.available_tags;
    for (const t of Array.from(bootstrapSelectedTags)) {
      if (t !== "global" && !bootstrapAvailableTags.includes(t)) {
        bootstrapSelectedTags.delete(t);
      }
    }
  }
  renderBootstrapTags();

  const count = Number(data.matched_count ?? data.included_count ?? 0);
  const bytes = Number(data.byte_size ?? data.bytes_len ?? 0);
  const kb = (bytes / 1024).toFixed(1);
  const pill = $("boot-stats-pill");
  pill.textContent = `${count} 条 · ${kb} KB${data.truncated ? " · 已裁剪" : ""}`;
  pill.className = "pill" + (data.byte_truncated ? " pill-warn" : "");

  const md = (data.text || data.bootstrap_markdown || "").trim();
  $("boot-preview-pre").textContent = md || "（暂无启动包内容）";
  $("boot-preview-summary").textContent = `展开启动包 Markdown 预览（${count} 条 · ${kb} KB）`;

  const wsVal = $("boot-ws-input").value.trim();
  $("btn-boot-write").disabled = !wsVal;
}

async function refreshBootstrapPreview() {
  const ws = ($("boot-ws-input") && $("boot-ws-input").value.trim()) || "";
  const brief = ($("boot-brief-input") && $("boot-brief-input").value.trim()) || "";
  try {
    const res = await callTool("app_bootstrap_preview", {
      tags: getSelectedBootstrapTags(),
      workspace: ws || undefined,
      project_brief: brief || undefined,
      max_items: 15,
    });
    if (res && res.structuredContent) {
      renderBootstrapCardState(res.structuredContent);
    }
  } catch (err) {
    showToast(err.message || "刷新启动包失败");
  }
}

function scheduleBootstrapPreview() {
  const wsVal = $("boot-ws-input").value.trim();
  $("btn-boot-write").disabled = !wsVal;
  if (bootstrapRefreshTimer) clearTimeout(bootstrapRefreshTimer);
  bootstrapRefreshTimer = setTimeout(() => {
    refreshBootstrapPreview();
  }, 260);
}

function buildWrappedBootstrapText() {
  const body = ((bootstrapPreviewState && (bootstrapPreviewState.text || bootstrapPreviewState.bootstrap_markdown)) || "").trim();
  if (!body) return "";
  const brief = ($("boot-brief-input") && $("boot-brief-input").value.trim()) || "";
  const parts = [
    "以下是本次新项目的本机环境指纹与历史避坑红线，请先确认并在后续开发中严格遵守：",
    "",
    body,
  ];
  if (brief) {
    parts.push("", `本次项目目标：${brief}`);
  }
  return parts.join("\n");
}

async function handleCopyBootstrapPack() {
  if (!bootstrapPreviewState) {
    await refreshBootstrapPreview();
  }
  const wrapped = buildWrappedBootstrapText();
  if (!wrapped) {
    showToast("暂无可复制的启动包内容");
    return;
  }

  let copied = await tryBrowserClipboard(wrapped);
  if (!copied) {
    try {
      const res = await callTool("copy_handoff", { text: wrapped });
      copied = !!(res && res.structuredContent && res.structuredContent.copied);
    } catch {}
  }
  if (!copied) {
    openCopyModal(wrapped);
    return;
  }

  const btn = $("btn-boot-copy");
  btn.textContent = "✓ 已复制";
  if (bootstrapCopyResetTimer) clearTimeout(bootstrapCopyResetTimer);
  bootstrapCopyResetTimer = setTimeout(() => {
    btn.textContent = "复制启动包（丢进新对话）";
  }, 2000);
  showToast(`已复制新项目启动包（~${estimateTokens(wrapped).toLocaleString()} tok），粘贴到新对话即可开工`);
}

async function handleWriteBootstrapFile() {
  const ws = $("boot-ws-input").value.trim();
  const brief = $("boot-brief-input").value.trim();
  if (!ws) {
    showToast("请先填写新项目目录路径");
    $("boot-ws-input").focus();
    return;
  }
  const btn = $("btn-boot-write");
  btn.disabled = true;
  try {
    const res = await callTool("app_bootstrap_write", {
      tags: getSelectedBootstrapTags(),
      workspace: ws,
      project_brief: brief || undefined,
      max_items: 15,
    });
    const sc = res && res.structuredContent;
    if (sc) {
      renderBootstrapCardState(sc);
      showToast(`已写入 ${sc.written_path || ".antigravity/bootstrap.md"}`);
    }
  } catch (err) {
    showToast(err.message || "写入 bootstrap.md 失败");
  } finally {
    btn.disabled = !$("boot-ws-input").value.trim();
  }
}

function parseTagInputString(raw) {
  const out = [];
  const seen = new Set();
  for (const part of String(raw || "").split(/[,，\s]+/)) {
    const t = part.trim().toLowerCase();
    if (t && !seen.has(t)) {
      seen.add(t);
      out.push(t);
    }
  }
  return out;
}

function renderPfmTagPresets() {
  const wrap = $("pfm-tag-presets");
  if (!wrap) return;
  wrap.innerHTML = "";
  const defaults = ["global", "antigravity-mcp", "mcp-app-ui", "llm-cache", "python-stdlib"];
  const all = Array.from(new Set([...defaults, ...(pitfallsModalTags || [])]));
  for (const tag of all) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pfm-preset-btn";
    btn.textContent = `+ ${tag}`;
    btn.addEventListener("click", () => {
      const cur = parseTagInputString($("pfm-tags-input").value);
      if (cur.includes(tag)) {
        const next = cur.filter((x) => x !== tag);
        $("pfm-tags-input").value = next.join(", ");
      } else {
        cur.push(tag);
        $("pfm-tags-input").value = cur.join(", ");
      }
    });
    wrap.appendChild(btn);
  }
}

function resetPfmForm() {
  $("pfm-edit-mode").value = "create";
  $("pfm-id-input").value = "";
  $("pfm-id-input").readOnly = false;
  $("pfm-sev-select").value = "high";
  $("pfm-tags-input").value = "";
  $("pfm-rule-input").value = "";
  $("pfm-why-input").value = "";
  $("pfm-source-input").value = "";
  $("btn-pfm-submit").textContent = "保存条目";
  renderPfmTagPresets();
}

function openPfmFormForEdit(item) {
  $("pfm-edit-mode").value = "edit";
  $("pfm-id-input").value = item.id || "";
  $("pfm-id-input").readOnly = true;
  $("pfm-sev-select").value = item.severity || "high";
  $("pfm-tags-input").value = (item.tags || []).join(", ");
  $("pfm-rule-input").value = item.rule || "";
  $("pfm-why-input").value = item.why || "";
  $("pfm-source-input").value = item.source_project || "";
  $("btn-pfm-submit").textContent = "更新条目";
  renderPfmTagPresets();
  $("pfm-form").classList.add("open");
  $("pfm-rule-input").focus();
}

function renderPitfallsModal(data) {
  if (data) {
    pitfallsModalItems = Array.isArray(data.items) ? data.items : [];
    pitfallsModalTags = Array.isArray(data.available_tags) ? data.available_tags : ["global"];
  }

  $("pfm-count-pill").textContent = `${pitfallsModalItems.length} 条`;

  const filterEl = $("pfm-tag-filter");
  const prevFilter = filterEl.value;
  filterEl.innerHTML = '<option value="">全部标签</option>';
  for (const t of pitfallsModalTags) {
    const opt = document.createElement("option");
    opt.value = t;
    opt.textContent = t;
    filterEl.appendChild(opt);
  }
  filterEl.value = pitfallsModalTags.includes(prevFilter) ? prevFilter : "";

  const activeFilter = filterEl.value;
  const shown = activeFilter
    ? pitfallsModalItems.filter((it) => (it.tags || []).includes(activeFilter))
    : pitfallsModalItems;

  const listEl = $("pfm-list");
  listEl.innerHTML = "";
  if (!shown.length) {
    listEl.innerHTML = `
      <div class="empty-state" style="padding:14px 10px;">
        <strong>暂无匹配踩坑条目</strong>
        <div>点击上方「+ 新增条目」记录一条可跨项目复用的经验铁律。</div>
      </div>
    `;
    renderPfmTagPresets();
    return;
  }

  for (const it of shown) {
    const sev = (it.severity || "normal").toLowerCase();
    const card = document.createElement("div");
    card.className = "env-card";

    const tagBadges = (it.tags || [])
      .map((t) => `<span class="pf-tag${t === "global" ? " pf-tag-global" : ""}">${escapeHtml(t)}</span>`)
      .join("");
    const isConfirmDel = pendingPfmDeleteId === it.id;

    card.innerHTML = `
      <div class="pf-head">
        <span class="sev-badge sev-${escapeHtml(sev)}">${escapeHtml(sev.toUpperCase())}</span>
        <span class="pf-id">${escapeHtml(it.id)}</span>
        ${tagBadges}
      </div>
      <div class="pf-rule">${escapeHtml(it.rule)}</div>
      ${it.why ? `<div class="pfm-why">根因：${escapeHtml(it.why)}</div>` : ""}
      <div class="pf-foot">
        <span>${it.source_project ? `来源 ${escapeHtml(it.source_project)} · ` : ""}${escapeHtml(it.added_at || "")}</span>
        <div class="pf-actions">
          <button class="btn btn-sm" data-pfm-act="edit" type="button">编辑</button>
          <button class="btn btn-sm btn-danger" data-pfm-act="delete" type="button">${isConfirmDel ? "确认删除?" : "删除"}</button>
        </div>
      </div>
    `;

    card.querySelector('[data-pfm-act="edit"]').addEventListener("click", () => {
      openPfmFormForEdit(it);
    });
    card.querySelector('[data-pfm-act="delete"]').addEventListener("click", () => {
      if (pendingPfmDeleteId === it.id) {
        pendingPfmDeleteId = null;
        handleDeleteGlobalPitfall(it.id);
      } else {
        pendingPfmDeleteId = it.id;
        renderPitfallsModal(null);
        setTimeout(() => {
          if (pendingPfmDeleteId === it.id) {
            pendingPfmDeleteId = null;
            if ($("pitfalls-modal").classList.contains("open")) {
              renderPitfallsModal(null);
            }
          }
        }, 4000);
      }
    });

    listEl.appendChild(card);
  }
  renderPfmTagPresets();
}

async function openPitfallsModal() {
  pendingPfmDeleteId = null;
  resetPfmForm();
  $("pfm-form").classList.remove("open");
  $("pitfalls-modal").classList.add("open");
  try {
    const res = await callTool("app_pitfalls_list", {});
    if (res && res.structuredContent) {
      renderPitfallsModal(res.structuredContent);
    }
  } catch (err) {
    showToast(err.message || "加载踩坑库失败");
  }
}

function closePitfallsModal() {
  pendingPfmDeleteId = null;
  $("pitfalls-modal").classList.remove("open");
}

async function handlePfmFormSubmit(e) {
  e.preventDefault();
  const pid = $("pfm-id-input").value.trim();
  const tags = parseTagInputString($("pfm-tags-input").value);
  const severity = $("pfm-sev-select").value;
  const rule = $("pfm-rule-input").value.trim();
  const why = $("pfm-why-input").value.trim();
  const sourceProject = $("pfm-source-input").value.trim();

  if (!pid) {
    showToast("请填写唯一 ID（英文短横线，如 urllib-timeout）");
    $("pfm-id-input").focus();
    return;
  }
  if (!tags.length) {
    showToast("请至少填写一个标签");
    $("pfm-tags-input").focus();
    return;
  }
  if (!rule) {
    showToast("请填写踩坑规则正文");
    $("pfm-rule-input").focus();
    return;
  }

  try {
    const res = await callTool("app_pitfalls_upsert", {
      id: pid,
      tags,
      severity,
      rule,
      why,
      source_project: sourceProject,
    });
    if (res && res.structuredContent) {
      renderPitfallsModal(res.structuredContent);
      resetPfmForm();
      $("pfm-form").classList.remove("open");
      showToast(res.structuredContent.notice || "踩坑条目已保存");
      refreshBootstrapPreview();
    }
  } catch (err) {
    showToast(err.message || "保存踩坑条目失败");
  }
}

async function handleDeleteGlobalPitfall(pid) {
  try {
    const res = await callTool("app_pitfalls_delete", { id: pid });
    if (res && res.structuredContent) {
      renderPitfallsModal(res.structuredContent);
      showToast(res.structuredContent.notice || "已删除踩坑条目");
      refreshBootstrapPreview();
    }
  } catch (err) {
    showToast(err.message || "删除踩坑条目失败");
  }
}

async function copyTextSafe(text, label = "交接包") {
  if (!text || !text.trim()) {
    showToast("暂无可复制内容");
    return;
  }
  try {
    const res = await callTool("copy_handoff", {
      workspace: (dashboard && dashboard.workspace_root) || "",
      text,
    });
    const sc = res && res.structuredContent;
    if (sc && sc.copied) {
      showToast(`已复制${label}（~${(sc.est_tokens || 0).toLocaleString()} tok），切新对话按 Ctrl+V 粘贴`);
      return;
    }
  } catch {}

  const ok = await tryBrowserClipboard(text);
  if (ok) {
    showToast(`已复制${label}（~${estimateTokens(text).toLocaleString()} tok），切新对话按 Ctrl+V 粘贴`);
  } else {
    openCopyModal(text);
  }
}

async function handleToggleAttachContext() {
  if (!canAttachContext) return;
  const btn = $("btn-attach-ctx");
  try {
    if (isMounted) {
      await app.updateModelContext({ content: [] });
      isMounted = false;
      btn.textContent = "挂载到下条消息";
      btn.className = "btn btn-primary";
      showToast("已取消挂载交接包上下文");
      return;
    }

    const md = getCurrentMarkdown();
    if (!md.trim()) {
      showToast("暂无可挂载的 HANDOFF.md 内容");
      return;
    }
    const est = estimateTokens(md);
    const roundNum = (dashboard && dashboard.current_round) || 0;
    const labelTitle = (dashboard && dashboard.workspace_name) || "DevHandoff";
    await app.updateModelContext({
      content: [
        {
          type: "text",
          text: md,
          _meta: {
            "com.google.antigravity/ui": {
              label: `${labelTitle} R${roundNum} (~${est.toLocaleString()} tok)`,
            },
          },
        },
      ],
    });
    isMounted = true;
    btn.textContent = "已挂载（点击取消）";
    btn.className = "btn btn-mounted";
    showToast(`已挂载到下条消息（~${est.toLocaleString()} tok），输入指令后手动发送`);
  } catch {
    showToast("当前视图不支持上下文挂载，请使用一键复制");
  }
}

function applyTheme(ctx) {
  if (!ctx) return;
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles && ctx.styles.variables) applyHostStyleVariables(ctx.styles.variables);
  const safeTop = (ctx.safeAreaInsets && Number(ctx.safeAreaInsets.top)) || 0;
  // In Antigravity global view, the host's top floating bar covers ~48px of the iframe top.
  const topInset = isGlobalSurface ? Math.max(52, safeTop) : safeTop;
  document.documentElement.style.setProperty("--host-top-inset", `${topInset}px`);
}

function exitToGallery() {
  if (activeView !== "gallery") {
    switchView("gallery");
    refreshGallery(true);
  }
}

function bindEvents() {
  // Gallery events
  $("gal-search").addEventListener("input", renderGallery);
  $("btn-gal-host-env").addEventListener("click", openHostEnvModal);
  $("btn-gal-refresh").addEventListener("click", () => refreshGallery(false));
  $("btn-gal-add-toggle").addEventListener("click", () => {
    const bar = $("gal-add-bar");
    bar.classList.toggle("open");
    if (bar.classList.contains("open")) $("gal-ws-input").focus();
  });
  $("btn-gal-ws-cancel").addEventListener("click", () => $("gal-add-bar").classList.remove("open"));
  $("btn-gal-ws-confirm").addEventListener("click", handleAddWorkspaceFromGallery);
  $("gal-ws-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") handleAddWorkspaceFromGallery();
  });

  // Detail header & footer exit events
  $("btn-detail-host-env").addEventListener("click", openHostEnvModal);
  $("btn-back-gallery").addEventListener("click", exitToGallery);
  $("btn-footer-exit").addEventListener("click", exitToGallery);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if ($("pitfalls-modal").classList.contains("open")) {
        closePitfallsModal();
      } else if ($("env-modal").classList.contains("open")) {
        closeHostEnvModal();
      } else if ($("copy-modal").classList.contains("open")) {
        $("copy-modal").classList.remove("open");
      } else if (activeView === "detail") {
        exitToGallery();
      }
    }
  });
  $("btn-refresh").addEventListener("click", () => {
    refreshDetail(true).then(() => showToast("已刷新探针与工作记忆"));
  });
  $("btn-open-dir").addEventListener("click", async () => {
    if (!dashboard || !dashboard.has_workspace) return;
    try {
      await callTool("open_handoff_folder", { workspace: dashboard.workspace_root });
      showToast("已在文件管理器打开目录");
    } catch (err) {
      showToast(err.message || "打开目录失败");
    }
  });

  // Tabs & Markdown preview/edit
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  $("btn-mode-preview").addEventListener("click", () => setViewMode("preview"));
  $("btn-mode-edit").addEventListener("click", () => setViewMode("edit"));
  $("btn-save-md").addEventListener("click", handleSaveHandoff);
  $("btn-rerender").addEventListener("click", handleRerender);
  $("btn-empty-rerender").addEventListener("click", handleRerender);

  $("md-editor").addEventListener("input", () => {
    const base = (dashboard && dashboard.handoff_markdown) || "";
    const cur = $("md-editor").value;
    setDirty(cur !== base);
    updateBudgetBar(cur);
    const hasMd = !!cur.trim();
    $("btn-copy-handoff").disabled = !hasMd;
    $("btn-attach-ctx").disabled = !hasMd;
  });
  $("md-editor").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      if (isDirty) handleSaveHandoff();
    }
  });

  // Pitfalls
  $("btn-toggle-add-pf").addEventListener("click", () => {
    $("pf-add-form").classList.toggle("open");
  });
  $("btn-pf-cancel").addEventListener("click", () => {
    $("pf-add-form").classList.remove("open");
  });
  $("pf-scope").addEventListener("change", () => {
    $("pf-files-wrap").style.display = $("pf-scope").value === "file" ? "flex" : "none";
  });
  $("pf-add-form").addEventListener("submit", handleAddPitfallSubmit);

  // Archives & Reset
  $("btn-arch-close").addEventListener("click", () => {
    openedArchive = { filename: "", content: "" };
    $("arch-viewer").classList.remove("open");
    if (dashboard) renderArchives(dashboard);
  });
  $("btn-arch-copy").addEventListener("click", () => {
    copyTextSafe(openedArchive.content, openedArchive.filename || "归档内容");
  });
  $("btn-reset-state").addEventListener("click", handleResetState);

  // Safe Load Footer
  $("btn-attach-ctx").addEventListener("click", handleToggleAttachContext);
  $("btn-copy-handoff").addEventListener("click", () => copyTextSafe(getCurrentMarkdown(), "HANDOFF.md"));

  // Copy modal
  $("btn-copy-modal-close").addEventListener("click", () => $("copy-modal").classList.remove("open"));
  $("btn-copy-modal-sel").addEventListener("click", () => {
    const ta = $("copy-modal-text");
    ta.focus();
    ta.select();
    try {
      document.execCommand("copy");
      showToast("已复制到剪贴板");
    } catch {
      showToast("已全选，请按 Ctrl+C 复制");
    }
  });

  // Host Env modal events
  $("btn-env-modal-close").addEventListener("click", closeHostEnvModal);
  $("env-modal").addEventListener("click", (e) => {
    if (e.target === $("env-modal")) closeHostEnvModal();
  });
  $("btn-env-detect").addEventListener("click", () => {
    handleMutateHostEnv({ action: "detect_init" });
  });
  $("btn-env-save-git-def").addEventListener("click", () => {
    handleMutateHostEnv({
      action: "set_git_default",
      name: $("env-git-def-name").value.trim(),
      email: $("env-git-def-email").value.trim(),
    });
  });
  $("chk-env-auto-detect").addEventListener("change", () => {
    handleMutateHostEnv({
      action: "toggle_auto_detect",
      auto_detect: $("chk-env-auto-detect").checked,
    });
  });
  $("btn-env-save-git-loc").addEventListener("click", () => {
    const name = $("env-git-loc-name").value.trim();
    const email = $("env-git-loc-email").value.trim();
    if (!name && !email) {
      showToast("请至少填写项目专用的 user.name 或 user.email");
      return;
    }
    handleMutateRepoGitIdentity({ action: "set", name, email });
  });
  $("btn-env-reset-git-loc").addEventListener("click", () => {
    handleMutateRepoGitIdentity({ action: "reset" });
  });
  $("btn-env-toggle-form").addEventListener("click", () => {
    const form = $("env-entry-form");
    if (form.classList.contains("open") && !$("env-edit-id").value) {
      form.classList.remove("open");
    } else {
      resetEnvEntryForm();
      form.classList.add("open");
      $("env-cat-input").focus();
    }
  });
  $("btn-env-form-cancel").addEventListener("click", () => {
    resetEnvEntryForm();
    $("env-entry-form").classList.remove("open");
  });
  $("env-scope-select").addEventListener("change", () => {
    const isCustom = $("env-scope-select").value === "custom";
    $("env-scope-custom").style.display = isCustom ? "block" : "none";
    if (isCustom) $("env-scope-custom").focus();
  });
  $("env-entry-form").addEventListener("submit", handleEnvEntryFormSubmit);

  // Bootstrap card & Global Pitfalls modal events
  $("btn-boot-manage-pf").addEventListener("click", openPitfallsModal);
  $("boot-ws-input").addEventListener("input", scheduleBootstrapPreview);
  $("boot-brief-input").addEventListener("input", scheduleBootstrapPreview);
  $("btn-boot-copy").addEventListener("click", handleCopyBootstrapPack);
  $("btn-boot-write").addEventListener("click", handleWriteBootstrapFile);

  $("btn-pfm-close").addEventListener("click", closePitfallsModal);
  $("pitfalls-modal").addEventListener("click", (e) => {
    if (e.target === $("pitfalls-modal")) closePitfallsModal();
  });
  $("pfm-tag-filter").addEventListener("change", () => renderPitfallsModal(null));
  $("btn-pfm-toggle-form").addEventListener("click", () => {
    const form = $("pfm-form");
    if (form.classList.contains("open") && $("pfm-edit-mode").value === "create") {
      form.classList.remove("open");
    } else {
      resetPfmForm();
      form.classList.add("open");
      $("pfm-id-input").focus();
    }
  });
  $("btn-pfm-cancel").addEventListener("click", () => {
    resetPfmForm();
    $("pfm-form").classList.remove("open");
  });
  $("pfm-form").addEventListener("submit", handlePfmFormSubmit);
}

// Register SDK handlers BEFORE connect()
app.ontoolinput = (input) => {
  // Re-clicking the sidebar "Dev Handoff" entrypoint calls open_dev_handoff({}) -> return to card gallery
  const args = (input && input.arguments) || {};
  if (!args.workspace && activeView === "detail") {
    switchView("gallery");
  }
};
app.ontoolresult = (result) => {
  const sc = result && result.structuredContent;
  if (!sc) return;
  if (Array.isArray(sc.packs)) {
    packs = sc.packs;
    renderGallery();
  }
  dashboard = sc;
  // Return to card gallery whenever the host re-triggers the entrypoint tool
  if (activeView === "detail") {
    switchView("gallery");
  }
};
app.onhostcontextchanged = (ctx) => {
  applyTheme(ctx);
};

async function init() {
  bindEvents();
  await app.connect();

  const caps = app.getHostCapabilities();
  canAttachContext = !!(caps && caps.updateModelContext);
  isGlobalSurface = !!(caps && !caps.message && !caps.updateModelContext);

  const ctx = app.getHostContext();
  applyTheme(ctx);

  $("btn-attach-ctx").style.display = canAttachContext ? "inline-flex" : "none";
  $("footer-note").textContent = canAttachContext
    ? "支持挂载为上下文 pill 或写入剪贴板，严禁自动发送。"
    : "全局视图：点击一键复制后切到新对话按 Ctrl+V 粘贴（严禁自动发送）。";

  if (!packs.length) {
    await refreshGallery(true);
  }
  await refreshBootstrapPreview();
}

init();
