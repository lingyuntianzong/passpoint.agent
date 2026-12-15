/* ============================================================================
   PassPoint.agent (及格点.agent) — Round 2 Co-Owned Autonomous Workspace
   - Persistent Subject Learning Projects & Multi-Conversation History
   - AI + User Shared Window Control (Non-Disruptive Pinning & Quiz Protection)
   - Persistent Quiz Drafts (SQLite + localStorage) & Honest Evidence Boundaries
   ============================================================================ */

(() => {
  const LS_PREFIX = "passpoint_v2_";
  const loadPref = (k, fallback) => {
    try {
      const raw = localStorage.getItem(LS_PREFIX + k);
      return raw === null ? fallback : JSON.parse(raw);
    } catch {
      return fallback;
    }
  };
  const savePref = (k, val) => {
    try { localStorage.setItem(LS_PREFIX + k, JSON.stringify(val)); } catch {}
  };

  const state = {
    session: null,
    projectScope: null, // null = Global Multi-Subject Scope; subject_id = Subject Project Scope
    messages: [],
    snapshot: null,
    modelConfig: null,

    workspaceOpen: loadPref("workspaceOpen", false),
    userToggledWorkspace: false,
    windowPinned: loadPref("windowPinned", false),
    activeWindow: loadPref("activeWindow", "plan"),
    activeSubjectId: null,
    activeNodeId: null,
    activeBatchId: null,
    planShowAllSubjects: true,

    viewingPlanVersion: null,
    viewingPlanData: null,
    draftAnswers: loadPref("draftAnswers", {}), // { [batchId]: { [questionId]: answer } }
    isStreaming: false,
    pendingAttachments: [],
    sourceFilter: "all",
    uploadTargetSubjectId: null,
    activeMemoryFile: "USER.md",
    editingMemory: false,
    consentAccepted: true,
  };

  const draftTimers = {};
  const $ = (id) => document.getElementById(id);

  const WIN_LABELS = {
    plan: "学习计划",
    knowledge_map: "知识地图",
    research: "资料题库",
    practice: "练习测评",
    archive: "学情与记忆",
  };

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(msg, ms = 3400) {
    const el = $("toast");
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => { el.hidden = true; }, ms);
  }

  function showWindowBanner(msg, jumpWindow = null, jumpMeta = null) {
    const el = $("window-banner");
    if (!msg) {
      el.hidden = true;
      return;
    }
    el.innerHTML = `
      <span>✨ ${esc(msg)}</span>
      <div style="display:flex;gap:6px;align-items:center;">
        ${jumpWindow ? `<button class="btn btn--sm btn--primary" id="btn-jump-banner">查看「${WIN_LABELS[jumpWindow] || jumpWindow}」→</button>` : ""}
        <button class="btn btn--sm btn--ghost" id="btn-close-banner">知道了</button>
      </div>`;
    el.hidden = false;
    $("btn-close-banner")?.addEventListener("click", () => { el.hidden = true; });
    if (jumpWindow) {
      $("btn-jump-banner")?.addEventListener("click", () => {
        openWorkspaceWindow(jumpWindow, jumpMeta || {});
        el.hidden = true;
      });
    }
  }

  // ---------- Safe Markdown Renderer ----------
  function renderMarkdown(md) {
    if (!md) return "";
    let text = String(md).replace(/\r\n/g, "\n");
    const codeBlocks = [];
    text = text.replace(/```([\w-]*)\n([\s\S]*?)```/g, (_, _lang, code) => {
      const idx = codeBlocks.length;
      codeBlocks.push(`<pre><code>${esc(code.trimEnd())}</code></pre>`);
      return `@@CODEBLOCK_${idx}@@`;
    });

    const lines = text.split("\n");
    const out = [];
    let inUl = false;
    let inOl = false;
    let inTable = false;

    const closeLists = () => {
      if (inUl) { out.push("</ul>"); inUl = false; }
      if (inOl) { out.push("</ol>"); inOl = false; }
    };
    const closeTable = () => {
      if (inTable) { out.push("</tbody></table>"); inTable = false; }
    };

    const inline = (s) => {
      let r = esc(s);
      r = r.replace(/`([^`]+)`/g, "<code>$1</code>");
      r = r.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      r = r.replace(/\*([^*]+)\*/g, "<em>$1</em>");
      r = r.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
      return r;
    };

    for (let i = 0; i < lines.length; i++) {
      const trimmed = lines[i].trim();
      if (!trimmed) { closeLists(); closeTable(); continue; }
      if (/^@@CODEBLOCK_(\d+)@@$/.test(trimmed)) { closeLists(); closeTable(); out.push(trimmed); continue; }

      if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
        const cells = trimmed.slice(1, -1).split("|").map((c) => c.trim());
        const nextLine = (lines[i + 1] || "").trim();
        if (!inTable && /^\|?[\s:-]+\|/.test(nextLine)) {
          closeLists();
          out.push("<table><thead><tr>" + cells.map((c) => `<th>${inline(c)}</th>`).join("") + "</tr></thead><tbody>");
          inTable = true;
          i++;
          continue;
        }
        if (inTable) {
          out.push("<tr>" + cells.map((c) => `<td>${inline(c)}</td>`).join("") + "</tr>");
          continue;
        }
      } else {
        closeTable();
      }

      const hMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
      if (hMatch) { closeLists(); out.push(`<h${hMatch[1].length}>${inline(hMatch[2])}</h${hMatch[1].length}>`); continue; }
      if (trimmed.startsWith("> ")) { closeLists(); out.push(`<blockquote>${inline(trimmed.slice(2))}</blockquote>`); continue; }
      const ulMatch = trimmed.match(/^[-*•]\s+(.+)$/);
      if (ulMatch) {
        if (inOl) { out.push("</ol>"); inOl = false; }
        if (!inUl) { out.push("<ul>"); inUl = true; }
        out.push(`<li>${inline(ulMatch[1])}</li>`);
        continue;
      }
      const olMatch = trimmed.match(/^\d+[.、]\s+(.+)$/);
      if (olMatch) {
        if (inUl) { out.push("</ul>"); inUl = false; }
        if (!inOl) { out.push("<ol>"); inOl = true; }
        out.push(`<li>${inline(olMatch[1])}</li>`);
        continue;
      }
      closeLists();
      out.push(`<p>${inline(trimmed)}</p>`);
    }
    closeLists();
    closeTable();

    let html = out.join("\n");
    codeBlocks.forEach((blk, idx) => { html = html.replace(`@@CODEBLOCK_${idx}@@`, blk); });
    return html;
  }

  // ---------- API Helper ----------
  const BASE_PREFIX = window.location.pathname.replace(/\/index\.html$/, "").replace(/\/+$/, "");

  function appUrl(path) {
    if (!path || /^https?:\/\//i.test(path)) return path;
    return path.startsWith("/") ? `${BASE_PREFIX}${path}` : `${BASE_PREFIX}/${path}`;
  }

  async function api(path, options = {}) {
    let resp;
    try {
      resp = await fetch(appUrl(path), {
        headers: { "Content-Type": "application/json", ...(options.headers || {}) },
        ...options,
      });
    } catch {
      throw new Error(`无法连接到服务（${window.location.origin}），请检查网络连接或确认服务正在运行`);
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.detail || data.error || data.message || `HTTP ${resp.status}`);
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  // ---------- Co-Ownership Workspace Logic ----------
  function hasAnyArtifacts(snap = state.snapshot) {
    if (!snap) return false;
    return (
      (snap.subjects && snap.subjects.length > 0) ||
      (snap.sources && snap.sources.length > 0) ||
      (snap.assessments && snap.assessments.length > 0) ||
      (snap.plan && snap.plan.tasks && snap.plan.tasks.length > 0)
    );
  }

  function isUserMidQuiz() {
    if (!state.workspaceOpen || state.activeWindow !== "practice" || !state.activeBatchId) return false;
    const batch = (state.snapshot?.assessments || []).find((b) => b.id === state.activeBatchId);
    if (!batch || batch.status === "completed") return false;
    const drafts = state.draftAnswers[batch.id] || {};
    return Object.values(drafts).some((v) => String(v || "").trim().length > 0);
  }

  function setWorkspaceOpen(open, { byUser = false } = {}) {
    state.workspaceOpen = Boolean(open);
    if (byUser) state.userToggledWorkspace = true;
    savePref("workspaceOpen", state.workspaceOpen);
    document.body.classList.toggle("workspace-open", state.workspaceOpen);
    document.body.classList.toggle("workspace-closed", !state.workspaceOpen);
    $("workspace-toggle-label").textContent = state.workspaceOpen ? "收起工作台" : "展开工作台";
  }

  function openWorkspaceWindow(win, { subjectId = null, nodeId = null, batchId = null } = {}) {
    if (subjectId) state.activeSubjectId = subjectId;
    if (nodeId) state.activeNodeId = nodeId;
    if (batchId) state.activeBatchId = batchId;
    state.activeWindow = win;
    savePref("activeWindow", win);
    setWorkspaceOpen(true, { byUser: true });
    renderDockAndSidebarModules();
    renderActiveWindow();
    if (state.session?.id) {
      api(`/api/sessions/${state.session.id}/view`, {
        method: "POST",
        body: JSON.stringify({
          active_window: state.activeWindow,
          active_subject_id: state.activeSubjectId,
          active_node_id: state.activeNodeId,
          active_batch_id: state.activeBatchId,
        }),
      }).catch(() => {});
    }
  }

  function syncDraftsFromSnapshot(snapshot) {
    const validIds = new Set();
    (snapshot?.assessments || []).forEach((b) => {
      validIds.add(b.id);
      if (b.status === "open") {
        const serverDraft = b.draft_answers || {};
        const localDraft = state.draftAnswers[b.id] || {};
        // Merge: local unsent edits take precedence over server draft, server restores across reloads
        state.draftAnswers[b.id] = { ...serverDraft, ...localDraft };
      } else {
        delete state.draftAnswers[b.id];
      }
    });
    // Clean up deleted/stale batch drafts
    Object.keys(state.draftAnswers).forEach((bid) => {
      if (!validIds.has(bid)) delete state.draftAnswers[bid];
    });
    savePref("draftAnswers", state.draftAnswers);
  }

  function saveDraftAnswer(batchId, questionId, value) {
    state.draftAnswers[batchId] = state.draftAnswers[batchId] || {};
    state.draftAnswers[batchId][questionId] = value;
    savePref("draftAnswers", state.draftAnswers);

    clearTimeout(draftTimers[batchId]);
    draftTimers[batchId] = setTimeout(() => {
      api(`/api/assessments/${batchId}/draft`, {
        method: "POST",
        body: JSON.stringify({ answers: state.draftAnswers[batchId] || {} }),
      }).catch((err) => {
        if (err.data?.snapshot) applySnapshot(err.data.snapshot);
      });
    }, 350);
  }

  function isUserEditingWorkspaceInput() {
    if (state.editingMemory) return true;
    const active = document.activeElement;
    const body = $("window-body");
    if (!active || !body || !body.contains(active)) return false;
    return active.tagName === "TEXTAREA" || active.tagName === "INPUT" || active.isContentEditable;
  }

  function applySnapshot(snapshot, uiDirective = null, { fromAI = false } = {}) {
    state.snapshot = snapshot;
    if (snapshot?.session) {
      state.session = snapshot.session;
      savePref("lastSessionId", snapshot.session.id);
    }
    syncDraftsFromSnapshot(snapshot);

    const subjects = snapshot?.subjects || [];
    const assessments = snapshot?.assessments || [];
    const midQuiz = isUserMidQuiz();
    const editingInWorkspace = fromAI && isUserEditingWorkspaceInput();
    const targetWin = uiDirective?.window && uiDirective.window !== "welcome" ? uiDirective.window : null;
    const quizProtected = midQuiz && (
      (targetWin && targetWin !== "practice") ||
      (uiDirective?.batch_id && uiDirective.batch_id !== state.activeBatchId)
    );
    const aiProtected = fromAI && (state.windowPinned || quizProtected || editingInWorkspace);

    // Reconcile projectScope if a subject was deleted
    if (state.projectScope && !subjects.some((s) => s.id === state.projectScope)) {
      state.projectScope = null;
    }

    // Reconcile activeSubjectId (never yank user when window is protected)
    if (!aiProtected && uiDirective?.subject_id && subjects.some((s) => s.id === uiDirective.subject_id)) {
      state.activeSubjectId = uiDirective.subject_id;
    } else if (state.projectScope) {
      state.activeSubjectId = state.projectScope;
    } else if (!state.activeSubjectId || !subjects.some((s) => s.id === state.activeSubjectId)) {
      state.activeSubjectId = snapshot?.session?.active_subject_id || subjects[0]?.id || null;
    }

    // Reconcile activeBatchId (never yank mid-quiz user to another batch; still clean stale IDs)
    if (!aiProtected && uiDirective?.batch_id && assessments.some((b) => b.id === uiDirective.batch_id)) {
      state.activeBatchId = uiDirective.batch_id;
    } else if (!state.activeBatchId || !assessments.some((b) => b.id === state.activeBatchId)) {
      const scopedBatches = state.projectScope
        ? assessments.filter((b) => b.subject_id === state.projectScope)
        : assessments;
      state.activeBatchId = scopedBatches[0]?.id || assessments[0]?.id || null;
    }

    if (!aiProtected && uiDirective?.node_id) {
      state.activeNodeId = uiDirective.node_id;
    }

    // Handle AI window directive respectfully (Co-ownership: never yank user away from active quiz, editing, or pinned window!)
    if (fromAI && targetWin) {
      pulseDockTab(targetWin);
      if (aiProtected) {
        showWindowBanner(
          `AI 已更新「${WIN_LABELS[targetWin] || targetWin}」（当前窗口已保护，未打断你的操作）`,
          targetWin,
          { subjectId: uiDirective.subject_id, nodeId: uiDirective.node_id, batchId: uiDirective.batch_id }
        );
      } else {
        state.activeWindow = targetWin;
        savePref("activeWindow", targetWin);
        setWorkspaceOpen(true);
        showWindowBanner(`AI 刚刚实时更新并聚焦了「${WIN_LABELS[targetWin] || targetWin}」`);
      }
    } else if (!state.userToggledWorkspace && hasAnyArtifacts(snapshot) && !state.workspaceOpen) {
      setWorkspaceOpen(true);
    }

    state.viewingPlanVersion = null;
    state.viewingPlanData = null;

    renderTopbar();
    renderSidebar();
    renderDockAndSidebarModules();
    // Do not wipe live typing/IME/memory-editor DOM while user is focused inside workspace inputs
    if (state.workspaceOpen && !editingInWorkspace && !(fromAI && midQuiz && state.activeWindow === "practice")) {
      renderActiveWindow();
    }
  }

  function pulseDockTab(win) {
    document.querySelectorAll(".dock-tab").forEach((btn) => {
      btn.classList.toggle("pulse", btn.dataset.window === win);
    });
    setTimeout(() => {
      document.querySelectorAll(".dock-tab.pulse").forEach((b) => b.classList.remove("pulse"));
    }, 4500);
  }

  // ---------- Render Topbar, Left Project Sidebar & Dock ----------
  function renderTopbar() {
    const subjects = state.snapshot?.subjects || [];
    const proj = state.projectScope ? subjects.find((s) => s.id === state.projectScope) : null;
    $("active-scope-pill").textContent = proj
      ? `学科项目 · ${proj.name}（${proj.days_left >= 0 ? `剩 ${proj.days_left} 天` : "已过"}）`
      : `全局多科统筹${subjects.length ? ` · ${subjects.length} 门科目` : ""}`;

    $("chat-header-title").textContent = state.session?.title || "新的备考对话";

    const cfg = state.modelConfig;
    const dot = $("model-status-dot");
    const txt = $("model-status-text");
    if (cfg?.configured) {
      dot.className = "status-dot ok";
      txt.textContent = cfg.model;
    } else {
      dot.className = "status-dot err";
      txt.textContent = "未配置 Key";
    }

    const pinBtn = $("btn-pin-window");
    pinBtn.classList.toggle("pinned", state.windowPinned);
    pinBtn.textContent = state.windowPinned ? "🔒 已锁定窗口" : "🔓 跟随 AI";
  }

  function renderSidebar() {
    const snap = state.snapshot;
    if (!snap) return;
    const subjects = snap.subjects || [];
    const sessions = snap.sessions || [];

    // Global scope button
    const globalBtn = $("btn-scope-global");
    globalBtn.classList.toggle("active", state.projectScope === null);
    $("global-scope-meta").textContent = subjects.length
      ? `统筹 ${subjects.length} 门科目 · 每日 ${snap.learner.default_daily_minutes} 分钟`
      : "一次性输入全部科目与资料";

    // Subject Learning Projects list
    const projList = $("sb-project-list");
    if (!subjects.length) {
      projList.innerHTML = `<div style="font-size:12px;color:var(--ink-400);padding:6px 8px;">暂无学科项目。直接告诉 AI 你的考试科目即可自动建立。</div>`;
    } else {
      projList.innerHTML = subjects
        .map((s) => {
          const total = Math.max(1, s.node_count);
          const pct = Math.round(((s.stats.mastered + s.stats.learning * 0.5) / total) * 100);
          const active = state.projectScope === s.id;
          return `
          <div class="sb-project-item ${active ? "active" : ""}" data-select-project="${esc(s.id)}">
            <div class="sb-project-top">
              <div class="sb-project-name">
                <span class="sb-project-dot" style="background:${esc(s.color_token)}"></span>
                <span class="txt">${esc(s.name)}</span>
              </div>
              <div class="sb-project-actions">
                <button class="sb-icon-tiny" data-new-proj-chat="${esc(s.id)}" title="在该学科下开启新对话">+</button>
                <button class="sb-icon-tiny" data-del-proj="${esc(s.id)}" title="删除该学科项目">✕</button>
              </div>
            </div>
            <div class="sb-project-meta">
              <span>${s.exam_date} · 剩 ${s.days_left} 天</span>
              <span>${s.open_assessment_count > 0 ? `待交卷 ${s.open_assessment_count}` : `${s.node_count} 模块`}</span>
            </div>
            <div class="progress-bar" style="height:4px;">
              <div class="progress-bar__fill" style="width:${pct}%;background:${esc(s.color_token)}"></div>
            </div>
          </div>`;
        })
        .join("");

      projList.querySelectorAll("[data-select-project]").forEach((el) => {
        el.onclick = (e) => {
          if (e.target.closest("button")) return;
          switchToScope(el.dataset.selectProject);
        };
      });
      projList.querySelectorAll("[data-new-proj-chat]").forEach((btn) => {
        btn.onclick = (e) => {
          e.stopPropagation();
          createNewConversation(btn.dataset.newProjChat);
        };
      });
      projList.querySelectorAll("[data-del-proj]").forEach((btn) => {
        btn.onclick = async (e) => {
          e.stopPropagation();
          const sid = btn.dataset.delProj;
          const subj = subjects.find((x) => x.id === sid);
          if (!confirm(`确定删除学科项目《${subj?.name || ""}》及其知识地图与测评记录吗？`)) return;
          const res = await api(`/api/subjects/${sid}?session_id=${encodeURIComponent(state.session?.id || "")}`, { method: "DELETE" });
          if (state.projectScope === sid) state.projectScope = null;
          applySnapshot(res.snapshot);
          showToast(`已移除学科项目《${subj?.name || ""}》`);
        };
      });
    }

    // Conversations in Current Scope
    const proj = state.projectScope ? subjects.find((s) => s.id === state.projectScope) : null;
    $("sb-chats-heading").textContent = proj ? `《${proj.name}》项目对话` : "全局多科对话";
    const scopedSessions = sessions.filter((s) =>
      state.projectScope ? s.project_subject_id === state.projectScope : !s.project_subject_id
    );

    const chatList = $("sb-chat-list");
    if (!scopedSessions.length) {
      chatList.innerHTML = `<div style="font-size:12px;color:var(--ink-400);padding:6px 8px;">暂无历史对话，点击上方 + 新对话 开始。</div>`;
    } else {
      chatList.innerHTML = scopedSessions
        .map(
          (s) => `
        <div class="sb-chat-item ${s.id === state.session?.id ? "active" : ""}" data-load-chat="${esc(s.id)}">
          <span class="sb-chat-title" title="${esc(s.title)}">${esc(s.title)}</span>
          <button class="sb-chat-del" data-del-chat="${esc(s.id)}" title="删除对话（保留学科知识地图与计划）">✕</button>
        </div>`
        )
        .join("");

      chatList.querySelectorAll("[data-load-chat]").forEach((el) => {
        el.onclick = (e) => {
          if (e.target.closest("button")) return;
          loadSession(el.dataset.loadChat);
        };
      });
      chatList.querySelectorAll("[data-del-chat]").forEach((btn) => {
        btn.onclick = async (e) => {
          e.stopPropagation();
          const id = btn.dataset.delChat;
          if (!confirm("仅删除这段对话记录？所有学科档案、知识地图、计划与测评均会保留。")) return;
          const res = await api(`/api/sessions/${id}`, { method: "DELETE" });
          state.session = res.session;
          state.messages = res.messages || [];
          state.projectScope = res.session.project_subject_id || null;
          applySnapshot(res.snapshot);
          renderChatMessages();
          showToast("已删除对话记录，学习成果完好保留");
        };
      });
    }
  }

  function renderDockAndSidebarModules() {
    const s = state.snapshot;
    const planCnt = s?.plan?.tasks?.length ?? 0;
    const mapCnt = s?.knowledge_nodes?.length ?? 0;
    const resCnt = s?.sources?.length ?? 0;
    const pracCnt = s?.assessments?.length ?? 0;
    const archCnt = s?.subjects?.length ?? 0;

    $("badge-plan").textContent = planCnt;
    $("badge-map").textContent = mapCnt;
    $("badge-research").textContent = resCnt;
    $("badge-practice").textContent = pracCnt;
    $("badge-archive").textContent = archCnt;

    $("sb-cnt-plan").textContent = planCnt;
    $("sb-cnt-map").textContent = mapCnt;
    $("sb-cnt-research").textContent = resCnt;
    $("sb-cnt-practice").textContent = pracCnt;

    document.querySelectorAll(".dock-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.window === state.activeWindow);
    });
    document.querySelectorAll(".sb-mod-btn").forEach((btn) => {
      btn.classList.toggle("active", state.workspaceOpen && btn.dataset.openWindow === state.activeWindow);
    });
  }

  // ---------- Scope & Session Switching ----------
  async function switchToScope(subjectId) {
    state.projectScope = subjectId || null;
    if (subjectId) {
      state.activeSubjectId = subjectId;
      state.sourceFilter = subjectId;
      state.planShowAllSubjects = false;
    } else {
      state.sourceFilter = "all";
      state.planShowAllSubjects = true;
    }

    // Load latest session belonging to this scope, or create one cleanly
    const sessions = state.snapshot?.sessions || [];
    const match = sessions.find((s) =>
      subjectId ? s.project_subject_id === subjectId : !s.project_subject_id
    );
    if (match) {
      await loadSession(match.id);
    } else {
      await createNewConversation(subjectId);
    }
  }

  async function loadSession(sessionId) {
    const data = await api(`/api/bootstrap?session_id=${encodeURIComponent(sessionId)}`);
    state.session = data.session;
    if (data.session?.id) savePref("lastSessionId", data.session.id);
    state.messages = data.messages || [];
    state.modelConfig = data.model_config;
    state.projectScope = data.session?.project_subject_id || null;
    if (state.projectScope) state.activeSubjectId = state.projectScope;
    applySnapshot(data.snapshot);
    renderChatMessages();
  }

  async function createNewConversation(projectSubjectId = state.projectScope) {
    const subj = projectSubjectId
      ? (state.snapshot?.subjects || []).find((s) => s.id === projectSubjectId)
      : null;
    const title = subj ? `${subj.name} · 新对话` : "全局多科统筹";
    const res = await api("/api/sessions", {
      method: "POST",
      body: JSON.stringify({
        title,
        project_subject_id: projectSubjectId || null,
        reset_workspace: false,
      }),
    });
    state.session = res.session;
    if (res.session?.id) savePref("lastSessionId", res.session.id);
    state.messages = [];
    state.projectScope = projectSubjectId || null;
    applySnapshot(res.snapshot);
    renderChatMessages();
    $("chat-input").focus();
  }

  // ---------- Chat Rendering ----------
  function renderWelcomeHero() {
    const subjects = state.snapshot?.subjects || [];
    const proj = state.projectScope ? subjects.find((s) => s.id === state.projectScope) : null;

    if (proj) {
      return `
      <div class="welcome-hero">
        <div class="welcome-hero__eyebrow">学科学习项目 · 共享知识地图与长期学情</div>
        <h1>《${esc(proj.name)}》专项学习空间</h1>
        <p>考试日期 ${esc(proj.exam_date)}（剩 ${proj.days_left} 天）· 目标：${proj.target_goal === "pass" ? "稳过及格线" : "高分冲刺"} · 本项目内所有对话共享同一套知识地图、题库与掌握进度。</p>
        <div class="welcome-card">
          <div class="prompt-starters">
            <button type="button" class="starter-btn" data-starter="请结合《${esc(proj.name)}》目前的知识地图和掌握状态，告诉我今天最该先攻克哪一章，并给我一份零基础精讲。">
              <span>“结合当前知识地图，告诉我今天最该先攻克哪一章，并写一份零基础精讲。”</span>
              <span class="starter-btn__arrow">发送 →</span>
            </button>
            <button type="button" class="starter-btn" data-starter="请为《${esc(proj.name)}》生成一套 5 道覆盖核心及格考点的独立诊断测验，让我直接在右侧作答。">
              <span>“出一套 5 道覆盖核心及格考点的独立诊断测验，我直接在线作答。”</span>
              <span class="starter-btn__arrow">发送 →</span>
            </button>
          </div>
        </div>
      </div>`;
    }

    return `
      <div class="welcome-hero">
        <div class="welcome-hero__eyebrow">AI 与用户共治 · 长期学科项目 · 真实联网与测评闭环</div>
        <h1>你好，我是及格点.agent</h1>
        <p>直接用自然语言告诉我你近期所有的考试科目、考试时间、基础和每天可用时间，也可以直接上传本校大纲或题库。我会自动建立学科项目、归类资料并持续管理你的整个备考周期。</p>
        <div class="welcome-card">
          <div class="welcome-card__lead"><strong>直接说你的真实情况即可开始：</strong></div>
          <div class="welcome-guide-grid">
            <div class="guide-pill"><strong>多科并行</strong>自动拆分独立学科项目</div>
            <div class="guide-pill"><strong>本校资料</strong>上传即自动归类校准</div>
            <div class="guide-pill"><strong>实测闭环</strong>做题判分驱动计划重排</div>
            <div class="guide-pill"><strong>随时接管</strong>左侧随时打开任意模块</div>
          </div>
          <div class="prompt-starters">
            <button type="button" class="starter-btn" data-starter="我一月五号考机械原理，一月八号考材料力学，现在基本上是零基础，每天大概有两个小时的学习时间，我只希望这两门课不要挂科。">
              <span>“我一月五号考机械原理，一月八号考材料力学，现在基本上是零基础，每天大概有两个小时的学习时间，我只希望这两门课不要挂科。”</span>
              <span class="starter-btn__arrow">发送 →</span>
            </button>
            <button type="button" class="starter-btn" data-starter="我两周后考概率论与数理统计，几乎零基础，每天晚上有90分钟，目标稳过及格线，请帮我建档、梳理知识地图并出入门摸底题。">
              <span>“我两周后考概率论与数理统计，几乎零基础，每天晚上有90分钟，目标稳过及格线，帮我建档、建图并出摸底题。”</span>
              <span class="starter-btn__arrow">发送 →</span>
            </button>
          </div>
        </div>
      </div>`;
  }

  function renderActionTimelineHtml(actions, collapsed = true) {
    if (!actions || !actions.length) return "";
    const okCount = actions.filter((a) => a.ok !== false).length;
    return `
      <div class="action-timeline ${collapsed ? "collapsed" : ""}">
        <div class="action-timeline__head" data-toggle-timeline>
          <span>⚡ 智能体自主执行了 ${actions.length} 项系统操作（成功 ${okCount} 项）</span>
          <span>${collapsed ? "展开详情 ▾" : "收起 ▴"}</span>
        </div>
        <div class="action-timeline__list">
          ${actions
            .map(
              (a) => `
            <div class="action-row">
              <span class="action-row__icon ${a.running ? "running" : a.ok ? "ok" : "fail"}">${a.running ? "◌" : a.ok ? "✓" : "!"}</span>
              <div>
                <span class="action-row__label">${esc(a.label)}</span>
                <span class="action-row__summary">${esc(a.summary || a.detail || "")}</span>
              </div>
            </div>`
            )
            .join("")}
        </div>
      </div>`;
  }

  function renderChatMessages() {
    const container = $("chat-messages");
    if (!state.messages.length) {
      container.innerHTML = renderWelcomeHero();
      container.querySelectorAll("[data-starter]").forEach((btn) => {
        btn.addEventListener("click", () => sendMessage(btn.dataset.starter));
      });
      return;
    }

    container.innerHTML = state.messages
      .map((m) => {
        if (m.role === "user") {
          return `<div class="msg msg--user"><div class="msg__bubble">${esc(m.content).replace(/\n/g, "<br>")}</div></div>`;
        }
        return `
          <div class="msg msg--assistant">
            ${renderActionTimelineHtml(m.action_log, true)}
            <div class="msg__bubble md">${renderMarkdown(m.content)}</div>
          </div>`;
      })
      .join("");
    bindTimelineToggles(container);
    scrollChatBottom();
  }

  function bindTimelineToggles(root) {
    root.querySelectorAll("[data-toggle-timeline]").forEach((head) => {
      head.onclick = () => {
        const box = head.closest(".action-timeline");
        box.classList.toggle("collapsed");
        const ind = head.querySelector("span:last-child");
        if (ind) ind.textContent = box.classList.contains("collapsed") ? "展开详情 ▾" : "收起 ▴";
      };
    });
  }

  function scrollChatBottom() {
    const sc = $("chat-scroll");
    sc.scrollTop = sc.scrollHeight;
  }

  // ---------- Streaming Chat Engine ----------
  async function sendMessage(rawText) {
    const text = (rawText || "").trim();
    if (!text || state.isStreaming) return;

    state.isStreaming = true;
    $("btn-send").disabled = true;
    $("chat-input").value = "";
    autoResizeInput();

    let finalPrompt = text;
    if (state.pendingAttachments.length) {
      const names = state.pendingAttachments.map((a) => `《${a.title}》`).join("、");
      finalPrompt = `${text}\n\n（我已上传本地资料：${names}，内容已存入资料库，请结合分析并归类到对应学科项目）`;
      state.pendingAttachments = [];
      renderUploadChips();
    }

    if (!state.messages.length) {
      $("chat-messages").innerHTML = "";
    }

    state.messages.push({ role: "user", content: finalPrompt });
    const userEl = document.createElement("div");
    userEl.className = "msg msg--user";
    userEl.innerHTML = `<div class="msg__bubble">${esc(finalPrompt).replace(/\n/g, "<br>")}</div>`;
    $("chat-messages").appendChild(userEl);

    const assistantWrap = document.createElement("div");
    assistantWrap.className = "msg msg--assistant";
    const timelineHost = document.createElement("div");
    timelineHost.style.width = "100%";
    const bubbleEl = document.createElement("div");
    bubbleEl.className = "msg__bubble md";
    bubbleEl.innerHTML = `<span style="color:var(--ink-400)">正在启动自主分析与系统调用…</span>`;
    assistantWrap.appendChild(timelineHost);
    assistantWrap.appendChild(bubbleEl);
    $("chat-messages").appendChild(assistantWrap);
    scrollChatBottom();

    const liveStatus = $("live-status");
    const liveStatusText = $("live-status-text");
    liveStatus.hidden = false;
    liveStatusText.textContent = "正在连接智能体…";

    const liveActions = [];
    let streamedMarkdown = "";

    const refreshLiveTimeline = () => {
      if (!liveActions.length) return;
      timelineHost.innerHTML = renderActionTimelineHtml(liveActions, false);
      bindTimelineToggles(timelineHost);
      scrollChatBottom();
    };

    try {
      const resp = await fetch(appUrl("/api/chat/stream"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_id: state.session?.id || "",
          message: finalPrompt,
        }),
      });
      if (!resp.ok || !resp.body) {
        throw new Error(`服务端流式响应失败 (HTTP ${resp.status})`);
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split("\n\n");
        buffer = parts.pop() || "";

        for (const chunk of parts) {
          const line = chunk.trim();
          if (!line.startsWith("data:")) continue;
          let ev;
          try { ev = JSON.parse(line.slice(5).trim()); } catch { continue; }

          if (ev.type === "status") {
            liveStatusText.textContent = ev.text || "处理中…";
          } else if (ev.type === "tool_start") {
            liveActions.push({
              id: ev.id, tool: ev.tool, label: ev.label, detail: ev.detail,
              summary: ev.detail ? `正在执行：${ev.detail}` : "正在执行…",
              running: true, ok: true,
            });
            refreshLiveTimeline();
          } else if (ev.type === "tool_done") {
            const idx = liveActions.findIndex((a) => a.id === ev.id);
            const updated = {
              id: ev.id, tool: ev.tool, label: ev.label, detail: ev.detail,
              summary: ev.summary, running: false, ok: ev.ok,
            };
            if (idx >= 0) liveActions[idx] = updated;
            else liveActions.push(updated);
            refreshLiveTimeline();
          } else if (ev.type === "workspace_update") {
            applySnapshot(ev.snapshot, ev.ui, { fromAI: true });
          } else if (ev.type === "token") {
            streamedMarkdown += ev.text || "";
            bubbleEl.innerHTML = renderMarkdown(streamedMarkdown);
            scrollChatBottom();
          } else if (ev.type === "error") {
            showToast(ev.message || "执行出错", 5000);
            streamedMarkdown += `\n\n> ⚠️ ${ev.message}`;
            bubbleEl.innerHTML = renderMarkdown(streamedMarkdown);
          } else if (ev.type === "done") {
            if (ev.message) {
              state.messages.push(ev.message);
              bubbleEl.innerHTML = renderMarkdown(ev.message.content);
              if (ev.message.action_log?.length) {
                timelineHost.innerHTML = renderActionTimelineHtml(ev.message.action_log, true);
                bindTimelineToggles(timelineHost);
              }
            }
            if (ev.snapshot) {
              applySnapshot(ev.snapshot, ev.ui, { fromAI: Boolean(ev.ui) });
            }
          }
        }
      }
    } catch (err) {
      const msg = err?.message === "Failed to fetch"
        ? "无法连接到本地后端服务，请确认当前页面地址为正在运行的 http://127.0.0.1:8765"
        : err.message;
      bubbleEl.innerHTML = renderMarkdown(`> ⚠️ 连接或执行中断：${msg}`);
      showToast(msg, 5500);
    } finally {
      state.isStreaming = false;
      $("btn-send").disabled = false;
      liveStatus.hidden = true;
      scrollChatBottom();
    }
  }

  // ---------- Workspace Window Router ----------
  function renderActiveWindow() {
    const body = $("window-body");
    if (!state.snapshot) {
      body.innerHTML = `<div class="empty-state"><h3>正在加载工作台…</h3></div>`;
      return;
    }
    switch (state.activeWindow) {
      case "plan": renderPlanWindow(body); break;
      case "knowledge_map": renderKnowledgeMapWindow(body); break;
      case "research": renderResearchWindow(body); break;
      case "practice": renderPracticeWindow(body); break;
      case "archive": renderArchiveWindow(body); break;
      default: renderPlanWindow(body);
    }
  }

  function renderEvidenceNotice(basis, subjectName) {
    if (basis === "user_material") {
      return `
        <div class="evidence-notice evidence-notice--user">
          <span>✅ <strong>已接入你上传的《${esc(subjectName)}》本地资料/考纲依据</strong>（可继续上传真题进一步校准）</span>
          <button class="btn btn--sm btn--ghost" data-trigger-upload>继续上传资料</button>
        </div>`;
    }
    const label = basis === "web_reference"
      ? "当前框架基于公开联网参考资料与通用学科体系整理，不代表本校真实考纲或压题预测。"
      : "当前框架为通用学科参考结构，尚未接入本校考纲或真题。";
    return `
      <div class="evidence-notice evidence-notice--ref">
        <span>ℹ️ <strong>依据边界提示：</strong>${label} 上传本校大纲/课件/真题后 AI 将自动校准。</span>
        <button class="btn btn--sm btn--secondary" data-trigger-upload>上传本校资料校准</button>
      </div>`;
  }

  // =========================================================================
  // WINDOW 1: Study Plan (学习计划)
  // =========================================================================
  function renderPlanWindow(container) {
    const snap = state.snapshot;
    const subjects = snap.subjects || [];
    const subjById = Object.fromEntries(subjects.map((s) => [s.id, s]));
    const plan = state.viewingPlanData || snap.plan;
    const history = snap.plan_history || [];

    if (!subjects.length) {
      container.innerHTML = `<div class="empty-state"><h3>尚无备考计划</h3><p>在左侧对话中告诉 AI 你的考试科目与日期，AI 会自动建立学科项目并统筹排期。</p></div>`;
      return;
    }

    const filterSubjId = (!state.planShowAllSubjects && state.projectScope) ? state.projectScope : null;
    const visibleSubjects = filterSubjId ? subjects.filter((s) => s.id === filterSubjId) : subjects;

    const subjCards = visibleSubjects
      .map((s) => {
        const total = Math.max(1, s.node_count);
        const pct = Math.round(((s.stats.mastered + s.stats.learning * 0.5) / total) * 100);
        return `
        <div class="card subject-summary-card" style="border-left-color:${esc(s.color_token)}">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
            <strong style="font-size:14.5px;">${esc(s.name)}</strong>
            <span class="badge ${s.days_left <= 7 ? "badge--core" : "badge--learning"}">${s.exam_date} · 剩 ${s.days_left} 天</span>
          </div>
          <div style="font-size:12px;color:var(--ink-500);">
            目标：${s.target_goal === "pass" ? "稳过及格线" : "高分冲刺"} · 实测模块 ${s.stats.independent_tested}/${s.node_count}
          </div>
          <div class="progress-bar"><div class="progress-bar__fill" style="width:${pct}%;background:${esc(s.color_token)}"></div></div>
          <div style="display:flex;justify-content:space-between;align-items:center;font-size:11.5px;color:var(--ink-500);">
            <span>掌握 ${s.stats.mastered} · 学习 ${s.stats.learning} · 薄弱 ${s.stats.weak}</span>
            <button class="btn btn--sm btn--ghost" data-open-kmap="${esc(s.id)}">知识地图 →</button>
          </div>
        </div>`;
      })
      .join("");

    let planSection = `<div class="empty-state"><h3>尚未生成学习计划</h3><p style="margin-bottom:10px;">你可以手动点击重排或让 AI 根据所有学科知识地图排期。</p><button class="btn btn--primary" id="btn-replan-empty">立即生成多科计划</button></div>`;

    if (plan) {
      const allTasks = plan.tasks || [];
      const tasks = filterSubjId ? allTasks.filter((t) => t.subject_id === filterSubjId) : allTasks;
      const grouped = {};
      tasks.forEach((t) => { (grouped[t.scheduled_date] = grouped[t.scheduled_date] || []).push(t); });
      const dates = Object.keys(grouped).sort();
      const isHistorical = state.viewingPlanVersion && snap.plan && state.viewingPlanVersion !== snap.plan.version;

      const versionOpts = history
        .map((h) => `<option value="${h.version}" ${h.version === plan.version ? "selected" : ""}>v${h.version} · ${esc(h.trigger_reason.slice(0, 22))}</option>`)
        .join("");

      const missedDays = snap.missed_days || [];
      const missedSet = new Set(missedDays.map((m) => m.date));
      const missedBanner = missedDays.length && !isHistorical
        ? `<div class="missed-alert-banner">
            <div>
              <strong>● ✕ 智能学习监督提醒：</strong>检测到 <strong>${missedDays.map((m) => `${esc(m.date)}（漏学 ${m.pending_count} 项/${m.pending_minutes}分钟）`).join("、")}</strong> 尚未完成打卡！
            </div>
            <button class="btn btn--sm btn--primary" id="btn-fix-missed">让 AI 立即重排补回进度</button>
          </div>`
        : "";

      const daysHtml = dates.length
        ? dates
            .map((d) => {
              const items = grouped[d];
              const dayMins = items.reduce((acc, it) => acc + Number(it.minutes || 0), 0);
              const budget = plan.daily_budget?.[d] ?? snap.learner.default_daily_minutes;
              const isToday = d === snap.today;
              const isFuture = d > snap.today;
              const isPast = d < snap.today;
              const isMissed = isPast && (missedSet.has(d) || items.some((it) => it.status !== "completed"));
              const examOnDay = visibleSubjects.filter((s) => s.exam_date === d);
              const grpClass = isFuture ? "day-group day-group--future" : (isMissed ? "day-group day-group--missed" : "day-group");

              return `
              <div class="${grpClass}">
                <div class="day-group__head">
                  <span class="day-group__date" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                    ${esc(d)}
                    ${isToday ? '<span class="badge badge--learning">今天 · 可打卡</span>' : ""}
                    ${isFuture ? '<span class="badge badge--unknown">🔒 尚未到当日</span>' : ""}
                    ${isMissed ? '<span class="missed-dot-cross">✕ 往日未学习/漏打卡</span>' : ""}
                  </span>
                  <span class="day-group__meta">${filterSubjId ? `本科 ${dayMins} 分钟` : `安排 ${dayMins} / 预算 ${budget} 分钟`}</span>
                </div>
                ${examOnDay.map((e) => `<div class="badge badge--core" style="margin-bottom:7px;">🎯 今日考试：${esc(e.name)}</div>`).join("")}
                ${items
                  .map((t) => {
                    const subj = subjById[t.subject_id] || { name: "未知科目", color_token: "#2447C8" };
                    const done = t.status === "completed";
                    const typeLabels = { learn: "精学", practice: "刷题", diagnostic: "诊断", review: "复盘" };
                    return `
                    <div class="task-card ${done ? "completed" : ""}" style="border-left-color:${isMissed && !done ? "var(--danger)" : esc(subj.color_token)}">
                      <div class="task-card__top">
                        <div class="task-card__title">${isMissed && !done ? '<span style="color:var(--danger);margin-right:4px;">✕</span>' : ""}${esc(t.title)}</div>
                        <span class="task-card__pill">⏱ ${t.minutes} 分钟 · ${typeLabels[t.task_type] || "学习"}</span>
                      </div>
                      ${t.notes ? `<div class="task-card__meta"><span>${esc(t.notes)}</span></div>` : ""}
                      ${
                        !isHistorical
                          ? `<div class="task-card__actions">
                              ${
                                isFuture
                                  ? `<button class="btn btn--sm btn--ghost" data-future-lock="${esc(d)}">🔒 未到当日（仅预览）</button>`
                                  : `<button class="btn btn--sm ${done ? "btn--ghost" : "btn--ok"}" data-toggle-task="${esc(t.id)}" data-done="${done ? "1" : "0"}">
                                       ${done ? "✓ 已完成" : "✓ 完成打卡"}
                                     </button>
                                     ${!done ? `<button class="btn btn--sm btn--secondary" data-ask-study="${esc(t.title)}">AI 带学</button><button class="btn btn--sm btn--warn" data-task-hard="${esc(t.title)}">有点难</button>` : ""}`
                              }
                            </div>`
                          : ""
                      }
                    </div>`;
                  })
                  .join("")}
              </div>`;
            })
            .join("")
        : `<div class="empty-state"><h3>当前筛选范围内暂无任务</h3></div>`;

      planSection = `
        ${missedBanner}
        <div class="card">
          <div class="card__title">
            <span>📅 动态自适应日程（第 ${plan.version} 版）</span>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
              ${state.projectScope ? `<button class="btn btn--sm ${state.planShowAllSubjects ? "btn--secondary" : "btn--ghost"}" id="btn-toggle-plan-scope">${state.planShowAllSubjects ? "当前：全部科目" : "当前：仅看本科（切全局）"}</button>` : ""}
              <select id="plan-version-select" style="padding:4px 7px;border:1px solid var(--border);border-radius:6px;font-size:12px;">${versionOpts}</select>
              <button class="btn btn--sm btn--ghost" id="btn-replan-now">重新计算</button>
            </div>
          </div>
          <p style="font-size:12.5px;color:var(--ink-500);margin-bottom:9px;">
            <strong>变更原因：</strong>${esc(plan.trigger_reason)}<br>${esc(plan.explanation)}
          </p>
          <div style="display:flex;gap:7px;flex-wrap:wrap;">
            <button class="btn btn--sm btn--ghost" id="btn-quick-no-time">今天没时间学了（让 AI 重排）</button>
            <button class="btn btn--sm btn--ghost" id="btn-quick-add-exam">+ 告诉 AI 新增考试</button>
          </div>
        </div>
        ${daysHtml}`;
    }

    container.innerHTML = `
      <div class="section-header">
        <div>
          <h2>${filterSubjId && subjById[filterSubjId] ? `《${esc(subjById[filterSubjId].name)}》专项学习计划` : "全局多科备考统筹计划"}</h2>
          <p>每日基准预算 ${snap.learner.default_daily_minutes} 分钟 · 精确除数法动态分配与日预算硬守恒</p>
        </div>
      </div>
      <div class="grid-2">${subjCards}</div>
      ${planSection}`;

    container.querySelectorAll("[data-open-kmap]").forEach((btn) => {
      btn.onclick = () => openWorkspaceWindow("knowledge_map", { subjectId: btn.dataset.openKmap });
    });
    $("btn-toggle-plan-scope")?.addEventListener("click", () => {
      state.planShowAllSubjects = !state.planShowAllSubjects;
      renderActiveWindow();
    });
    $("plan-version-select")?.addEventListener("change", async (e) => {
      const ver = Number(e.target.value);
      if (snap.plan && ver === snap.plan.version) {
        state.viewingPlanVersion = null; state.viewingPlanData = null; renderActiveWindow(); return;
      }
      const res = await api(`/api/plans/${ver}`);
      state.viewingPlanVersion = ver; state.viewingPlanData = res.plan; renderActiveWindow();
    });
    const doReplan = async () => {
      const res = await api(`/api/plan/replan?session_id=${encodeURIComponent(state.session?.id || "")}`, { method: "POST" });
      applySnapshot(res.snapshot);
      showToast(`已重排至第 ${res.plan.version} 版计划`);
    };
    $("btn-replan-now")?.addEventListener("click", doReplan);
    $("btn-replan-empty")?.addEventListener("click", doReplan);
    $("btn-quick-no-time")?.addEventListener("click", () => sendMessage("我今天临时有事，没有时间学习了，请帮我把今天的安排调整掉并重排后续计划。"));
    $("btn-quick-add-exam")?.addEventListener("click", () => { const i = $("chat-input"); i.value = "我又多了一门考试："; i.focus(); });

    $("btn-fix-missed")?.addEventListener("click", () => {
      const mList = (snap.missed_days || []).map((m) => `${m.date}（未完成 ${m.pending_count} 项）`).join("、");
      sendMessage(`系统检测到我此前有未打卡记录：${mList}。请帮我把漏掉的进度平滑重排到今天及后续计划中，并告诉我今天最先补什么。`);
    });

    container.querySelectorAll("[data-future-lock]").forEach((btn) => {
      btn.onclick = () => {
        showToast(`还没到 ${btn.dataset.futureLock}，今天只能对今日学习任务完成打卡哦！`, 3500);
      };
    });

    container.querySelectorAll("[data-toggle-task]").forEach((btn) => {
      btn.onclick = async () => {
        const wasDone = btn.dataset.done === "1";
        btn.disabled = true;
        try {
          const res = await api(`/api/tasks/${btn.dataset.toggleTask}/status?session_id=${encodeURIComponent(state.session?.id || "")}`, {
            method: "POST",
            body: JSON.stringify({ status: wasDone ? "pending" : "completed" }),
          });
          applySnapshot(res.snapshot);
          showToast(wasDone ? "已恢复为待学习" : "✓ 打卡成功！已同步更新章节学习时长");
        } catch (err) {
          btn.disabled = false;
          showToast(err.message, 4500);
        }
      };
    });
    container.querySelectorAll("[data-ask-study]").forEach((btn) => {
      btn.onclick = () => sendMessage(`请带我高效学习这项任务：「${btn.dataset.askStudy}」，讲透核心概念、必背公式与解题套路，并写入对应知识模块讲义。`);
    });
    container.querySelectorAll("[data-task-hard]").forEach((btn) => {
      btn.onclick = () => sendMessage(`我在学「${btn.dataset.taskHard}」时感觉没听懂、比较吃力，请把这一章标记为薄弱、帮我通俗讲透并动态调整后续计划。`);
    });
  }

  // =========================================================================
  // WINDOW 2: Knowledge Map (知识地图 + SVG 依赖图谱)
  // =========================================================================
  function buildKnowledgeGraphSvg(nodes, selectedId) {
    if (!nodes.length) return "";
    const byCode = Object.fromEntries(nodes.map((n) => [n.code, n]));
    const depthMemo = {};
    const getDepth = (code, seen = new Set()) => {
      if (depthMemo[code] !== undefined) return depthMemo[code];
      if (seen.has(code) || !byCode[code]) return 0;
      seen.add(code);
      let d = 0;
      for (const p of byCode[code].prerequisites || []) {
        if (byCode[p]) d = Math.max(d, 1 + getDepth(p, new Set(seen)));
      }
      depthMemo[code] = d;
      return d;
    };

    const layers = {};
    nodes.forEach((n) => { const d = getDepth(n.code); (layers[d] = layers[d] || []).push(n); });
    const layerKeys = Object.keys(layers).map(Number).sort((a, b) => a - b);
    const colW = 194, rowH = 72, padX = 20, padY = 18, nodeW = 158, nodeH = 50;
    const maxRows = Math.max(...layerKeys.map((k) => layers[k].length), 1);
    const svgW = Math.max(520, layerKeys.length * colW + padX * 2);
    const svgH = Math.max(145, maxRows * rowH + padY * 2);

    const pos = {};
    layerKeys.forEach((lk, colIdx) => {
      const list = layers[lk];
      const offsetY = (svgH - list.length * rowH) / 2;
      list.forEach((n, rIdx) => {
        pos[n.code] = { x: padX + colIdx * colW, y: offsetY + rIdx * rowH + (rowH - nodeH) / 2, node: n };
      });
    });

    const statusColors = {
      mastered: { fill: "#ECFDF3", stroke: "#15803D", text: "#14532D" },
      learning: { fill: "#EEF2FF", stroke: "#2447C8", text: "#1E3A8A" },
      weak: { fill: "#FFFBEB", stroke: "#B45309", text: "#78350F" },
      unknown: { fill: "#F8FAFC", stroke: "#94A3B8", text: "#334155" },
    };

    const edgesSvg = [];
    nodes.forEach((n) => {
      const to = pos[n.code];
      if (!to) return;
      (n.prerequisites || []).forEach((pCode) => {
        const from = pos[pCode];
        if (!from) return;
        const x1 = from.x + nodeW, y1 = from.y + nodeH / 2, x2 = to.x, y2 = to.y + nodeH / 2, mx = (x1 + x2) / 2;
        edgesSvg.push(`<path d="M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}" fill="none" stroke="#CBD5E1" stroke-width="1.8" marker-end="url(#arrow)" />`);
      });
    });

    const nodesSvg = nodes
      .map((n) => {
        const p = pos[n.code];
        if (!p) return "";
        const st = statusColors[n.mastery_status] || statusColors.unknown;
        const isSel = n.id === selectedId;
        const shortTitle = n.title.length > 9 ? n.title.slice(0, 9) + "…" : n.title;
        const svgGlyph = n.mastery_status === "mastered" ? "✓" : (n.mastery_status === "weak" ? "!" : (n.self_report === "ready" || n.mastery_status === "learning" ? "★" : ""));
        return `
        <g class="kmap-node-g" data-select-node="${esc(n.id)}">
          <rect x="${p.x}" y="${p.y}" width="${nodeW}" height="${nodeH}" rx="10"
            fill="${st.fill}" stroke="${isSel ? "#2447C8" : st.stroke}" stroke-width="${isSel ? 2.8 : 1.5}" />
          ${n.pass_critical ? `<circle cx="${p.x + nodeW - 10}" cy="${p.y + 10}" r="4" fill="#DC2626"><title>及格参考核心</title></circle>` : ""}
          ${svgGlyph ? `<text x="${p.x + nodeW - 24}" y="${p.y + 38}" font-size="13" font-weight="800" fill="${st.stroke}">${svgGlyph}</text>` : ""}
          <text x="${p.x + 10}" y="${p.y + 18}" font-size="10" font-weight="700" fill="${st.stroke}">${esc(n.code)} · ${n.estimated_minutes}m</text>
          <text x="${p.x + 10}" y="${p.y + 36}" font-size="12" font-weight="600" fill="${st.text}">${esc(shortTitle)}</text>
        </g>`;
      })
      .join("");

    return `
      <svg class="kmap-svg" width="${svgW}" height="${svgH}" viewBox="0 0 ${svgW} ${svgH}">
        <defs><marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#94A3B8" /></marker></defs>
        ${edgesSvg.join("")}
        ${nodesSvg}
      </svg>`;
  }

  function renderKnowledgeMapWindow(container) {
    const snap = state.snapshot;
    const subjects = snap.subjects || [];
    if (!subjects.length) {
      container.innerHTML = `<div class="empty-state"><h3>尚未构建知识地图</h3><p>告诉 AI 你要备考的科目，或上传考纲/题库，AI 会自动绘制知识图谱。</p></div>`;
      return;
    }

    const subj = subjects.find((s) => s.id === state.activeSubjectId) || subjects[0];
    state.activeSubjectId = subj.id;
    const nodes = (snap.knowledge_nodes || []).filter((n) => n.subject_id === subj.id);
    if (state.activeNodeId && !nodes.some((n) => n.id === state.activeNodeId)) {
      state.activeNodeId = nodes[0]?.id || null;
    }
    const expandedNodeId = state.activeNodeId;

    const statusText = { unknown: "未知/未测", weak: "薄弱需突破", learning: "学习中", mastered: "已掌握" };
    const weightText = { core: "核心重点", high: "高频参考", medium: "基础模块", optional: "拓展内容" };
    const evLabels = {
      user_material: "本校/上传资料依据",
      web_reference: "公开参考资料",
      ai_general_reference: "通用学科参考（非本校考纲）",
    };

    const subjTabs = subjects
      .map((s) => `
        <button class="pill-tab ${s.id === subj.id ? "active" : ""}" data-kmap-subj="${esc(s.id)}">
          <span style="width:7px;height:7px;border-radius:50%;background:${esc(s.color_token)}"></span>
          ${esc(s.name)}（${s.node_count}）
        </button>`)
      .join("");

    if (!nodes.length) {
      container.innerHTML = `
        <div class="pill-tabs">${subjTabs}</div>
        <div class="empty-state">
          <h3>《${esc(subj.name)}》知识地图尚未构建</h3>
          <p style="margin-bottom:12px;">让 AI 联网调研参考大纲（或先上传本校考纲）并拆解结构化知识模块。</p>
          <button class="btn btn--primary" id="btn-ask-build-map">让 AI 立即构建《${esc(subj.name)}》知识地图</button>
        </div>`;
      bindKmapSubjectTabs(container);
      $("btn-ask-build-map")?.addEventListener("click", () => {
        sendMessage(`请帮我构建《${subj.name}》的结构化知识地图，标出前置依赖、核心公式和及格参考重点。`);
      });
      return;
    }

    const accordionHtml = nodes
      .map((n) => {
        const isOpen = n.id === expandedNodeId;
        const bodyHtml = isOpen
          ? `
          <div class="kmap-item__body">
            <div style="font-size:11.5px;color:var(--cobalt-600);font-weight:700;margin-bottom:6px;">
              ${evLabels[n.evidence_source] || "通用参考"} · ${n.prerequisites?.length ? `前置依赖：${esc(n.prerequisites.join(", "))}` : "无前置依赖，可直接入门"}
            </div>
            ${n.description ? `<p style="font-size:13px;color:var(--ink-700);margin-bottom:9px;">${esc(n.description)}</p>` : ""}
            <div style="display:flex;gap:10px;flex-wrap:wrap;font-size:11.8px;color:var(--ink-500);margin-bottom:10px;padding:7px 10px;background:var(--paper-100);border-radius:8px;">
              <span>难度：${"★".repeat(n.difficulty)}${"☆".repeat(5 - n.difficulty)}</span>
              <span>预计：${n.estimated_minutes}m · 已学：${n.study_minutes_logged}m</span>
              <span>${n.independent_total > 0 ? `独立实测：${n.independent_correct}/${n.independent_total}` : (n.self_report ? `仅自报(${n.self_report === "needs_work" ? "需练习" : "自报就绪"})，尚无实测` : "尚无独立实测证据")}</span>
            </div>
            ${n.key_points?.length ? `<div style="margin-bottom:9px;"><div style="font-size:12px;font-weight:700;margin-bottom:4px;">参考核心考点</div><ul style="margin-left:18px;font-size:12.8px;color:var(--ink-700);">${n.key_points.map((kp) => `<li>${esc(kp)}</li>`).join("")}</ul></div>` : ""}
            ${n.formulas?.length ? `<div style="margin-bottom:10px;"><div style="font-size:12px;font-weight:700;margin-bottom:4px;">核心公式 / 定理 / 判据</div><div class="formula-list">${n.formulas.map((f) => `<div class="formula-item">${esc(f)}</div>`).join("")}</div></div>` : ""}
            <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:${n.study_guide_md ? "12px" : "0"};">
              <button class="btn btn--sm btn--primary" data-node-guide="${esc(n.id)}">AI 精讲本章</button>
              <button class="btn btn--sm btn--secondary" data-node-quiz="${esc(n.id)}">出本章独立测评</button>
              <button class="btn btn--sm btn--warn" data-node-weak="${esc(n.id)}">自报薄弱</button>
              <button class="btn btn--sm btn--ok" data-node-mastered="${esc(n.id)}">标记就绪</button>
            </div>
            ${n.study_guide_md ? `<div style="border-top:1px solid var(--border);padding-top:10px;"><div style="font-size:12px;font-weight:700;color:var(--cobalt-700);margin-bottom:5px;">📘 AI 章节精讲讲义</div><div class="md" style="font-size:12.8px;">${renderMarkdown(n.study_guide_md)}</div></div>` : ""}
          </div>`
          : "";

        const markKind = n.mastery_status === "mastered"
          ? "mastered"
          : (n.mastery_status === "weak" || n.self_report === "needs_work"
              ? "weak"
              : (n.self_report === "ready" || n.mastery_status === "learning" ? "ready" : "unknown"));
        const markChar = markKind === "mastered" ? "✓" : (markKind === "weak" ? "!" : (markKind === "ready" ? "★" : "·"));
        const badgeLabel = n.mastery_status === "mastered"
          ? "✓ 实测掌握"
          : (markKind === "weak" ? "! 薄弱待突破" : (n.self_report === "ready" ? "★ 自报就绪" : (n.mastery_status === "learning" ? "★ 学习中" : "未知/未测")));
        const itemAccent = markKind === "unknown" ? "" : `kmap-item--${markKind}`;

        return `
        <div class="kmap-item ${itemAccent} ${isOpen ? "expanded" : ""}" id="kmap-card-${esc(n.id)}">
          <div class="kmap-item__head" data-toggle-node="${esc(n.id)}">
            <span class="kmap-status-mark kmap-status-mark--${markKind}" title="${badgeLabel}">${markChar}</span>
            <div class="kmap-item__head-main">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:3px;">
                <strong style="font-size:13.5px;">${esc(n.code)} ${esc(n.title)}</strong>
                <span class="badge badge--${esc(n.mastery_status)}">${badgeLabel}</span>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;font-size:11.5px;color:var(--ink-500);align-items:center;">
                ${n.pass_critical ? `<span class="badge badge--core">及格核心</span>` : ""}
                <span>${weightText[n.exam_weight] || n.exam_weight}</span>
                <span>· 预计 ${n.estimated_minutes}m</span>
                ${n.independent_total > 0 ? `<span style="color:var(--ok);font-weight:600;">· 实测 ${n.independent_correct}/${n.independent_total}</span>` : (n.self_report ? `<span>· ${n.self_report === "needs_work" ? "用户自报薄弱" : "用户自报就绪"}</span>` : "")}
                ${n.study_guide_md ? `<span style="color:var(--cobalt-600);">· 含精讲</span>` : ""}
              </div>
            </div>
            <span class="kmap-item__chevron">▾</span>
          </div>
          ${bodyHtml}
        </div>`;
      })
      .join("");

    container.innerHTML = `
      <div class="section-header">
        <div>
          <h2>学科知识地图与依赖图谱</h2>
          <p>点击图谱或下方任意章节即可就地展开考点、公式与讲义，顺着学习顺序逐章向下攻克</p>
        </div>
      </div>
      <div class="pill-tabs">${subjTabs}</div>
      ${renderEvidenceNotice(subj.evidence_basis, subj.name)}
      ${subj.syllabus_summary || subj.strategy_note ? `<div class="card" style="background:var(--paper-50);">${subj.syllabus_summary ? `<div style="font-size:12.8px;margin-bottom:5px;"><strong>知识体系概览：</strong>${esc(subj.syllabus_summary)}</div>` : ""}${subj.strategy_note ? `<div style="font-size:12.8px;color:var(--cobalt-700);"><strong>🎯 备考策略：</strong>${esc(subj.strategy_note)}</div>` : ""}</div>` : ""}
      <div class="kmap-graph-box">
        <div style="font-size:11.5px;color:var(--ink-400);margin-bottom:5px;display:flex;justify-content:space-between;">
          <span>前置依赖拓扑图（点击节点直接定位并展开对应模块）</span>
          <span>● 红点 = 及格核心</span>
        </div>
        ${buildKnowledgeGraphSvg(nodes, expandedNodeId)}
      </div>
      <div class="kmap-accordion">${accordionHtml}</div>`;

    bindKmapSubjectTabs(container);
    container.querySelectorAll("[data-trigger-upload]").forEach((b) => {
      b.onclick = () => triggerUploadForSubject(subj.id);
    });

    // Clicking SVG node: always expand and smoothly scroll right to that card
    container.querySelectorAll("[data-select-node]").forEach((el) => {
      el.onclick = () => {
        const nid = el.dataset.selectNode;
        state.activeNodeId = nid;
        renderActiveWindow();
        document.getElementById(`kmap-card-${nid}`)?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      };
    });

    // Clicking accordion header: toggle open/close inline right in place
    container.querySelectorAll("[data-toggle-node]").forEach((el) => {
      el.onclick = () => {
        const nid = el.dataset.toggleNode;
        state.activeNodeId = state.activeNodeId === nid ? null : nid;
        renderActiveWindow();
      };
    });

    const nodeById = Object.fromEntries(nodes.map((x) => [x.id, x]));
    container.querySelectorAll("[data-node-guide]").forEach((btn) => {
      btn.onclick = () => {
        const n = nodeById[btn.dataset.nodeGuide];
        if (!n) return;
        sendMessage(`请为《${subj.name}》的「${n.code} ${n.title}」编写一份通俗精讲讲义（结合我当前的认知水平，含核心直觉、必背公式、典型例题和考场避坑），调用 create_study_guide 保存到该模块。`);
      };
    });
    container.querySelectorAll("[data-node-quiz]").forEach((btn) => {
      btn.onclick = () => {
        const n = nodeById[btn.dataset.nodeQuiz];
        if (!n) return;
        sendMessage(`请针对《${subj.name}》的「${n.code} ${n.title}」生成 4 道紧扣核心考点的独立诊断测验题，让我直接在右侧作答并检验真实掌握度。`);
      };
    });
    container.querySelectorAll("[data-node-weak]").forEach((btn) => {
      btn.onclick = async () => {
        const n = nodeById[btn.dataset.nodeWeak];
        if (!n) return;
        btn.disabled = true;
        btn.textContent = "标记中…";
        try {
          const res = await api(`/api/nodes/${n.id}/mastery?session_id=${encodeURIComponent(state.session?.id || "")}`, {
            method: "POST",
            body: JSON.stringify({ self_report: "needs_work", mastery_status: "weak", replan: true }),
          });
          applySnapshot(res.snapshot);
          showToast(`! 已将「${n.code} ${n.title}」标为薄弱待突破，同步写入长期记忆并重排计划`, 4000);
        } catch (err) {
          btn.disabled = false;
          btn.textContent = "自报薄弱";
          showToast(err.message, 4500);
        }
      };
    });
    container.querySelectorAll("[data-node-mastered]").forEach((btn) => {
      btn.onclick = async () => {
        const n = nodeById[btn.dataset.nodeMastered];
        if (!n) return;
        btn.disabled = true;
        btn.textContent = "标记中…";
        try {
          const res = await api(`/api/nodes/${n.id}/mastery?session_id=${encodeURIComponent(state.session?.id || "")}`, {
            method: "POST",
            body: JSON.stringify({ self_report: "ready", mastery_status: "learning", replan: true }),
          });
          applySnapshot(res.snapshot);
          showToast(`★ 已将「${n.code} ${n.title}」标为自报就绪（独立测评通过后升级为实测掌握）`, 4000);
        } catch (err) {
          btn.disabled = false;
          btn.textContent = "标记就绪";
          showToast(err.message, 4500);
        }
      };
    });
  }

  function bindKmapSubjectTabs(container) {
    container.querySelectorAll("[data-kmap-subj]").forEach((btn) => {
      btn.onclick = () => { state.activeSubjectId = btn.dataset.kmapSubj; state.activeNodeId = null; renderActiveWindow(); };
    });
  }

  // =========================================================================
  // WINDOW 3: Research & Uploaded Materials (资料题库)
  // =========================================================================
  function renderResearchWindow(container) {
    const snap = state.snapshot;
    const sources = snap.sources || [];
    const subjects = snap.subjects || [];
    const subjById = Object.fromEntries(subjects.map((s) => [s.id, s]));

    const filtered = state.sourceFilter === "all"
      ? sources
      : sources.filter((s) => s.subject_id === state.sourceFilter || (state.sourceFilter === "uploaded" && s.kind === "uploaded_file"));

    const kindBadges = {
      web_search: ["公开联网检索", "badge--learning"],
      webpage: ["网页正文核对", "badge--mastered"],
      wikipedia: ["维基百科参考", "badge--mastered"],
      uploaded_file: ["用户上传本校/自有资料", "badge--core"],
    };

    const filterBtns = [
      `<button class="pill-tab ${state.sourceFilter === "all" ? "active" : ""}" data-src-filter="all">全部 (${sources.length})</button>`,
      ...subjects.map((s) => `<button class="pill-tab ${state.sourceFilter === s.id ? "active" : ""}" data-src-filter="${esc(s.id)}">${esc(s.name)} (${s.source_count})</button>`),
      `<button class="pill-tab ${state.sourceFilter === "uploaded" ? "active" : ""}" data-src-filter="uploaded">我上传的资料</button>`,
    ].join("");

    const listHtml = filtered.length
      ? filtered
          .map((src) => {
            const [kLabel, kCls] = kindBadges[src.kind] || ["资料", "badge--unknown"];
            const subjOpts = [
              `<option value="">未归类（全局）</option>`,
              ...subjects.map((s) => `<option value="${esc(s.id)}" ${src.subject_id === s.id ? "selected" : ""}>归属：${esc(s.name)}</option>`),
            ].join("");
            return `
            <div class="source-card">
              <div class="source-card__top">
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                  <span class="badge ${kCls}">${kLabel}</span>
                  ${src.query && src.kind !== "uploaded_file" ? `<span style="font-size:11px;color:var(--ink-400);">词：${esc(src.query.slice(0, 26))}</span>` : ""}
                </div>
                <div style="display:flex;align-items:center;gap:6px;">
                  ${subjects.length ? `<select data-assign-src="${esc(src.id)}" style="font-size:11.5px;padding:2px 6px;border:1px solid var(--border);border-radius:6px;">${subjOpts}</select>` : ""}
                  <span style="font-size:11px;color:var(--ink-400);">${esc(src.created_at.slice(5, 16).replace("T", " "))}</span>
                </div>
              </div>
              <div class="source-card__title">
                ${src.url ? `<a href="${esc(src.url)}" target="_blank" rel="noopener noreferrer">${esc(src.title)} ↗</a>` : esc(src.title)}
              </div>
              ${src.url ? `<div class="source-card__url">${esc(src.url)}</div>` : ""}
              ${src.snippet ? `<div class="source-card__snippet">${esc(src.snippet)}</div>` : ""}
              ${src.verified_notes ? `<div style="font-size:11.5px;color:var(--ok);margin-top:4px;">✓ ${esc(src.verified_notes)}</div>` : ""}
              ${src.kind === "uploaded_file" ? `<div style="margin-top:8px;display:flex;gap:6px;flex-wrap:wrap;"><button class="btn btn--sm btn--secondary" data-analyze-upload="${esc(src.title)}">让 AI 立即解析并校准知识地图</button></div>` : ""}
              ${src.extracted_content ? `<details style="margin-top:7px;"><summary style="cursor:pointer;font-size:12px;color:var(--cobalt-600);font-weight:600;">展开原文摘录（${src.extracted_content.length} 字）</summary><div class="source-card__content">${esc(src.extracted_content)}</div></details>` : ""}
            </div>`;
          })
          .join("")
      : `<div class="empty-state"><h3>暂无资料记录</h3><p>上传本校大纲、课件、真题，或让 AI 联网搜索公开参考资料后，全部会持久保存在这里。</p></div>`;

    container.innerHTML = `
      <div class="section-header">
        <div>
          <h2>资料库、题库与参考来源</h2>
          <p>严格区分「用户上传的本校/自有资料」与「公开联网参考」· 支持手动或由 AI 归类到对应学科项目</p>
        </div>
        <button class="btn btn--primary" id="btn-upload-in-research">+ 上传本校资料 / 题库</button>
      </div>
      <div class="pill-tabs">${filterBtns}</div>
      ${listHtml}`;

    container.querySelectorAll("[data-src-filter]").forEach((btn) => {
      btn.onclick = () => { state.sourceFilter = btn.dataset.srcFilter; renderActiveWindow(); };
    });
    container.querySelectorAll("[data-assign-src]").forEach((sel) => {
      sel.onchange = async () => {
        const res = await api(`/api/sources/${sel.dataset.assignSrc}/assign?session_id=${encodeURIComponent(state.session?.id || "")}`, {
          method: "POST",
          body: JSON.stringify({ subject_id: sel.value || null }),
        });
        applySnapshot(res.snapshot);
        showToast("资料归属已更新");
      };
    });
    $("btn-upload-in-research")?.addEventListener("click", () => {
      const targetSubj = state.sourceFilter !== "all" && state.sourceFilter !== "uploaded" ? state.sourceFilter : state.projectScope;
      triggerUploadForSubject(targetSubj);
    });
    container.querySelectorAll("[data-analyze-upload]").forEach((btn) => {
      btn.onclick = () => {
        sendMessage(`我刚上传了本地资料《${btn.dataset.analyzeUpload}》，请你完整阅读其内容：将其归类到对应学科项目，依据这份真实资料校准或重建知识地图，并同步更新学习计划和针对性题目。`);
      };
    });
  }

  // =========================================================================
  // WINDOW 4: Interactive Practice & Assessment (练习与测评)
  // =========================================================================
  function renderPracticeWindow(container) {
    const snap = state.snapshot;
    const allBatches = snap.assessments || [];
    const subjects = snap.subjects || [];
    const subjById = Object.fromEntries(subjects.map((s) => [s.id, s]));
    const nodeById = Object.fromEntries((snap.knowledge_nodes || []).map((n) => [n.id, n]));

    const batches = state.projectScope
      ? allBatches.filter((b) => b.subject_id === state.projectScope)
      : allBatches;

    if (!batches.length) {
      const targetSubj = (state.projectScope ? subjById[state.projectScope] : subjects[0]) || null;
      container.innerHTML = `
        <div class="empty-state">
          <h3>${targetSubj ? `《${esc(targetSubj.name)}》暂无测评批次` : "还没有生成练习或诊断测评"}</h3>
          <p style="margin-bottom:14px;">独立测评结果会真实记录实测得分、更新知识地图掌握度并触发计划自适应重排。</p>
          ${targetSubj ? `<button class="btn btn--primary" id="btn-gen-starter-quiz">让 AI 为《${esc(targetSubj.name)}》出 5 道诊断测评题</button>` : ""}
        </div>`;
      $("btn-gen-starter-quiz")?.addEventListener("click", () => {
        sendMessage(`请为《${targetSubj.name}》生成一套 5 题的独立诊断测评（含选择、判断和1道计算/简答题），覆盖核心模块，让我直接在右侧作答。`);
      });
      return;
    }

    const batch = batches.find((b) => b.id === state.activeBatchId) || batches[0];
    state.activeBatchId = batch.id;
    const drafts = (state.draftAnswers[batch.id] = state.draftAnswers[batch.id] || {});
    const isCompleted = batch.status === "completed";
    const subj = subjById[batch.subject_id];
    const answeredCnt = (batch.questions || []).filter((q) => String(drafts[q.id] || "").trim().length > 0).length;

    const batchTabs = batches
      .map((b) => {
        const done = b.status === "completed";
        const bs = subjById[b.subject_id];
        return `
        <button class="pill-tab ${b.id === batch.id ? "active" : ""}" data-batch-id="${esc(b.id)}">
          ${!state.projectScope && bs ? `[${esc(bs.name)}] ` : ""}${esc(b.title.slice(0, 20))}
          ${done ? `(${b.score_points}/${b.max_points})` : "· 作答中"}
        </button>`;
      })
      .join("");

    const basisBanner = batch.evidence_basis === "user_material_based"
      ? `<div class="evidence-notice evidence-notice--user"><span>✅ 本套题目结合了你上传的本校/自有资料生成，提交后实测得分将更新学情与计划。</span></div>`
      : `<div class="evidence-notice evidence-notice--ref"><span>ℹ️ 本套题目为 AI 依据通用学科知识点生成的练习/诊断题（非本校原题），用于检验概念与解题掌握度；作答草稿自动持久化保存。</span></div>`;

    const questionsHtml = (batch.questions || [])
      .map((q, idx) => {
        const node = q.node_id ? nodeById[q.node_id] : null;
        const currentAns = isCompleted ? (q.user_answer || "") : (drafts[q.id] || "");
        let inputArea = "";

        if (q.qtype === "choice" || q.qtype === "judge") {
          const opts = q.options && q.options.length ? q.options : (q.qtype === "judge" ? ["正确", "错误"] : []);
          inputArea = `<div class="quiz-options">
            ${opts
              .map((opt, optIdx) => {
                const fallbackLetter = String.fromCharCode(65 + optIdx);
                const letter = q.qtype === "choice" ? (opt.match(/^([A-H])(?:\s*[.．、。)）:：]|\s+)/i)?.[1]?.toUpperCase() || fallbackLetter) : opt;
                const isSel = currentAns === letter || currentAns === opt;
                let cls = "quiz-option";
                if (isCompleted) {
                  const normC = (q.correct_answer || "").trim().toUpperCase();
                  const isCorrectOpt = letter.toUpperCase() === normC || opt.toUpperCase().startsWith(normC + ".");
                  if (isCorrectOpt) cls += " correct";
                  else if (isSel && !q.is_correct) cls += " wrong";
                } else if (isSel) {
                  cls += " selected";
                }
                return `
                <div class="${cls}" ${!isCompleted ? `data-pick-q="${esc(q.id)}" data-pick-val="${esc(letter)}"` : ""}>
                  <span>${isSel ? "◉" : "○"}</span>
                  <span>${esc(opt)}</span>
                </div>`;
              })
              .join("")}
          </div>`;
        } else {
          inputArea = `
            <textarea class="quiz-textarea" data-text-q="${esc(q.id)}" ${isCompleted ? "disabled" : ""}
              placeholder="在此输入解题步骤或答案（自动保存草稿），提交后将由 AI 真实批改并给出纠错反馈…">${esc(currentAns)}</textarea>`;
        }

        return `
        <div class="quiz-question">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:7px;font-size:12px;color:var(--ink-500);">
            <span>第 ${idx + 1} 题 · ${q.qtype === "choice" ? "选择题" : q.qtype === "judge" ? "判断题" : "简答/计算题"}（${q.points} 分）${node ? ` · 绑定节点：${esc(node.code)} ${esc(node.title)}` : ""}</span>
            ${isCompleted ? `<span class="badge ${q.is_correct ? "badge--mastered" : "badge--core"}">${q.is_correct ? `✓ 正确 (+${q.earned_points})` : (q.user_answer ? `✗ 得分 ${q.earned_points}/${q.points}` : "未作答 (0分)")}</span>` : ""}
          </div>
          <div class="quiz-question__stem">${esc(q.stem)}</div>
          ${inputArea}
          ${
            isCompleted
              ? `<div class="quiz-explanation">
                  <div><strong>参考答案：</strong>${esc(q.correct_answer)}</div>
                  ${q.ai_feedback ? `<div style="margin-top:4px;color:var(--cobalt-700);"><strong>判分反馈：</strong>${esc(q.ai_feedback)}</div>` : ""}
                  <div style="margin-top:4px;"><strong>解析：</strong>${esc(q.explanation)}</div>
                </div>`
              : ""
          }
        </div>`;
      })
      .join("");

    container.innerHTML = `
      <div class="section-header">
        <div>
          <h2>独立能力测评与专项练习</h2>
          <p>作答进度实时保存至本地数据库，切对话、发新消息或刷新页面均不会丢失</p>
        </div>
      </div>
      <div class="pill-tabs">${batchTabs}</div>
      ${basisBanner}
      <div class="card">
        <div class="card__title">
          <span>${esc(batch.title)} ${subj ? `<span class="badge badge--learning">${esc(subj.name)}</span>` : ""}</span>
          <span class="badge ${isCompleted ? "badge--mastered" : "badge--weak"}" id="quiz-answered-badge">
            ${isCompleted ? `实测得分 ${batch.score_points} / ${batch.max_points}` : `已作答 ${answeredCnt}/${batch.questions.length} 题 · 草稿已自动保存`}
          </span>
        </div>
        ${batch.summary_feedback ? `<p style="font-size:12.8px;color:var(--ok);margin-top:4px;">✓ ${esc(batch.summary_feedback)}</p>` : ""}
      </div>
      ${questionsHtml}
      <div style="display:flex;justify-content:flex-end;gap:10px;margin-top:12px;flex-wrap:wrap;">
        ${
          !isCompleted
            ? `<button class="btn btn--primary" id="btn-submit-quiz">提交作答并更新学情与计划</button>`
            : `<button class="btn btn--primary" id="btn-ai-review-quiz">把本次测评结果交给 AI 复盘并安排下一步</button>
               <button class="btn btn--secondary" id="btn-jump-plan-after-quiz">查看更新后的学习计划 →</button>`
        }
      </div>`;

    container.querySelectorAll("[data-batch-id]").forEach((btn) => {
      btn.onclick = () => { state.activeBatchId = btn.dataset.batchId; renderActiveWindow(); };
    });
    container.querySelectorAll("[data-pick-q]").forEach((el) => {
      el.onclick = () => {
        saveDraftAnswer(batch.id, el.dataset.pickQ, el.dataset.pickVal);
        renderActiveWindow();
      };
    });
    container.querySelectorAll("[data-text-q]").forEach((ta) => {
      ta.oninput = () => {
        saveDraftAnswer(batch.id, ta.dataset.textQ, ta.value);
        const badge = $("quiz-answered-badge");
        if (badge && !isCompleted) {
          const curDrafts = state.draftAnswers[batch.id] || {};
          const cnt = (batch.questions || []).filter((q) => String(curDrafts[q.id] || "").trim().length > 0).length;
          badge.textContent = `已作答 ${cnt}/${batch.questions.length} 题 · 草稿已自动保存`;
        }
      };
    });

    $("btn-submit-quiz")?.addEventListener("click", async () => {
      const btn = $("btn-submit-quiz");
      btn.disabled = true;
      btn.textContent = "正在判分、回写知识地图并自适应重排计划…";
      clearTimeout(draftTimers[batch.id]);
      const liveAnswers = { ...(state.draftAnswers[batch.id] || {}) };
      container.querySelectorAll("[data-text-q]").forEach((ta) => {
        liveAnswers[ta.dataset.textQ] = ta.value;
      });
      state.draftAnswers[batch.id] = liveAnswers;
      savePref("draftAnswers", state.draftAnswers);
      try {
        const res = await api(
          `/api/assessments/${batch.id}/submit?session_id=${encodeURIComponent(state.session?.id || "")}`,
          { method: "POST", body: JSON.stringify({ answers: liveAnswers }) }
        );
        delete state.draftAnswers[batch.id];
        savePref("draftAnswers", state.draftAnswers);
        applySnapshot(res.snapshot, { window: "practice", batch_id: batch.id });
        showToast(`实测完成：${res.batch.score_points}/${res.batch.max_points}，已回写掌握度并更新至第 ${res.plan.version} 版计划`, 4500);
      } catch (err) {
        if (err.data?.stale_batch && err.data?.snapshot) {
          applySnapshot(err.data.snapshot);
          showToast("检测到旧测评批次已过期，已自动同步最新测评列表", 5000);
        } else if (err.data?.grading_failed) {
          // Preserve answers, never record fake zero; let user retry cleanly
          showWindowBanner(err.message);
          showToast(err.message, 6500);
          btn.disabled = false;
          btn.textContent = "重新提交批改（作答草稿已保留）";
        } else {
          showToast(err.message, 5000);
          btn.disabled = false;
          btn.textContent = "提交作答并更新学情与计划";
        }
      }
    });

    $("btn-ai-review-quiz")?.addEventListener("click", () => {
      const wrong = batch.questions.filter((q) => !q.is_correct).map((q) => `「${q.stem.slice(0, 32)}」`).join("、");
      const msg = wrong
        ? `我刚提交了《${batch.title}》，实测得分 ${batch.score_points}/${batch.max_points}，其中未得分的题目包括：${wrong}。请帮我针对薄弱点逐一讲透，并确认下一步学习重点和是否需要再出复测题。`
        : `我刚提交了《${batch.title}》，拿了满分 ${batch.score_points}/${batch.max_points}！请基于最新学情带我推进下一个核心模块。`;
      sendMessage(msg);
    });
    $("btn-jump-plan-after-quiz")?.addEventListener("click", () => openWorkspaceWindow("plan"));
  }

  // =========================================================================
  // WINDOW 5: Deepened Learner Archive & Local Cognitive Memory (学情与记忆)
  // =========================================================================
  function renderArchiveWindow(container) {
    const snap = state.snapshot;
    const learner = snap.learner;
    const subjects = snap.subjects || [];
    const events = snap.events || [];
    const overrides = Object.entries(learner.day_budget_overrides || {});
    const evMap = { user_material: "本校/上传资料", web_reference: "公开参考", ai_general_reference: "通用参考" };

    const mem = snap.memory || { directory: "", files: {} };
    const memMeta = [
      { key: "USER.md", label: "学习者动态画像 (USER.md)" },
      { key: "MEMORY.md", label: "长期认知演变 (MEMORY.md)" },
      { key: "SOUL.md", label: "智能体原则 (SOUL.md)" },
    ];
    const curFileKey = mem.files?.[state.activeMemoryFile] ? state.activeMemoryFile : "USER.md";
    const curFile = mem.files?.[curFileKey] || { name: curFileKey, content: "", path: "", updated_at: "" };

    const totalLoggedMins = subjects.reduce((acc, s) => acc + (s.stats?.total_minutes_logged || 0), 0);
    const totalTested = subjects.reduce((acc, s) => acc + (s.stats?.independent_tested || 0), 0);
    const totalNodes = subjects.reduce((acc, s) => acc + (s.node_count || 0), 0);

    container.innerHTML = `
      <div class="section-header">
        <div>
          <h2>长期学情档案与本地认知记忆</h2>
          <p>跨会话、跨重启持续进化的本地 Markdown 记忆（<code>USER.md / MEMORY.md / SOUL.md</code>）与多科实测成长档案</p>
        </div>
      </div>

      <div class="grid-3">
        <div class="card"><div style="font-size:12px;color:var(--ink-400);">每日基准时间</div><div style="font-size:21px;font-weight:700;margin-top:3px;">${learner.default_daily_minutes} <span style="font-size:12px;font-weight:500;">分钟/天</span></div></div>
        <div class="card"><div style="font-size:12px;color:var(--ink-400);">累计实测覆盖</div><div style="font-size:21px;font-weight:700;margin-top:3px;">${totalTested} / ${totalNodes} <span style="font-size:12px;font-weight:500;">模块</span></div></div>
        <div class="card"><div style="font-size:12px;color:var(--ink-400);">已登记学习时长</div><div style="font-size:21px;font-weight:700;margin-top:3px;">${totalLoggedMins} <span style="font-size:12px;font-weight:500;">分钟 · v${snap.plan?.version || 0}</span></div></div>
      </div>

      <!-- Cognitive Long-Term Memory Panel -->
      <div class="card">
        <div class="card__title">
          <span>🧠 本地长期认知记忆（参与每次 AI 决策与排程）</span>
          <div style="display:flex;gap:6px;align-items:center;">
            ${!state.editingMemory
              ? `<button class="btn btn--sm btn--ghost" id="btn-edit-memory">编辑当前记忆文件</button>`
              : `<button class="btn btn--sm btn--primary" id="btn-save-memory">保存修改</button><button class="btn btn--sm btn--ghost" id="btn-cancel-memory">取消</button>`
            }
          </div>
        </div>
        <div class="pill-tabs" style="margin-bottom:10px;">
          ${memMeta.map((m) => `<button class="pill-tab ${m.key === curFileKey ? "active" : ""}" data-mem-tab="${esc(m.key)}">${m.label}</button>`).join("")}
        </div>
        <div style="font-size:11.5px;color:var(--ink-400);margin-bottom:8px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;">
          <span>本地路径：<code>${esc(curFile.path || ".astrometric/memory/" + curFileKey)}</code></span>
          ${curFile.updated_at ? `<span>最近更新：${esc(curFile.updated_at.replace("T", " "))}</span>` : ""}
        </div>
        ${state.editingMemory
          ? `<textarea class="memory-editor" id="memory-editor-ta">${esc(curFile.content)}</textarea>`
          : `<div class="md" style="padding:10px 12px;background:var(--paper-50);border:1px solid var(--border);border-radius:8px;font-size:12.8px;">${renderMarkdown(curFile.content)}</div>`
        }
      </div>

      <!-- Subject Mastery Deep Breakdown -->
      <div class="card">
        <div class="card__title">📊 学科掌握度与实测进展</div>
        ${
          subjects.length
            ? subjects.map((s) => {
                const tot = Math.max(1, s.node_count);
                const mPct = Math.round((s.stats.mastered / tot) * 100);
                const lPct = Math.round((s.stats.learning / tot) * 100);
                const wPct = Math.round((s.stats.weak / tot) * 100);
                return `
                <div style="padding:10px 0;border-bottom:1px solid var(--border);">
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap;">
                    <div style="display:flex;align-items:center;gap:7px;">
                      <span class="sb-project-dot" style="background:${esc(s.color_token)}"></span>
                      <strong>${esc(s.name)}</strong>
                      <span class="badge badge--unknown">${evMap[s.evidence_basis] || "通用参考"}</span>
                      <span style="font-size:12px;color:var(--ink-500);">考日 ${esc(s.exam_date)}（剩 ${s.days_left} 天）</span>
                    </div>
                    <button class="btn btn--sm btn--secondary" data-enter-proj="${esc(s.id)}">进入项目 →</button>
                  </div>
                  <div class="progress-bar" style="height:8px;display:flex;">
                    <div style="width:${mPct}%;background:var(--ok);"></div>
                    <div style="width:${lPct}%;background:var(--cobalt-500);"></div>
                    <div style="width:${wPct}%;background:var(--warn);"></div>
                  </div>
                  <div style="font-size:11.5px;color:var(--ink-500);margin-top:5px;display:flex;gap:12px;flex-wrap:wrap;">
                    <span style="color:var(--ok);">● 已掌握 ${s.stats.mastered}</span>
                    <span style="color:var(--cobalt-600);">● 学习中 ${s.stats.learning}</span>
                    <span style="color:var(--warn);">● 薄弱 ${s.stats.weak}</span>
                    <span>● 未知 ${s.stats.unknown}</span>
                    <span>· 独立实测 ${s.stats.independent_tested}/${s.node_count}</span>
                    <span>· 已学 ${s.stats.total_minutes_logged}m</span>
                  </div>
                </div>`;
              }).join("")
            : `<p style="color:var(--ink-500);font-size:13px;">尚无学科项目。</p>`
        }
        ${overrides.length ? `<p style="margin-top:8px;font-size:12px;color:var(--warn);"><strong>特殊日期预算覆盖：</strong>${overrides.map(([d, m]) => `${d}: ${m} 分钟`).join(" · ")}</p>` : ""}
      </div>

      <div class="card">
        <div class="card__title">🕒 学习、测评与认知演变审计记录</div>
        ${
          events.length
            ? events.slice(0, 18).map((e) => `<div style="display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid var(--border);font-size:12px;"><span>${esc(e.event_date)} · ${esc(e.payload?.note || e.kind)} ${e.minutes ? `（+${e.minutes} 分钟）` : ""}</span><span style="color:var(--ink-400);">${esc(e.created_at.slice(11, 16))}</span></div>`).join("")
            : `<p style="color:var(--ink-500);font-size:12.5px;">暂无学习或测评记录。</p>`
        }
      </div>`;

    container.querySelectorAll("[data-mem-tab]").forEach((btn) => {
      btn.onclick = () => {
        state.activeMemoryFile = btn.dataset.memTab;
        state.editingMemory = false;
        renderActiveWindow();
      };
    });
    $("btn-edit-memory")?.addEventListener("click", () => { state.editingMemory = true; renderActiveWindow(); });
    $("btn-cancel-memory")?.addEventListener("click", () => { state.editingMemory = false; renderActiveWindow(); });
    $("btn-save-memory")?.addEventListener("click", async () => {
      const val = $("memory-editor-ta")?.value || "";
      try {
        const res = await api(`/api/memory/${encodeURIComponent(curFileKey)}?session_id=${encodeURIComponent(state.session?.id || "")}`, {
          method: "PUT",
          body: JSON.stringify({ content: val }),
        });
        state.editingMemory = false;
        applySnapshot(res.snapshot);
        showToast(`已保存本地记忆文件 ${curFileKey}`);
      } catch (err) {
        showToast(err.message, 4500);
      }
    });
    container.querySelectorAll("[data-enter-proj]").forEach((btn) => {
      btn.onclick = () => switchToScope(btn.dataset.enterProj);
    });
  }

  // ---------- File Upload (Multi-file + Smart Subject Targeting) ----------
  function triggerUploadForSubject(subjectId = null) {
    state.uploadTargetSubjectId = subjectId || state.projectScope || null;
    $("file-input").click();
  }

  function renderUploadChips() {
    const bar = $("upload-chip-bar");
    if (!state.pendingAttachments.length) { bar.hidden = true; bar.innerHTML = ""; return; }
    bar.hidden = false;
    bar.innerHTML = state.pendingAttachments
      .map((a, idx) => `<span class="upload-chip">📎 ${esc(a.title)} (${a.chars}字) <button type="button" data-rm-att="${idx}">✕</button></span>`)
      .join("");
    bar.querySelectorAll("[data-rm-att]").forEach((b) => {
      b.onclick = () => { state.pendingAttachments.splice(Number(b.dataset.rmAtt), 1); renderUploadChips(); };
    });
  }

  async function handleFilesSelected(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    const targetSubj = state.uploadTargetSubjectId || state.projectScope || "";
    state.uploadTargetSubjectId = null;

    for (const file of files) {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("session_id", state.session?.id || "");
      fd.append("subject_id", targetSubj);
      showToast(`正在解析上传文件「${file.name}」…`);
      try {
        const resp = await fetch(appUrl("/api/upload"), { method: "POST", body: fd });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || "上传失败");
        state.pendingAttachments.push({ title: data.source.title, chars: data.char_count });
        renderUploadChips();
        applySnapshot(data.snapshot);
        showToast(`已导入《${data.source.title}》（${data.char_count} 字），发送消息或在「资料题库」点击一键解析`, 4200);
      } catch (err) {
        showToast(`《${file.name}》导入失败：${err.message}`, 5500);
      }
    }
  }

  // ---------- Modals & 2-Step Onboarding ----------
  function syncOnboardingGate() {
    const cfg = state.modelConfig || {};
    const needStep1 = !state.consentAccepted;
    const needStep2 = state.consentAccepted && !cfg.verified;
    const overlay = $("consent-overlay");
    if (!needStep1 && !needStep2) {
      overlay.hidden = true;
      return;
    }
    overlay.hidden = false;
    $("onboard-step-1").hidden = !needStep1;
    $("onboard-step-2").hidden = !needStep2;
    if (needStep2) {
      $("ob-base-url").value = cfg.base_url || "";
      $("ob-model").value = cfg.model || "";
      $("ob-api-key").value = "";
      const hint = $("ob-key-hint");
      if (cfg.key_masked) {
        hint.textContent = `🔐 检测到本机已加密保存的密钥（${cfg.key_masked}），可直接测试连接或输入新密钥覆盖。`;
        hint.hidden = false;
        $("ob-api-key").required = false;
      } else {
        hint.hidden = true;
        $("ob-api-key").required = true;
      }
      $("ob-test-status").hidden = true;
    }
  }

  async function openSettingsModal() {
    const cfg = await api("/api/settings/model");
    state.modelConfig = cfg;
    $("settings-status-box").textContent = cfg.configured
      ? `${cfg.verified ? "✓ 已连通验证" : "未验证"} · 模型：${cfg.model} · ${cfg.storage_label || "加密存储"} (${cfg.key_masked})`
      : "尚未接入云端模型接口，请填入您的 Base URL、模型名称与 API Key 并测试连通。";
    $("cfg-base-url").value = cfg.base_url || "";
    $("cfg-model").value = cfg.model || "";
    $("cfg-api-key").value = "";
    $("settings-test-result").hidden = true;
    $("settings-modal").hidden = false;
  }

  function autoResizeInput() {
    const ta = $("chat-input");
    ta.style.height = "auto";
    ta.style.height = Math.min(ta.scrollHeight, 140) + "px";
  }

  async function bootstrap(sessionId = null) {
    const effectiveSessionId = sessionId || loadPref("lastSessionId", null);
    const qs = effectiveSessionId ? `?session_id=${encodeURIComponent(effectiveSessionId)}` : "";
    const data = await api(`/api/bootstrap${qs}`);
    state.session = data.session;
    if (data.session?.id) savePref("lastSessionId", data.session.id);
    state.messages = data.messages || [];
    state.modelConfig = data.model_config;
    state.projectScope = data.session?.project_subject_id || null;
    if (state.projectScope) state.activeSubjectId = state.projectScope;
    const consent = data.consent || data.snapshot?.consent || { accepted: false };
    state.consentAccepted = Boolean(consent.accepted);
    syncOnboardingGate();
    setWorkspaceOpen(hasAnyArtifacts(data.snapshot) ? true : state.workspaceOpen);
    applySnapshot(data.snapshot);
    renderChatMessages();
  }

  function initEvents() {
    $("btn-accept-consent")?.addEventListener("click", async () => {
      const btn = $("btn-accept-consent");
      btn.disabled = true;
      try {
        await api("/api/consent/accept", { method: "POST" });
        state.consentAccepted = true;
        syncOnboardingGate();
        if (!state.modelConfig?.verified) {
          $("ob-base-url")?.focus();
        } else {
          $("chat-input")?.focus();
        }
      } catch (err) {
        showToast(err.message, 4500);
        btn.disabled = false;
      }
    });

    $("onboard-model-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("btn-ob-verify");
      const statusEl = $("ob-test-status");
      btn.disabled = true;
      btn.textContent = "正在发送连通性测试请求…";
      statusEl.hidden = false;
      statusEl.style.color = "var(--cobalt-700)";
      statusEl.textContent = "⏳ 正在向您填写的模型接口发送轻量测试请求，请稍候…";
      try {
        const res = await api("/api/settings/model/test", {
          method: "POST",
          body: JSON.stringify({
            base_url: $("ob-base-url").value.trim(),
            model: $("ob-model").value.trim(),
            api_key: $("ob-api-key").value.trim() || null,
          }),
        });
        state.modelConfig = res.model_config;
        statusEl.style.color = "var(--ok)";
        statusEl.textContent = `✓ 接口连通成功（响应 ${res.latency_ms}ms，模型 ${res.response_model}），密钥已通过 ${res.model_config?.storage_label || "加密方式"}保存！`;
        renderTopbar();
        setTimeout(() => {
          syncOnboardingGate();
          $("chat-input")?.focus();
        }, 700);
      } catch (err) {
        statusEl.style.color = "var(--danger)";
        statusEl.textContent = `✕ 连通测试未通过：${err.message}`;
        btn.disabled = false;
        btn.textContent = "测试连接并进入工作台";
      }
    });

    $("chat-form").addEventListener("submit", (e) => { e.preventDefault(); sendMessage($("chat-input").value); });
    $("chat-input").addEventListener("input", autoResizeInput);
    $("chat-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendMessage($("chat-input").value); }
    });

    $("btn-attach").addEventListener("click", () => triggerUploadForSubject(state.projectScope));
    $("file-input").addEventListener("change", (e) => {
      const list = e.target.files;
      handleFilesSelected(list);
      e.target.value = "";
    });

    // Sidebar & Workspace Toggles
    $("btn-toggle-sidebar").addEventListener("click", () => document.body.classList.toggle("sidebar-collapsed"));
    $("btn-toggle-workspace").addEventListener("click", () => {
      setWorkspaceOpen(!state.workspaceOpen, { byUser: true });
      renderDockAndSidebarModules();
      if (state.workspaceOpen) renderActiveWindow();
    });
    $("btn-close-workspace").addEventListener("click", () => {
      setWorkspaceOpen(false, { byUser: true });
      renderDockAndSidebarModules();
    });
    $("btn-pin-window").addEventListener("click", () => {
      state.windowPinned = !state.windowPinned;
      savePref("windowPinned", state.windowPinned);
      renderTopbar();
      showToast(state.windowPinned ? "已锁定当前窗口：AI 更新其他模块时不会切走" : "已恢复跟随 AI 自动展示最新窗口");
    });

    // Global scope + New chat + Rename
    $("btn-scope-global").addEventListener("click", () => switchToScope(null));
    $("btn-new-chat-sidebar").addEventListener("click", () => createNewConversation(state.projectScope));
    $("btn-new-chat-top").addEventListener("click", () => createNewConversation(state.projectScope));
    $("btn-rename-chat").addEventListener("click", async () => {
      if (!state.session) return;
      const name = prompt("重命名当前对话：", state.session.title);
      if (!name || !name.trim()) return;
      const res = await api(`/api/sessions/${state.session.id}`, {
        method: "PATCH",
        body: JSON.stringify({ title: name.trim() }),
      });
      state.session = res.session;
      applySnapshot(res.snapshot);
    });

    // Fixed Sidebar Module Entries & Right Dock Tabs
    document.querySelectorAll("[data-open-window]").forEach((btn) => {
      btn.addEventListener("click", () => openWorkspaceWindow(btn.dataset.openWindow));
    });
    document.querySelectorAll(".dock-tab").forEach((btn) => {
      btn.addEventListener("click", () => openWorkspaceWindow(btn.dataset.window));
    });

    // Add Subject Project Modal
    $("btn-add-subject-modal").addEventListener("click", () => {
      const def = new Date(Date.now() + 14 * 86400000).toISOString().slice(0, 10);
      $("subj-date").value = def;
      $("subj-name").value = "";
      $("subject-modal").hidden = false;
      $("subj-name").focus();
    });
    $("subject-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api("/api/subjects", {
          method: "POST",
          body: JSON.stringify({
            name: $("subj-name").value.trim(),
            exam_date: $("subj-date").value,
            target_goal: $("subj-goal").value,
            foundation_level: $("subj-level").value,
          }),
        });
        $("subject-modal").hidden = true;
        state.session = res.session;
        state.messages = [];
        state.projectScope = res.subject.id;
        state.activeSubjectId = res.subject.id;
        applySnapshot(res.snapshot);
        renderChatMessages();
        showToast(`已创建学科项目《${res.subject.name}》`);
      } catch (err) {
        showToast(err.message, 4500);
      }
    });

    // Settings Modal (Live Connection Test + Windows DPAPI Save)
    $("btn-model-settings").addEventListener("click", openSettingsModal);
    $("settings-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("btn-settings-test-save");
      const resBox = $("settings-test-result");
      btn.disabled = true;
      btn.textContent = "测试连接中…";
      resBox.hidden = false;
      resBox.style.color = "var(--cobalt-700)";
      resBox.textContent = "⏳ 正在校验模型接口连通性…";
      try {
        const res = await api("/api/settings/model/test", {
          method: "POST",
          body: JSON.stringify({
            base_url: $("cfg-base-url").value.trim(),
            model: $("cfg-model").value.trim(),
            api_key: $("cfg-api-key").value.trim() || null,
          }),
        });
        state.modelConfig = res.model_config;
        renderTopbar();
        syncOnboardingGate();
        resBox.style.color = "var(--ok)";
        resBox.textContent = `✓ 连通成功（${res.latency_ms}ms），已通过 ${res.model_config?.storage_label || "加密方式"}保存！`;
        setTimeout(() => { $("settings-modal").hidden = true; }, 650);
        showToast("模型接口已校验连通并加密保存");
      } catch (err) {
        resBox.style.color = "var(--danger)";
        resBox.textContent = `✕ 连接失败：${err.message}`;
      } finally {
        btn.disabled = false;
        btn.textContent = "测试连接并保存";
      }
    });

    // Reset all
    $("btn-reset-all").addEventListener("click", async () => {
      if (!confirm("确定清空全部学科项目、知识地图、计划、测评与对话历史吗？")) return;
      const res = await api("/api/workspace/reset", { method: "POST" });
      state.session = res.session;
      state.messages = [];
      state.projectScope = null;
      state.activeSubjectId = null;
      state.activeNodeId = null;
      state.activeBatchId = null;
      state.draftAnswers = {};
      savePref("draftAnswers", {});
      setWorkspaceOpen(false, { byUser: true });
      applySnapshot(res.snapshot);
      renderChatMessages();
      showToast("工作区已重置");
    });

    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => { $(btn.dataset.closeModal).hidden = true; });
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    initEvents();
    bootstrap().catch((err) => showToast(`初始化失败：${err.message}`, 6000));
  });
})();
