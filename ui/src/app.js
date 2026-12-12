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
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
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
  $("btn-back-gallery").addEventListener("click", exitToGallery);
  $("btn-footer-exit").addEventListener("click", exitToGallery);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if ($("copy-modal").classList.contains("open")) {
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
}

init();
