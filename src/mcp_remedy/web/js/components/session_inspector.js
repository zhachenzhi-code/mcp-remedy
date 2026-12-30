/** Persistent Session Inspector: Warm sessions, SchemaForm tools, Resources, Prompts, Stderr. */

import { postJson } from "../api.js";
import { closeModal, el, esc, openModal, showToast } from "../dom.js";
import { getLang, t } from "../i18n.js";
import { clientLabel, store } from "../state.js";
import { createSchemaForm } from "./schema_form.js";

function availableTargets() {
  const data = store.data;
  const targets = [];
  if (!data?.matrix) return targets;
  data.matrix.rows.forEach((row) => {
    data.matrix.clients.forEach((colKey, idx) => {
      const st = row.cells[colKey];
      if (st && st !== "-") {
        const cap = data.capabilities?.[idx]?.[row.server] || null;
        const canConnect = cap ? Boolean(cap.can_connect) : (st !== "disabled" && st !== "err");
        const suffix = canConnect ? "" : ` [${t("restrictedTag")}]`;
        targets.push({
          configIndex: idx,
          serverName: row.server,
          cap,
          canConnect,
          label: `${clientLabel(idx)} / ${row.server}${suffix}`,
        });
      }
    });
  });
  return targets;
}

function localizedCap(cap) {
  if (!cap) return { reason: "", nextStep: "" };
  const zh = getLang() === "zh";
  return {
    reason: zh ? (cap.reason_zh || cap.reason_en || "") : (cap.reason_en || ""),
    nextStep: zh ? (cap.next_step_zh || cap.next_step_en || "") : (cap.next_step_en || ""),
  };
}

function isRemoteTarget(configIndex, serverName) {
  const tr = store.data?.transports?.[configIndex]?.[serverName];
  return tr === "http" || tr === "sse";
}

