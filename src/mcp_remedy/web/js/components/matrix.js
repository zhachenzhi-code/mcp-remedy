/** Cross-client Server Matrix with Edit, Profile-aware Toggle, Sync, Remove and Inspect. */

import { esc } from "../dom.js";
import { getLang, t } from "../i18n.js";
import { clientLabel, store } from "../state.js";
import { openAddTemplateModal, openBackupsModal, openFixModal, openSyncModal } from "./backups.js";
import { openCreateServerModal, openServerEditor, reviewAndApply } from "./server_editor.js";

function statusLabel(code) {
  return {
    ok: t("statusOk"),
    drift: t("statusDrift"),
    err: t("statusErr"),
    disabled: t("statusDisabled"),
  }[code] || code;
}

function capReason(cap, kind = "live") {
  if (!cap) return "";
  const zh = getLang() === "zh";
  if (kind === "edit") return zh ? (cap.edit_reason_zh || cap.edit_reason_en || "") : (cap.edit_reason_en || "");
  const r = zh ? (cap.reason_zh || cap.reason_en || "") : (cap.reason_en || "");
  const n = zh ? (cap.next_step_zh || cap.next_step_en || "") : (cap.next_step_en || "");
  return n ? `${r} ${n}` : r;
}

export function renderMatrix(container, { onStateUpdated, onInspectServer }) {
  const data = store.data;
  const m = data.matrix;
  const query = store.filter.trim().toLowerCase();
  const rows = m.rows
    .map((row, idx) => ({ row, idx }))
    .filter(({ row }) => !query || row.server.toLowerCase().includes(query));

  const panel = document.createElement("section");
  panel.className = "panel";

  const toolbarHtml = `
    <div class="toolbar">
      <div class="toolbar-group">
        <input type="text" id="matrix-search" class="search-input" placeholder="${esc(t("filterServers"))}" value="${esc(store.filter)}">
        ${!data.allowWrites && !data.demo ? `<span class="small muted">${esc(t("readOnlyHint"))}</span>` : ""}
      </div>
      ${data.allowWrites ? `
        <div class="toolbar-group">
          <button class="btn sm" id="act-backups">${esc(t("backups"))} <span class="pill mono">${(data.backups || []).length}</span></button>
          <button class="btn sm" id="act-fix" ${data.targets?.length ? "" : "disabled"}>${esc(t("fixSafe"))}</button>
          <button class="btn sm" id="act-add" ${data.targets?.length ? "" : "disabled"}>+ ${esc(t("addTemplate"))}</button>
          <button class="btn sm primary" id="act-create" ${data.targets?.length ? "" : "disabled"}>+ ${esc(t("createCustom"))}</button>
        </div>` : ""}
    </div>
  `;

  if (!m.clients.length) {
    panel.innerHTML = toolbarHtml + `<div class="empty-state">${esc(t("noConfigs"))}</div>`;
    container.appendChild(panel);
    return;
  }

  const headerCells = m.clients.map((_, i) => {
    const toggleInfo = data.toggleSupport?.[i];
    const toggleBadge = toggleInfo
      ? `<div class="small muted mono">${esc(toggleInfo.mode === "unsupported" ? t("toggleNone") : `toggle: ${toggleInfo.flag || toggleInfo.path || toggleInfo.mode}`)}</div>`
      : "";
    return `<th><div>${esc(clientLabel(i))}</div>${toggleBadge}</th>`;
  }).join("");

  const bodyRows = rows.map(({ row, idx }) => {
    const cells = m.clients.map((colKey, i) => {
      const st = row.cells[colKey];
      if (!st || st === "-") return `<td class="muted">—</td>`;
      const cap = data.capabilities?.[i]?.[row.server] || null;
      const isDisabled = st === "disabled";
      const toggleInfo = data.toggleSupport?.[i];
      const canToggle = !toggleInfo || toggleInfo.mode !== "unsupported";
      const canEdit = cap ? Boolean(cap.can_edit) : (data.allowWrites && (data.targets || []).includes(i));
      const canConnect = cap ? Boolean(cap.can_connect) : (data.allowProbes && !isDisabled && st !== "err");
      const toggleTitle = canToggle
        ? (isDisabled ? t("enable") : t("disable"))
        : (toggleInfo?.hint || t("unsupportedToggle"));

      const writeBtns = data.allowWrites ? (
        canEdit ? `
          <button class="btn icon-btn" data-op="edit" data-row="${idx}" data-client="${i}" title="${esc(t("edit"))}">${esc(t("edit"))}</button>
          <button class="btn icon-btn" data-op="toggle" data-row="${idx}" data-client="${i}" title="${esc(toggleTitle)}" ${canToggle ? "" : "disabled"}>${esc(isDisabled ? t("enable") : t("disable"))}</button>
          ${(data.targets || []).length > 1 ? `<button class="btn icon-btn" data-op="sync" data-row="${idx}" data-client="${i}" title="${esc(t("sync"))}">${esc(t("sync"))}</button>` : ""}
          <button class="btn icon-btn danger" data-op="remove" data-row="${idx}" data-client="${i}" title="${esc(t("remove"))}">✕</button>
        ` : `<button class="btn icon-btn" disabled title="${esc(capReason(cap, "edit"))}">${esc(t("edit"))}</button>`
      ) : "";

      const restrictedBadge = cap && !canConnect && !isDisabled && st !== "err" && cap.reason_code !== "probes_disabled"
        ? `<span class="pill warn" title="${esc(capReason(cap, "live"))}">${esc(t("restrictedTag"))}</span>`
        : "";

      const inspectBtn = data.allowProbes && !isDisabled && st !== "err"
        ? (canConnect
          ? `<button class="btn icon-btn" data-op="inspect" data-row="${idx}" data-client="${i}" title="${esc(t("inspect"))}">${esc(t("inspect"))}</button>`
          : `<button class="btn icon-btn" data-op="inspect-blocked" disabled title="${esc(capReason(cap, "live"))}">${esc(t("inspect"))}</button>`)
        : "";

      return `
        <td>
          <div class="cell-group">
            <span class="status-chip ${esc(st)}"><span class="status-dot status-${esc(st)}"></span>${esc(statusLabel(st))}</span>
            ${restrictedBadge}
            ${writeBtns}
            ${inspectBtn}
          </div>
        </td>`;
    }).join("");
    return `<tr><td class="mono"><strong>${esc(row.server)}</strong></td>${cells}</tr>`;
  }).join("");

  panel.innerHTML = toolbarHtml + (rows.length ? `
    <div class="table-wrap">
      <table>
        <thead><tr><th>${esc(t("colServer"))}</th>${headerCells}</tr></thead>
        <tbody>${bodyRows}</tbody>
      </table>
    </div>` : `<div class="empty-state">${esc(t("noMatchingServers"))}</div>`);

  container.appendChild(panel);

  const search = panel.querySelector("#matrix-search");
  if (search) {
    search.oninput = (e) => {
      store.filter = e.target.value;
      container.innerHTML = "";
      renderMatrix(container, { onStateUpdated, onInspectServer });
      const nextSearch = container.querySelector("#matrix-search");
      if (nextSearch) {
        nextSearch.focus();
        nextSearch.selectionStart = nextSearch.selectionEnd = store.filter.length;
      }
    };
  }

  if (data.allowWrites) {
    const bBackups = panel.querySelector("#act-backups");
    const bFix = panel.querySelector("#act-fix");
    const bAdd = panel.querySelector("#act-add");
    const bCreate = panel.querySelector("#act-create");
    if (bBackups) bBackups.onclick = () => openBackupsModal(onStateUpdated);
    if (bFix) bFix.onclick = () => openFixModal(onStateUpdated);
    if (bAdd) bAdd.onclick = () => openAddTemplateModal(onStateUpdated);
    if (bCreate) bCreate.onclick = () => openCreateServerModal(onStateUpdated);
  }

  for (const btn of panel.querySelectorAll("[data-op]")) {
    btn.onclick = () => {
      const op = btn.dataset.op;
      const rowIdx = +btn.dataset.row;
      const clientIdx = +btn.dataset.client;
      const serverName = m.rows[rowIdx].server;
      if (op === "edit") return openServerEditor(clientIdx, rowIdx, onStateUpdated);
      if (op === "sync") return openSyncModal(clientIdx, rowIdx, onStateUpdated);
      if (op === "inspect") return onInspectServer(clientIdx, serverName);
      if (op === "remove") {
        return reviewAndApply(
          "/api/remove",
          `${t("remove")} · ${serverName} (${clientLabel(clientIdx)})`,
          { target: clientIdx, row: rowIdx },
          onStateUpdated,
        );
      }
      if (op === "toggle") {
        const isDisabled = data.disabled?.[clientIdx]?.includes(rowIdx);
        return reviewAndApply(
          "/api/toggle",
          `${isDisabled ? t("enable") : t("disable")} · ${serverName} (${clientLabel(clientIdx)})`,
          { target: clientIdx, row: rowIdx },
          onStateUpdated,
        );
      }
    };
  }
}
