/** Modular entrypoint for the MCP Remedy local control plane. */

import { initToken, postJson, setRevision } from "./api.js";
import { renderDiagnostics } from "./components/diagnostics.js";
import { renderInspector } from "./components/session_inspector.js";
import { renderMatrix } from "./components/matrix.js";
import { closeModal, el, esc, formatNum, openModal, showToast } from "./dom.js";
import { getLang, initLang, t, toggleLang } from "./i18n.js";
import { initTheme, store, toggleTheme } from "./state.js";

function renderTopbar() {
  const data = store.data;
  el("version-badge").textContent = "v" + data.version;
  el("updated-at").textContent = data.updated || "";

  const badges = [];
  if (data.demo) badges.push(`<span class="pill warn">${esc(t("demoMode"))}</span>`);
  else if (data.allowWrites) badges.push(`<span class="pill accent">${esc(t("writesOn"))}</span>`);
  else badges.push(`<span class="pill">${esc(t("readOnly"))}</span>`);
  if (data.allowProbes) badges.push(`<span class="pill ok">${esc(t("probesOn"))}</span>`);
  el("mode-badges").innerHTML = badges.join("");

  const probeBtn = el("btn-probe");
  probeBtn.hidden = !data.allowProbes;
  probeBtn.textContent = t("runProbes");
  el("btn-refresh").textContent = t("refresh");
  el("btn-lang").textContent = getLang() === "zh" ? "EN" : "中文";
  el("btn-theme").textContent = document.documentElement.dataset.theme === "dark" ? "☀" : "☾";

  const banner = el("demo-banner");
  banner.hidden = !data.demo;
  banner.textContent = t("demoBanner");
}

function renderKpis() {
  const data = store.data;
  const errCount = (data.issues || []).filter((i) => i.severity === "error").length;
  const warnCount = (data.issues || []).filter((i) => i.severity === "warning").length;
  const tok = data.tokens || { total: 0, budget: 12000 };
  const activeSessions = (data.sessions || []).filter((s) => s.alive).length
    + (store.inspector.session?.alive && !(data.sessions || []).length ? 1 : 0);

  el("kpi-strip").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">${esc(t("kpiClients"))}</div>
      <div class="kpi-value">${data.ids?.length || 0}</div>
      <div class="kpi-sub">${data.matrix?.rows?.length || 0} ${esc(t("serversTotal"))}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${esc(t("kpiActive"))}</div>
      <div class="kpi-value">${data.active || 0}</div>
      <div class="kpi-sub">${esc(t("enabledEntries"))}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${esc(t("kpiIssues"))}</div>
      <div class="kpi-value">${(data.issues || []).length}</div>
      <div class="kpi-sub">${errCount} ${esc(t("errors"))} · ${warnCount} ${esc(t("warnings"))}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${esc(t("kpiTokens"))}</div>
      <div class="kpi-value">${esc(formatNum(tok.total))}</div>
      <div class="kpi-sub">${esc(t("budget"))}: ${esc(formatNum(tok.budget))}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${esc(t("kpiSessions"))}</div>
      <div class="kpi-value">${activeSessions}</div>
      <div class="kpi-sub">${esc(data.allowProbes ? t("persistentPool") : t("probesOff"))}</div>
    </div>
  `;
}

function renderTabs() {
  const labels = {
    matrix: t("tabMatrix"),
    inspector: t("tabInspector"),
    diagnostics: t("tabDiagnostics"),
  };
  for (const btn of document.querySelectorAll(".tab")) {
    const id = btn.dataset.tab;
    btn.textContent = labels[id] || id;
    const active = store.tab === id;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  }
}

function onStateUpdated(nextState) {
  store.data = nextState;
  setRevision(nextState.revision);
  const ins = store.inspector;
  const stillAlive = (nextState.sessions || []).find(
    (s) => s.alive && s.config_index === ins.targetIndex && s.server === ins.serverName,
  );
  if (stillAlive) {
    ins.session = stillAlive;
  } else {
    ins.session = null;
    ins.tools = [];
    ins.resources = [];
    ins.prompts = [];
    ins.stderr = [];
  }
  ins.oauthByTarget = {};
  ins.oauthRevision = nextState.revision;
  store.diffRows = null;
  store.whyToolResult = null;
  render();
}

function render() {
  if (!store.data) return;
  renderTopbar();
  renderKpis();
  renderTabs();

  const ws = el("workspace");
  ws.innerHTML = "";
  if (store.tab === "matrix") {
    renderMatrix(ws, {
      onStateUpdated,
      onInspectServer: (clientIdx, serverName) => {
        if (store.inspector.targetIndex !== clientIdx || store.inspector.serverName !== serverName) {
          store.inspector.targetIndex = clientIdx;
          store.inspector.serverName = serverName;
          store.inspector.session = null;
          store.inspector.tools = [];
          store.inspector.resources = [];
          store.inspector.prompts = [];
          store.inspector.stderr = [];
          store.inspector.selectedTool = null;
          store.inspector.toolResult = null;
          store.inspector.resourceResult = null;
          store.inspector.promptResult = null;
        }
        store.tab = "inspector";
        render();
      },
    });
  } else if (store.tab === "inspector") {
    renderInspector(ws, { onRender: render });
  } else {
    renderDiagnostics(ws, { onRender: render });
  }
}

async function boot() {
  initLang();
  initTheme();
  if (!initToken()) {
    el("workspace").innerHTML = `<section class="panel"><div class="empty-state">${esc(t("openFromTerminal"))}</div></section>`;
    return;
  }

  for (const btn of document.querySelectorAll(".tab")) {
    btn.onclick = () => { store.tab = btn.dataset.tab; render(); };
  }
  el("btn-lang").onclick = () => { toggleLang(); render(); };
  el("btn-theme").onclick = () => { toggleTheme(); render(); };
  el("btn-refresh").onclick = async () => {
    try {
      const fresh = await postJson("/api/refresh");
      onStateUpdated(fresh);
      showToast(t("refreshedToast"));
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };
  el("btn-probe").onclick = () => {
    openModal(t("runProbes"), `<p>${esc(t("confirmProbeAll"))}</p>`, [
      { label: t("cancel"), onClick: closeModal },
      {
        label: t("runProbes"),
        variant: "primary",
        onClick: async () => {
          closeModal();
          try {
            const next = await postJson("/api/probe", { confirm: true });
            store.data = next;
            setRevision(next.revision);
            render();
            showToast(t("probesCompletedToast"));
          } catch (err) {
            showToast(err.message, { error: true });
          }
        },
      },
    ]);
  };

  try {
    const initial = await postJson("/api/state");
    store.data = initial;
    setRevision(initial.revision);
    render();
  } catch (err) {
    el("workspace").innerHTML = `<section class="panel"><div class="empty-state">${esc(err.message)}</div></section>`;
  }
}

boot();