export function renderInspector(container, { onRender }) {
  const data = store.data;
  const ins = store.inspector;

  if (!data.allowProbes) {
    container.innerHTML = `<section class="panel"><div class="empty-state">${esc(t("probesDisabledHint"))}</div></section>`;
    return;
  }

  const targets = availableTargets();
  const currentTarget = targets.find(
    (x) => x.configIndex === ins.targetIndex && x.serverName === ins.serverName,
  );
  if (!currentTarget) {
    const preferred = targets.find((x) => x.canConnect) || targets[0] || null;
    ins.targetIndex = preferred ? preferred.configIndex : null;
    ins.serverName = preferred ? preferred.serverName : null;
    ins.session = null;
    ins.tools = [];
    ins.toolsObservedAt = null;
    ins.toolsStale = false;
    ins.toolsLastError = null;
    ins.toolsRefresh = null;
    ins.resources = [];
    ins.prompts = [];
    ins.stderr = [];
    ins.selectedTool = null;
    ins.toolResult = null;
    ins.resourceResult = null;
    ins.promptResult = null;
  }

  const selectedTarget = targets.find(
    (x) => x.configIndex === ins.targetIndex && x.serverName === ins.serverName,
  ) || null;
  const canConnect = Boolean(selectedTarget && selectedTarget.canConnect);
  const selectedCap = selectedTarget?.cap || null;

  const targetKey = ins.targetIndex !== null && ins.serverName ? `${ins.targetIndex}::${ins.serverName}` : "";
  const isRemote = ins.targetIndex !== null && ins.serverName && isRemoteTarget(ins.targetIndex, ins.serverName);
  if (ins.oauthRevision !== data.revision) {
    ins.oauthByTarget = {};
    ins.oauthRevision = data.revision;
  }
  const oauthEntry = targetKey ? ins.oauthByTarget[targetKey] : null;
  if (isRemote && canConnect && !oauthEntry) {
    ins.oauthByTarget[targetKey] = { loading: true };
    postJson("/api/session/oauth/status", {
      config_index: ins.targetIndex,
      server_name: ins.serverName,
    }).then((res) => {
      ins.oauthByTarget[targetKey] = res;
      onRender();
    }).catch(() => {
      ins.oauthByTarget[targetKey] = { authenticated: false };
    });
  }

  const header = document.createElement("section");
  header.className = "panel";

  const optionsHtml = targets.map((item) => {
    const val = `${item.configIndex}::${item.serverName}`;
    const selected = item.configIndex === ins.targetIndex && item.serverName === ins.serverName;
    return `<option value="${esc(val)}" ${selected ? "selected" : ""}>${esc(item.label)}</option>`;
  }).join("");

  const sess = canConnect ? ins.session : null;
  const statelessTag = sess?.stateless ? ` · ${t("statelessBadge")}` : "";
  const statusPill = sess && sess.alive
    ? `<span class="pill ok mono">${esc(t("statusConnected"))} · ${esc(sess.protocol_version || "")}${esc(statelessTag)} · calls: ${sess.call_count} · tools: ${sess.tool_count}</span>`
    : (!canConnect && selectedTarget
      ? `<span class="pill warn mono">${esc(t("restrictedTag"))} · ${esc(selectedCap?.reason_code || "blocked")}</span>`
      : `<span class="pill mono">${esc(t("statusDisconnected"))}</span>`);

  const oauthAuthed = Boolean(oauthEntry && oauthEntry.authenticated);
  const oauthControls = isRemote && canConnect ? `
    <span class="pill ${oauthAuthed ? "ok" : ""} mono">${esc(oauthAuthed ? t("oauthSignedIn") : t("oauthNotSignedIn"))}</span>
    <button class="btn sm" id="ins-oauth-login">${esc(t("oauthLogin"))}</button>
    ${oauthAuthed ? `<button class="btn sm danger" id="ins-oauth-logout">${esc(t("oauthLogout"))}</button>` : ""}
  ` : "";

  const capInfo = localizedCap(selectedCap);
  const blockedBanner = !canConnect && selectedTarget ? `
    <div class="banner" id="ins-blocked-banner" style="margin-top:10px;">
      <strong>${esc(capInfo.reason || t("restrictedTag"))}</strong>
      ${capInfo.nextStep ? `<div class="small" style="margin-top:4px;">${esc(t("nextStepLabel"))}: ${esc(capInfo.nextStep)}</div>` : ""}
    </div>
  ` : "";

  header.innerHTML = `
    <div class="toolbar" style="margin-bottom:0;">
      <div class="toolbar-group" style="flex:1;min-width:260px;">
        <select id="ins-target" style="max-width:340px;">${optionsHtml || `<option value="">—</option>`}</select>
        ${statusPill}
        ${oauthControls}
      </div>
      <div class="toolbar-group">
        <button class="btn sm primary" id="ins-connect" ${canConnect ? "" : "disabled"} title="${esc(canConnect ? t("connect") : capInfo.reason)}">${esc(t("connect"))}</button>
        <button class="btn sm" id="ins-restart" ${sess && canConnect ? "" : "disabled"}>${esc(t("restart"))}</button>
        <button class="btn sm" id="ins-ping" ${sess && canConnect ? "" : "disabled"}>${esc(t("ping"))}</button>
        <button class="btn sm danger" id="ins-disconnect" ${sess ? "" : "disabled"}>${esc(t("disconnect"))}</button>
      </div>
    </div>
    ${blockedBanner}
  `;
  container.appendChild(header);

  const selectEl = header.querySelector("#ins-target");
  if (selectEl) {
    selectEl.onchange = () => {
      const [idxStr, ...rest] = selectEl.value.split("::");
      ins.targetIndex = Number(idxStr);
      ins.serverName = rest.join("::");
      ins.session = null;
      ins.tools = [];
      ins.toolsObservedAt = null;
      ins.toolsStale = false;
      ins.toolsLastError = null;
      ins.toolsRefresh = null;
      ins.resources = [];
      ins.prompts = [];
      ins.stderr = [];
      ins.selectedTool = null;
      ins.toolResult = null;
      ins.resourceResult = null;
      ins.promptResult = null;
      onRender();
    };
  }

  async function doConnect(route) {
    if (ins.targetIndex === null || !ins.serverName) return;
    try {
      const res = await postJson(route, {
        confirm: true,
        config_index: ins.targetIndex,
        server_name: ins.serverName,
      });
      ins.session = res.session;
      ins.tools = res.tools || [];
      ins.toolsObservedAt = res.tools_observed_at || res.session?.tools_observed_at || null;
      ins.toolsStale = Boolean(res.tools_stale);
      ins.toolsLastError = res.tools_last_error || null;
      ins.toolsRefresh = null;
      ins.resources = res.resources || [];
      ins.prompts = res.prompts || [];
      ins.stderr = res.stderr || [];
      ins.selectedTool = ins.tools[0]?.tool_name || null;
      ins.toolResult = null;
      ins.resourceResult = null;
      ins.promptResult = null;
      showToast(`Connected to ${ins.serverName} (${ins.tools.length} tools)`);
      onRender();
    } catch (err) {
      showToast(err.message, { error: true });
    }
  }

  header.querySelector("#ins-connect").onclick = () => {
    openModal(t("connect"), `<p>${esc(t("confirmLiveConnect"))}</p><p class="mono small muted">${esc(clientLabel(ins.targetIndex))} / ${esc(ins.serverName)}</p>`, [
      { label: t("cancel"), onClick: closeModal },
      { label: t("connect"), variant: "primary", onClick: () => { closeModal(); doConnect("/api/session/connect"); } },
    ]);
  };
  header.querySelector("#ins-restart").onclick = () => doConnect("/api/session/restart");
  header.querySelector("#ins-disconnect").onclick = async () => {
    try {
      await postJson("/api/session/disconnect", {
        config_index: ins.targetIndex,
        server_name: ins.serverName,
      });
      ins.session = null;
      ins.tools = [];
      ins.toolsObservedAt = null;
      ins.toolsStale = false;
      ins.toolsLastError = null;
      ins.toolsRefresh = null;
      ins.resources = [];
      ins.prompts = [];
      ins.stderr = [];
      showToast(t("disconnectedToast"));
      onRender();
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };
  const oauthLoginBtn = header.querySelector("#ins-oauth-login");
  if (oauthLoginBtn) {
    oauthLoginBtn.onclick = () => {
      const modalHtml = `
        <p>${esc(t("oauthConfirm"))}</p>
        <div class="form-grid" style="margin-top:8px;">
          <div class="field">
            <div class="field-label"><span>${esc(t("oauthClientId"))}</span></div>
            <input type="text" id="oauth-client-id" class="mono" autocomplete="off">
          </div>
          <div class="field">
            <div class="field-label"><span>${esc(t("oauthScopes"))}</span></div>
            <input type="text" id="oauth-scopes" class="mono" autocomplete="off">
          </div>
        </div>`;
      openModal(t("oauthLogin"), modalHtml, [
        { label: t("cancel"), onClick: closeModal },
        {
          label: t("oauthLogin"),
          variant: "primary",
          onClick: async () => {
            const clientId = el("oauth-client-id")?.value.trim() || undefined;
            const scopesRaw = el("oauth-scopes")?.value.trim() || "";
            const scopes = scopesRaw ? scopesRaw.split(/\s+/).filter(Boolean) : undefined;
            closeModal();
            try {
              const res = await postJson("/api/session/oauth/login", {
                confirm: true,
                config_index: ins.targetIndex,
                server_name: ins.serverName,
                ...(clientId ? { client_id: clientId } : {}),
                ...(scopes ? { scopes } : {}),
              });
              ins.oauthByTarget[targetKey] = res;
              ins.session = null;
              ins.tools = [];
              ins.toolsObservedAt = null;
              ins.toolsStale = false;
              ins.toolsLastError = null;
              ins.toolsRefresh = null;
              showToast(t("oauthSignedIn"));
              onRender();
            } catch (err) {
              showToast(err.message, { error: true });
            }
          },
        },
      ]);
    };
  }
  const oauthLogoutBtn = header.querySelector("#ins-oauth-logout");
  if (oauthLogoutBtn) {
    oauthLogoutBtn.onclick = async () => {
      try {
        const res = await postJson("/api/session/oauth/logout", {
          config_index: ins.targetIndex,
          server_name: ins.serverName,
        });
        ins.oauthByTarget[targetKey] = res;
        ins.session = null;
        ins.tools = [];
        ins.toolsObservedAt = null;
        ins.toolsStale = false;
        ins.toolsLastError = null;
        ins.toolsRefresh = null;
        showToast(t("oauthNotSignedIn"));
        onRender();
      } catch (err) {
        showToast(err.message, { error: true });
      }
    };
  }
  header.querySelector("#ins-ping").onclick = async () => {
    try {
      const res = await postJson("/api/session/stderr", {
        config_index: ins.targetIndex,
        server_name: ins.serverName,
        ping: true,
      });
      ins.stderr = res.stderr || [];
      if (res.session) ins.session = res.session;
      showToast(`Ping: ${res.ping_ms} ms`);
      onRender();
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };

  if (!sess) {
    const empty = document.createElement("section");
    empty.className = "panel";
    empty.innerHTML = `<div class="empty-state">${esc(t("selectTarget"))}</div>`;
    container.appendChild(empty);
    return;
  }

  const body = document.createElement("section");
  body.className = "panel";

  const subtabs = document.createElement("div");
  subtabs.className = "subtabs";
  for (const [id, label, count] of [
    ["tools", t("toolsTab"), ins.tools.length],
    ["resources", t("resourcesTab"), ins.resources.length],
    ["prompts", t("promptsTab"), ins.prompts.length],
    ["stderr", t("stderrTab"), ins.stderr.length],
  ]) {
    const b = document.createElement("button");
    b.className = "subtab" + (ins.subtab === id ? " active" : "");
    b.textContent = `${label} (${count})`;
    b.onclick = () => { ins.subtab = id; onRender(); };
    subtabs.appendChild(b);
  }
  body.appendChild(subtabs);

  if (ins.subtab === "tools") {
    renderToolsSubtab(body, ins, onRender);
  } else if (ins.subtab === "resources") {
    renderResourcesSubtab(body, ins, onRender);
  } else if (ins.subtab === "prompts") {
    renderPromptsSubtab(body, ins, onRender);
  } else {
    renderStderrSubtab(body, ins, onRender);
  }

  container.appendChild(body);
}

function renderToolsSubtab(body, ins, onRender) {
  const bar = document.createElement("div");
  bar.className = "toolbar";
  bar.style.marginBottom = "10px";
  const obsText = ins.toolsObservedAt
    ? `${t("toolsObservedAtLabel")}: ${ins.toolsObservedAt}`
    : "";
  const stalePill = ins.toolsStale
    ? `<span class="pill warn mono">STALE</span>`
    : "";
  bar.innerHTML = `
    <div class="toolbar-group">
      <button class="btn sm" id="ins-refresh-tools">${esc(t("refreshToolsBtn"))}</button>
      ${stalePill}
      ${obsText ? `<span class="small muted mono" id="ins-tools-observed">${esc(obsText)}</span>` : ""}
    </div>
  `;
  body.appendChild(bar);

  const refreshBtn = bar.querySelector("#ins-refresh-tools");
  refreshBtn.onclick = async () => {
    refreshBtn.disabled = true;
    refreshBtn.textContent = t("refreshingTools");
    try {
      const res = await postJson("/api/session/refresh-tools", {
        confirm: true,
        config_index: ins.targetIndex,
        server_name: ins.serverName,
      });
      ins.session = res.session || ins.session;
      ins.tools = res.tools || ins.tools;
      ins.toolsObservedAt = res.tools_observed_at || ins.toolsObservedAt;
      ins.toolsStale = Boolean(res.tools_stale);
      ins.toolsLastError = res.tools_last_error || null;
      ins.toolsRefresh = res.refresh || null;
      if (!ins.tools.some((x) => x.tool_name === ins.selectedTool)) {
        ins.selectedTool = ins.tools[0]?.tool_name || null;
      }
      if (res.refresh && res.refresh.ok === false) {
        showToast(t("toolsRefreshFailedToast"), { error: true });
      } else {
        showToast(t("toolsRefreshedToast"));
      }
      onRender();
    } catch (err) {
      if (err.reconnectRequired || err.reasonCode === "session_auth_changed") {
        ins.session = null;
        ins.tools = [];
        ins.toolsObservedAt = null;
        ins.toolsStale = false;
        ins.toolsLastError = null;
        ins.toolsRefresh = null;
        showToast(err.message, { error: true });
        onRender();
        return;
      }
      refreshBtn.disabled = false;
      refreshBtn.textContent = t("refreshToolsBtn");
      showToast(err.message, { error: true });
    }
  };

  if (ins.toolsStale) {
    const staleBox = document.createElement("div");
    staleBox.className = "banner";
    staleBox.id = "ins-tools-stale-banner";
    staleBox.style.marginBottom = "10px";
    staleBox.innerHTML = `
      <strong>${esc(t("toolsStaleBanner"))}</strong>
      ${ins.toolsLastError ? `<div class="small mono" style="margin-top:4px;">${esc(ins.toolsLastError)}</div>` : ""}
    `;
    body.appendChild(staleBox);
  }

  if (ins.toolsRefresh && ins.toolsRefresh.diff) {
    const ref = ins.toolsRefresh;
    const diff = ref.diff;
    const diffBox = document.createElement("div");
    diffBox.className = "schema-group";
    diffBox.id = "ins-tools-diff";
    diffBox.style.marginBottom = "10px";
    const tsRange = ref.previous_observed_at && ref.observed_at
      ? `${ref.previous_observed_at} → ${ref.observed_at}`
      : (ref.observed_at || "");
    let detailHtml = "";
    if (!diff.comparable) {
      detailHtml = `<div class="small muted">${esc(
        diff.reason === "first_observation" ? t("toolsDiffFirstObs") : (ref.error || diff.reason || ""),
      )}</div>`;
    } else if (!diff.changed) {
      detailHtml = `<div class="small muted">${esc(t("toolsDiffNoChange"))} (${esc(t("toolsDiffUnchanged"))}: ${(diff.unchanged || []).length})</div>`;
    } else {
      const addedPills = (diff.added || []).map((n) => `<span class="pill ok mono">+ ${esc(n)}</span>`).join(" ");
      const removedPills = (diff.removed || []).map((n) => `<span class="pill err mono">- ${esc(n)}</span>`).join(" ");
      const unchangedPills = (diff.unchanged || []).map((n) => `<span class="pill mono">= ${esc(n)}</span>`).join(" ");
      detailHtml = `
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px;">
          ${addedPills}
          ${removedPills}
          ${unchangedPills}
        </div>
        <div class="small muted mono" style="margin-top:4px;">
          ${esc(t("toolsDiffAdded"))}: ${(diff.added || []).length} ·
          ${esc(t("toolsDiffRemoved"))}: ${(diff.removed || []).length} ·
          ${esc(t("toolsDiffUnchanged"))}: ${(diff.unchanged || []).length}
        </div>
      `;
    }
    diffBox.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
        <strong>${esc(t("toolsDiffTitle"))}</strong>
        ${tsRange ? `<span class="small muted mono">${esc(tsRange)}</span>` : ""}
      </div>
      ${detailHtml}
    `;
    body.appendChild(diffBox);
  }

  if (!ins.tools.length) {
    body.insertAdjacentHTML("beforeend", `<div class="empty-state">${esc(t("noTools"))}</div>`);
    return;
  }
  const grid = document.createElement("div");
  grid.className = "split-grid";

  const list = document.createElement("div");
  list.className = "list-col";
  for (const tool of ins.tools) {
    const item = document.createElement("button");
    item.className = "list-item" + (ins.selectedTool === tool.tool_name ? " active" : "");
    item.innerHTML = `
      <span class="mono"><strong>${esc(tool.tool_name)}</strong></span>
      <span class="small muted">${esc(tool.description || "")}</span>
      <span class="small muted mono">${tool.tokens} tokens</span>
    `;
    item.onclick = () => {
      ins.selectedTool = tool.tool_name;
      ins.toolResult = null;
      onRender();
    };
    list.appendChild(item);
  }

  const right = document.createElement("div");
  const current = ins.tools.find((x) => x.tool_name === ins.selectedTool) || ins.tools[0];
  const draftKey = `${ins.targetIndex}::${ins.serverName}::${current.tool_name}`;
  right.innerHTML = `
    <div style="margin-bottom:10px;">
      <div class="mono" style="font-size:15px;font-weight:700;">${esc(current.tool_name)}</div>
      <div class="small muted">${esc(current.description || "")}</div>
    </div>
    <div id="schema-form-host"></div>
    <div style="margin-top:12px;display:flex;gap:8px;align-items:center;">
      <button class="btn primary" id="btn-run-tool" ${current.callable ? "" : "disabled"}>${esc(t("runTool"))}</button>
    </div>
    <div id="tool-result-host" style="margin-top:12px;"></div>
  `;

  grid.appendChild(list);
  grid.appendChild(right);
  body.appendChild(grid);

  const savedValue = Object.prototype.hasOwnProperty.call(ins.toolDrafts, draftKey)
    ? ins.toolDrafts[draftKey]
    : null;
  const savedMode = ins.toolModes[draftKey] || "form";
  const savedJsonDraft = Object.prototype.hasOwnProperty.call(ins.toolJsonDrafts, draftKey)
    ? ins.toolJsonDrafts[draftKey]
    : undefined;

  const formHandle = createSchemaForm(
    right.querySelector("#schema-form-host"),
    current.inputSchema,
    savedValue,
    {
      initialMode: savedMode,
      initialJsonDraft: savedJsonDraft,
      onChange: (nextVal, nextMode, nextJsonDraft) => {
        ins.toolDrafts[draftKey] = nextVal;
        ins.toolModes[draftKey] = nextMode;
        ins.toolJsonDrafts[draftKey] = nextJsonDraft;
      },
    },
  );

  right.querySelector("#btn-run-tool").onclick = async () => {
    let args;
    try {
      args = formHandle.getValue();
    } catch (err) {
      showToast(err.message, { error: true });
      return;
    }
    ins.toolDrafts[draftKey] = args;
    const btn = right.querySelector("#btn-run-tool");
    btn.disabled = true;
    try {
      const res = await postJson("/api/session/call", {
        confirm: true,
        config_index: ins.targetIndex,
        server_name: ins.serverName,
        tool_name: current.tool_name,
        arguments: args,
      });
      ins.toolResult = res;
      if (res.session) ins.session = res.session;
      if (res.stderr_lines) ins.stderr = res.stderr_lines;
      onRender();
    } catch (err) {
      btn.disabled = false;
      showToast(err.message, { error: true });
    }
  };

  if (ins.toolResult) {
    const r = ins.toolResult;
    const host = right.querySelector("#tool-result-host");
    const isInputRequired = r.resultType === "input_required";
    const pillClass = isInputRequired ? "warn" : (r.ok ? "ok" : "err");
    const pillText = isInputRequired ? t("inputRequired") : (r.ok ? "OK" : "ERROR");
    host.innerHTML = `
      <div style="margin-bottom:6px;display:flex;gap:8px;align-items:center;">
        <span class="pill ${pillClass}">${esc(pillText)}</span>
        <span class="mono small muted">${r.latency_ms} ms</span>
      </div>
      <pre class="code-box">${esc(JSON.stringify({
        resultType: r.resultType || undefined,
        error: r.error || undefined,
        message: r.message || undefined,
        elicitation: r.elicitation || undefined,
        inputSchema: r.inputSchema || undefined,
        content: r.content,
        structuredContent: r.structuredContent || undefined,
        stderr: r.stderr || undefined,
      }, null, 2))}</pre>
    `;
  }
}

function renderResourcesSubtab(body, ins, onRender) {
  if (!ins.resources.length) {
    body.insertAdjacentHTML("beforeend", `<div class="empty-state">${esc(t("noResources"))}</div>`);
    return;
  }
  const wrap = document.createElement("div");
  wrap.className = "form-grid";
  wrap.innerHTML = `
    <div class="table-wrap">
      <table>
        <thead><tr><th>${esc(t("colName"))}</th><th>URI</th><th>MIME</th><th></th></tr></thead>
        <tbody>
          ${ins.resources.map((r, i) => `
            <tr>
              <td><strong>${esc(r.name)}</strong></td>
              <td class="mono small">${esc(r.uri)}</td>
              <td class="mono small muted">${esc(r.mimeType || "—")}</td>
              <td><button class="btn sm" data-read-res="${i}">${esc(t("readResource"))}</button></td>
            </tr>`).join("")}
        </tbody>
      </table>
    </div>
    ${ins.resourceResult ? `<pre class="code-box">${esc(JSON.stringify(ins.resourceResult, null, 2))}</pre>` : ""}
  `;
  body.appendChild(wrap);
  for (const btn of wrap.querySelectorAll("[data-read-res]")) {
    btn.onclick = async () => {
      const target = ins.resources[+btn.dataset.readRes];
      try {
        ins.resourceResult = await postJson("/api/session/resource", {
          confirm: true,
          config_index: ins.targetIndex,
          server_name: ins.serverName,
          uri: target.uri,
        });
        onRender();
      } catch (err) {
        showToast(err.message, { error: true });
      }
    };
  }
}

function renderPromptsSubtab(body, ins, onRender) {
  if (!ins.prompts.length) {
    body.insertAdjacentHTML("beforeend", `<div class="empty-state">${esc(t("noPrompts"))}</div>`);
    return;
  }
  const wrap = document.createElement("div");
  wrap.className = "form-grid";
  for (const [idx, p] of ins.prompts.entries()) {
    const promptKey = `${ins.targetIndex}::${ins.serverName}::${p.name}`;
    const savedArgs = ins.promptDrafts[promptKey] || {};
    const card = document.createElement("div");
    card.className = "schema-group form-grid";
    const argFields = (p.arguments || []).map((a) => `
      <div class="field">
        <div class="field-label"><span class="mono">${esc(a.name)}</span>${a.required ? `<span class="pill err">${esc(t("required"))}</span>` : ""}</div>
        <input type="text" data-parg="${esc(a.name)}" value="${esc(savedArgs[a.name] || "")}" placeholder="${esc(a.description || "")}">
      </div>`).join("");
    card.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
        <div><strong class="mono">${esc(p.name)}</strong> <span class="small muted">${esc(p.description || "")}</span></div>
        <button class="btn sm primary" data-run-prompt="${idx}">${esc(t("getPrompt"))}</button>
      </div>
      ${argFields}
    `;
    for (const inp of card.querySelectorAll("[data-parg]")) {
      inp.oninput = () => {
        if (!ins.promptDrafts[promptKey]) ins.promptDrafts[promptKey] = {};
        ins.promptDrafts[promptKey][inp.dataset.parg] = inp.value;
      };
    }
    card.querySelector(`[data-run-prompt="${idx}"]`).onclick = async () => {
      const args = {};
      for (const inp of card.querySelectorAll("[data-parg]")) {
        if (inp.value) args[inp.dataset.parg] = inp.value;
      }
      ins.promptDrafts[promptKey] = { ...args };
      try {
        ins.promptResult = await postJson("/api/session/prompt", {
          confirm: true,
          config_index: ins.targetIndex,
          server_name: ins.serverName,
          prompt_name: p.name,
          arguments: args,
        });
        onRender();
      } catch (err) {
        showToast(err.message, { error: true });
      }
    };
    wrap.appendChild(card);
  }
  if (ins.promptResult) {
    const pre = document.createElement("pre");
    pre.className = "code-box";
    pre.textContent = JSON.stringify(ins.promptResult, null, 2);
    wrap.appendChild(pre);
  }
  body.appendChild(wrap);
}

function renderStderrSubtab(body, ins, onRender) {
  const bar = document.createElement("div");
  bar.className = "toolbar";
  bar.innerHTML = `<span class="small muted">${esc(t("stderrHint"))}</span><button class="btn sm" id="stderr-refresh">${esc(t("refresh"))}</button>`;
  body.appendChild(bar);

  const pre = document.createElement("pre");
  pre.className = "code-box";
  pre.textContent = ins.stderr.length ? ins.stderr.join("\n") : t("noStderr");
  body.appendChild(pre);

  bar.querySelector("#stderr-refresh").onclick = async () => {
    try {
      const res = await postJson("/api/session/stderr", {
        config_index: ins.targetIndex,
        server_name: ins.serverName,
      });
      ins.stderr = res.stderr || [];
      if (res.session) ins.session = res.session;
      onRender();
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };
}
