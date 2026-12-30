/** Visual Server Editor modal and unified two-stage preview/confirm workflow. */

import { postJson } from "../api.js";
import { closeModal, el, esc, openModal, showToast } from "../dom.js";
import { t } from "../i18n.js";
import { clientLabel, store } from "../state.js";

function formatSnapshot(obj) {
  if (!obj) return "— (removed / none)";
  return JSON.stringify(obj, null, 2);
}

function changeBadgeClass(kind) {
  return { added: "ok", modified: "warn", removed: "err", unchanged: "" }[kind] || "";
}

function changeBadgeLabel(kind) {
  return {
    added: t("changeAdded"),
    modified: t("changeModified"),
    removed: t("changeRemoved"),
    unchanged: t("changeUnchanged"),
  }[kind] || kind;
}

function renderFieldChangesHtml(c) {
  const list = c.field_changes || [];
  if (!list.length) return "";
  const summary = c.change_summary;
  const rows = list.map((fc) => `
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:4px;">
      <span class="pill ${changeBadgeClass(fc.change)} mono">${esc(changeBadgeLabel(fc.change))}</span>
      <span class="mono"><strong>${esc(fc.field)}</strong></span>
      ${fc.note ? `<span class="small muted">${esc(fc.note)}</span>` : ""}
    </div>`).join("");
  const countPill = summary
    ? `<span class="pill mono">${summary.changed_count} changed · ${summary.unchanged} unchanged</span>`
    : "";
  return `
    <div class="schema-group" style="margin-bottom:8px;">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
        <strong class="small">${esc(t("fieldChangesTitle"))}</strong>
        ${countPill}
      </div>
      ${rows}
      <div class="small muted" style="margin-top:8px;">${esc(t("backupNotice"))} ${esc(t("reconnectNotice"))}</div>
    </div>`;
}

function renderPreviewHtml(changes) {
  return changes.map((c) => {
    if (c.stamp) {
      return `<p class="mono">${esc(t("restoreSnapshot"))} <strong>${esc(c.stamp)}</strong> (${esc(c.size)} ${esc(t("bytesUnit"))})</p>`;
    }
    if (c.code) {
      return `
        <div class="schema-group" style="margin-bottom:8px;">
          <div><span class="pill accent mono">${esc(c.code)}</span> <strong>${esc(c.server)}</strong> — ${esc(c.description)}</div>
          <div class="diff-grid" style="margin-top:6px;">
            <div><div class="small muted">${esc(t("before"))}</div><pre class="code-box">${esc(formatSnapshot(c.before))}</pre></div>
            <div><div class="small muted">${esc(t("after"))}</div><pre class="code-box">${esc(formatSnapshot(c.after))}</pre></div>
          </div>
        </div>`;
    }
    return `
      <div style="margin-bottom:10px;">
        <div style="margin-bottom:6px;"><strong>${esc(c.server)}</strong> ${c.updated_fields?.length ? `<span class="pill mono">${esc(c.updated_fields.join(", "))}</span>` : ""}</div>
        ${renderFieldChangesHtml(c)}
        <div class="diff-grid">
          <div><div class="small muted">${esc(t("before"))}</div><pre class="code-box">${esc(formatSnapshot(c.before))}</pre></div>
          <div><div class="small muted">${esc(t("after"))}</div><pre class="code-box">${esc(formatSnapshot(c.after))}</pre></div>
        </div>
      </div>`;
  }).join("");
}

export async function reviewAndApply(route, title, params, onApplied) {
  if (store.busy) return;
  store.busy = true;
  try {
    const result = await postJson(route, { ...params, dry_run: true });
    if (!result.ticket) {
      openModal(title, `<div class="empty-state">${esc(t("noChanges"))}</div>`, [
        { label: t("close"), onClick: closeModal },
      ]);
      return;
    }
    const html = renderPreviewHtml(result.preview || [])
      + `<div id="modal-err" class="error-text"></div>`;
    openModal(title, html, [
      { label: t("cancel"), onClick: closeModal },
      {
        label: t("confirmApply"),
        variant: "primary",
        id: "btn-confirm-apply",
        onClick: async () => {
          const btn = el("btn-confirm-apply");
          if (btn) btn.disabled = true;
          try {
            const nextState = await postJson(route, {
              ticket: result.ticket,
              confirm: true,
            });
            closeModal();
            onApplied(nextState);
            showToast(t("savedUndo"));
          } catch (err) {
            if (btn) btn.disabled = false;
            const box = el("modal-err");
            if (box) box.textContent = err.message;
          }
        },
      },
    ]);
  } catch (err) {
    showToast(err.message, { error: true });
  } finally {
    store.busy = false;
  }
}

export async function openServerEditor(targetIdx, rowIdx, onApplied) {
  if (store.busy) return;
  store.busy = true;
  let info;
  try {
    info = await postJson("/api/edit-spec", { target: targetIdx, row: rowIdx });
  } catch (err) {
    showToast(err.message, { error: true });
    store.busy = false;
    return;
  }
  store.busy = false;

  const spec = info.spec;
  const origTransport = spec.transport === "unknown" ? "stdio" : spec.transport;
  const state = {
    transport: origTransport,
    command: spec.command || "",
    args: [...(spec.args || [])],
    url: spec.url || "",
    cwd: spec.cwd || "",
    existingEnv: (spec.env_keys || []).map((k) => ({ key: k, value: "", changed: false, remove: false })),
    newEnv: [],
    existingHeaders: (spec.header_keys || []).map((k) => ({ key: k, value: "", changed: false, remove: false })),
    newHeaders: [],
  };

  function buildPatch() {
    const patch = {};
    const isStdio = state.transport === "stdio";
    const wasStdio = origTransport === "stdio";

    if (state.transport !== origTransport) {
      patch.transport = state.transport;
    }

    if (isStdio) {
      if (!wasStdio && spec.url) patch.clear_url = true;
      if (state.command.trim() !== (spec.command || "")) {
        patch.command = state.command.trim();
      }
      const origArgs = spec.args || [];
      if (JSON.stringify(state.args) !== JSON.stringify(origArgs)) {
        if (state.args.length === 0) patch.clear_args = true;
        else patch.args = state.args;
      }
    } else {
      if (wasStdio && spec.command) patch.clear_command = true;
      if (state.url.trim() !== (spec.url || "")) {
        patch.url = state.url.trim();
      }
    }

    if (state.cwd.trim() !== (spec.cwd || "")) {
      if (state.cwd.trim() === "") patch.clear_cwd = true;
      else patch.cwd = state.cwd.trim();
    }

    const setEnv = {};
    const unsetEnv = [];
    for (const row of state.existingEnv) {
      if (row.remove) unsetEnv.push(row.key);
      else if (row.changed) setEnv[row.key] = row.value;
    }
    for (const row of state.newEnv) {
      if (row.key.trim()) setEnv[row.key.trim()] = row.value;
    }
    if (Object.keys(setEnv).length) patch.set_env = setEnv;
    if (unsetEnv.length) patch.unset_env = unsetEnv;

    const setHeaders = {};
    const unsetHeaders = [];
    for (const row of state.existingHeaders) {
      if (row.remove) unsetHeaders.push(row.key);
      else if (row.changed) setHeaders[row.key] = row.value;
    }
    for (const row of state.newHeaders) {
      if (row.key.trim()) setHeaders[row.key.trim()] = row.value;
    }
    if (Object.keys(setHeaders).length) patch.set_headers = setHeaders;
    if (unsetHeaders.length) patch.unset_headers = unsetHeaders;

    return patch;
  }

  function renderBody() {
    const body = el("modal-body");
    if (!body) return;
    const isStdio = state.transport === "stdio";

    body.innerHTML = `
      <div class="form-grid">
        <div class="field">
          <div class="field-label"><span>${esc(t("transport"))}</span><span class="pill mono">${esc(info.config_format)}</span></div>
          <select id="ed-transport">
            <option value="stdio" ${state.transport === "stdio" ? "selected" : ""}>stdio</option>
            <option value="http" ${state.transport === "http" ? "selected" : ""}>http</option>
            <option value="sse" ${state.transport === "sse" ? "selected" : ""}>sse</option>
          </select>
        </div>

        ${isStdio ? `
          <div class="field">
            <div class="field-label"><span>${esc(t("command"))}</span></div>
            <input type="text" id="ed-command" class="mono" value="${esc(state.command)}" autocomplete="off">
          </div>
          <div class="field">
            <div class="field-label"><span>${esc(t("args"))}</span><button type="button" class="btn sm" id="ed-add-arg">${esc(t("addArg"))}</button></div>
            <div class="kv-list" id="ed-args-list"></div>
          </div>
        ` : `
          <div class="field">
            <div class="field-label"><span>${esc(t("url"))}</span></div>
            <input type="url" id="ed-url" class="mono" value="${esc(state.url)}" placeholder="https://example.com/mcp" autocomplete="off">
          </div>
        `}

        <div class="field">
          <div class="field-label"><span>${esc(t("cwd"))}</span></div>
          <input type="text" id="ed-cwd" class="mono" value="${esc(state.cwd)}" placeholder="${esc(t("optional"))}" autocomplete="off">
        </div>

        <div class="field">
          <div class="field-label"><span>${esc(t("envVars"))}</span><button type="button" class="btn sm" id="ed-add-env">${esc(t("addEnv"))}</button></div>
          <div class="kv-list" id="ed-env-list"></div>
        </div>

        ${!isStdio ? `
          <div class="field">
            <div class="field-label"><span>${esc(t("headers"))}</span><button type="button" class="btn sm" id="ed-add-hdr">${esc(t("addHeader"))}</button></div>
            <div class="kv-list" id="ed-hdr-list"></div>
          </div>
        ` : ""}

        <div id="ed-error" class="error-text"></div>
      </div>
    `;

    el("ed-transport").onchange = (e) => {
      state.transport = e.target.value;
      renderBody();
    };
    if (isStdio) {
      el("ed-command").oninput = (e) => { state.command = e.target.value; };
      el("ed-add-arg").onclick = () => { state.args.push(""); renderBody(); };
      const argsList = el("ed-args-list");
      state.args.forEach((arg, idx) => {
        const row = document.createElement("div");
        row.className = "arg-row";
        row.innerHTML = `
          <input type="text" class="mono" value="${esc(arg)}" autocomplete="off">
          <button type="button" class="btn sm" title="Up" ${idx === 0 ? "disabled" : ""}>↑</button>
          <button type="button" class="btn sm" title="Down" ${idx === state.args.length - 1 ? "disabled" : ""}>↓</button>
          <button type="button" class="btn sm danger" title="Remove">✕</button>
        `;
        const [inp, up, down, del] = row.children;
        inp.oninput = (e) => { state.args[idx] = e.target.value; };
        up.onclick = () => { [state.args[idx - 1], state.args[idx]] = [state.args[idx], state.args[idx - 1]]; renderBody(); };
        down.onclick = () => { [state.args[idx + 1], state.args[idx]] = [state.args[idx], state.args[idx + 1]]; renderBody(); };
        del.onclick = () => { state.args.splice(idx, 1); renderBody(); };
        argsList.appendChild(row);
      });
    } else {
      el("ed-url").oninput = (e) => { state.url = e.target.value; };
    }
    el("ed-cwd").oninput = (e) => { state.cwd = e.target.value; };

    const renderKeyMap = (containerId, existingArr, newArr) => {
      const box = el(containerId);
      if (!box) return;
      existingArr.forEach((item) => {
        const row = document.createElement("div");
        row.className = "kv-row";
        row.innerHTML = `
          <input type="text" class="mono" value="${esc(item.key)}" disabled>
          <input type="text" class="mono" placeholder="${esc(t("maskedExisting"))}" value="${esc(item.changed ? item.value : "")}" ${item.remove ? "disabled" : ""} autocomplete="off">
          <button type="button" class="btn sm ${item.remove ? "" : "danger"}">${esc(item.remove ? t("keepKey") : t("removeKey"))}</button>
        `;
        const [, valInput, toggleBtn] = row.children;
        valInput.oninput = (e) => {
          item.value = e.target.value;
          item.changed = true;
        };
        toggleBtn.onclick = () => {
          item.remove = !item.remove;
          renderBody();
        };
        box.appendChild(row);
      });
      newArr.forEach((item, idx) => {
        const row = document.createElement("div");
        row.className = "kv-row";
        row.innerHTML = `
          <input type="text" class="mono" placeholder="KEY" value="${esc(item.key)}" autocomplete="off">
          <input type="text" class="mono" placeholder="VALUE" value="${esc(item.value)}" autocomplete="off">
          <button type="button" class="btn sm danger">✕</button>
        `;
        const [kInput, vInput, delBtn] = row.children;
        kInput.oninput = (e) => { item.key = e.target.value; };
        vInput.oninput = (e) => { item.value = e.target.value; };
        delBtn.onclick = () => { newArr.splice(idx, 1); renderBody(); };
        box.appendChild(row);
      });
    };

    renderKeyMap("ed-env-list", state.existingEnv, state.newEnv);
    el("ed-add-env").onclick = () => { state.newEnv.push({ key: "", value: "" }); renderBody(); };
    if (!isStdio) {
      renderKeyMap("ed-hdr-list", state.existingHeaders, state.newHeaders);
      el("ed-add-hdr").onclick = () => { state.newHeaders.push({ key: "", value: "" }); renderBody(); };
    }
  }

  openModal(
    `${t("editServerTitle")} · ${spec.name} (${clientLabel(targetIdx)})`,
    "",
    [
      { label: t("cancel"), onClick: closeModal },
      {
        label: t("previewChanges"),
        variant: "primary",
        onClick: async () => {
          const patch = buildPatch();
          if (!Object.keys(patch).length) {
            el("ed-error").textContent = t("noChanges");
            return;
          }
          await reviewAndApply(
            "/api/edit",
            `${t("edit")} · ${spec.name} (${clientLabel(targetIdx)})`,
            { target: targetIdx, row: rowIdx, patch },
            onApplied,
          );
        },
      },
    ],
  );
  renderBody();
}

export function openCreateServerModal(onApplied) {
  const targets = store.data?.targets || [];
  if (!targets.length) return;
  const state = {
    target: targets[0],
    name: "",
    transport: "stdio",
    command: "",
    args: [],
    url: "",
    cwd: "",
    env: [],
    headers: [],
  };

  function renderBody() {
    const body = el("modal-body");
    if (!body) return;
    const isStdio = state.transport === "stdio";
    body.innerHTML = `
      <div class="form-grid">
        <div class="field">
          <div class="field-label"><span>${esc(t("targetClient"))}</span></div>
          <select id="cr-target">
            ${targets.map((i) => `<option value="${i}" ${i === state.target ? "selected" : ""}>${esc(clientLabel(i))}</option>`).join("")}
          </select>
        </div>
        <div class="field">
          <div class="field-label"><span>${esc(t("serverName"))}</span></div>
          <input type="text" id="cr-name" class="mono" value="${esc(state.name)}" placeholder="${esc(t("serverNamePlaceholder"))}" autocomplete="off">
        </div>
        <div class="field">
          <div class="field-label"><span>${esc(t("transport"))}</span></div>
          <select id="cr-transport">
            <option value="stdio" ${state.transport === "stdio" ? "selected" : ""}>stdio</option>
            <option value="http" ${state.transport === "http" ? "selected" : ""}>http</option>
            <option value="sse" ${state.transport === "sse" ? "selected" : ""}>sse</option>
          </select>
        </div>
        ${isStdio ? `
          <div class="field">
            <div class="field-label"><span>${esc(t("command"))}</span></div>
            <input type="text" id="cr-command" class="mono" value="${esc(state.command)}" placeholder="npx / uvx / python" autocomplete="off">
          </div>
          <div class="field">
            <div class="field-label"><span>${esc(t("args"))}</span><button type="button" class="btn sm" id="cr-add-arg">${esc(t("addArg"))}</button></div>
            <div class="kv-list" id="cr-args-list"></div>
          </div>
        ` : `
          <div class="field">
            <div class="field-label"><span>${esc(t("url"))}</span></div>
            <input type="url" id="cr-url" class="mono" value="${esc(state.url)}" placeholder="https://example.com/mcp" autocomplete="off">
          </div>
        `}
        <div class="field">
          <div class="field-label"><span>${esc(t("cwd"))}</span></div>
          <input type="text" id="cr-cwd" class="mono" value="${esc(state.cwd)}" placeholder="${esc(t("optional"))}" autocomplete="off">
        </div>
        <div class="field">
          <div class="field-label"><span>${esc(t("envVars"))}</span><button type="button" class="btn sm" id="cr-add-env">${esc(t("addEnv"))}</button></div>
          <div class="kv-list" id="cr-env-list"></div>
        </div>
        ${!isStdio ? `
          <div class="field">
            <div class="field-label"><span>${esc(t("headers"))}</span><button type="button" class="btn sm" id="cr-add-hdr">${esc(t("addHeader"))}</button></div>
            <div class="kv-list" id="cr-hdr-list"></div>
          </div>
        ` : ""}
        <div id="cr-error" class="error-text"></div>
      </div>
    `;

    el("cr-target").onchange = (e) => { state.target = +e.target.value; };
    el("cr-name").oninput = (e) => { state.name = e.target.value; };
    el("cr-transport").onchange = (e) => { state.transport = e.target.value; renderBody(); };
    el("cr-cwd").oninput = (e) => { state.cwd = e.target.value; };
    if (isStdio) {
      el("cr-command").oninput = (e) => { state.command = e.target.value; };
      el("cr-add-arg").onclick = () => { state.args.push(""); renderBody(); };
      const list = el("cr-args-list");
      state.args.forEach((arg, idx) => {
        const row = document.createElement("div");
        row.className = "arg-row";
        row.innerHTML = `<input type="text" class="mono" value="${esc(arg)}" autocomplete="off"><button type="button" class="btn sm danger">✕</button>`;
        const [inp, del] = row.children;
        inp.oninput = (e) => { state.args[idx] = e.target.value; };
        del.onclick = () => { state.args.splice(idx, 1); renderBody(); };
        list.appendChild(row);
      });
    } else {
      el("cr-url").oninput = (e) => { state.url = e.target.value; };
    }

    const renderPairs = (boxId, arr) => {
      const box = el(boxId);
      if (!box) return;
      arr.forEach((item, idx) => {
        const row = document.createElement("div");
        row.className = "kv-row";
        row.innerHTML = `
          <input type="text" class="mono" placeholder="KEY" value="${esc(item.key)}" autocomplete="off">
          <input type="text" class="mono" placeholder="VALUE" value="${esc(item.value)}" autocomplete="off">
          <button type="button" class="btn sm danger">✕</button>
        `;
        const [kInp, vInp, del] = row.children;
        kInp.oninput = (e) => { item.key = e.target.value; };
        vInp.oninput = (e) => { item.value = e.target.value; };
        del.onclick = () => { arr.splice(idx, 1); renderBody(); };
        box.appendChild(row);
      });
    };
    renderPairs("cr-env-list", state.env);
    el("cr-add-env").onclick = () => { state.env.push({ key: "", value: "" }); renderBody(); };
    if (!isStdio) {
      renderPairs("cr-hdr-list", state.headers);
      el("cr-add-hdr").onclick = () => { state.headers.push({ key: "", value: "" }); renderBody(); };
    }
  }

  openModal(t("createServerTitle"), "", [
    { label: t("cancel"), onClick: closeModal },
    {
      label: t("previewChanges"),
      variant: "primary",
      onClick: async () => {
        const name = state.name.trim();
        if (!name) {
          el("cr-error").textContent = "Server name is required.";
          return;
        }
        const env = {};
        for (const item of state.env) {
          if (item.key.trim()) env[item.key.trim()] = item.value;
        }
        const headers = {};
        for (const item of state.headers) {
          if (item.key.trim()) headers[item.key.trim()] = item.value;
        }
        const payload = {
          target: state.target,
          name,
          transport: state.transport,
          ...(state.cwd.trim() ? { cwd: state.cwd.trim() } : {}),
          ...(Object.keys(env).length ? { env } : {}),
          ...(state.transport === "stdio"
            ? { command: state.command.trim(), args: state.args }
            : { url: state.url.trim(), ...(Object.keys(headers).length ? { headers } : {}) }),
        };
        await reviewAndApply(
          "/api/create",
          `${t("createCustom")} · ${name} → ${clientLabel(state.target)}`,
          payload,
          onApplied,
        );
      },
    },
  ]);
  renderBody();
}
