/** Backups drawer, Add-from-template modal, Safe Fix modal, and Sync modal. */

import { closeModal, el, esc, formatNum, openModal } from "../dom.js";
import { t } from "../i18n.js";
import { clientLabel, store } from "../state.js";
import { reviewAndApply } from "./server_editor.js";

export function openBackupsModal(onApplied) {
  const backups = store.data?.backups || [];
  const html = backups.length
    ? backups.map((b, i) => `
      <div class="panel" style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:8px;padding:10px 12px;">
        <div>
          <div><strong>${esc(clientLabel(b.target))}</strong></div>
          <div class="small muted mono">${esc(b.stamp)} · ${esc(formatNum(b.size))} B</div>
        </div>
        <button class="btn sm" data-restore="${i}" data-target="${b.target}">${esc(t("restore"))}</button>
      </div>
    `).join("")
    : `<div class="empty-state">${esc(t("noBackups"))}</div>`;

  openModal(t("backups"), html, [{ label: t("close"), onClick: closeModal }]);
  for (const btn of el("modal-body").querySelectorAll("[data-restore]")) {
    btn.onclick = () => reviewAndApply(
      "/api/restore",
      `${t("restore")} · ${clientLabel(+btn.dataset.target)}`,
      { target: +btn.dataset.target, backup: +btn.dataset.restore },
      onApplied,
    );
  }
}

export function openFixModal(onApplied) {
  const targets = store.data?.targets || [];
  if (!targets.length) return;
  if (targets.length === 1) {
    return reviewAndApply("/api/fix", `${t("fixSafe")} · ${clientLabel(targets[0])}`, { target: targets[0] }, onApplied);
  }
  const html = `
    <div class="field">
      <div class="field-label"><span>${esc(t("targetClient"))}</span></div>
      <select id="fix-target">${targets.map((i) => `<option value="${i}">${esc(clientLabel(i))}</option>`).join("")}</select>
    </div>`;
  openModal(t("fixSafe"), html, [
    { label: t("cancel"), onClick: closeModal },
    {
      label: t("previewChanges"),
      variant: "primary",
      onClick: () => {
        const target = +el("fix-target").value;
        reviewAndApply("/api/fix", `${t("fixSafe")} · ${clientLabel(target)}`, { target }, onApplied);
      },
    },
  ]);
}

export function openAddTemplateModal(onApplied) {
  const targets = store.data?.targets || [];
  const templates = store.data?.templates || [];
  if (!targets.length || !templates.length) return;
  const html = `
    <div class="form-grid">
      <div class="field">
        <div class="field-label"><span>${esc(t("targetClient"))}</span></div>
        <select id="add-target">${targets.map((i) => `<option value="${i}">${esc(clientLabel(i))}</option>`).join("")}</select>
      </div>
      <div class="field">
        <div class="field-label"><span>${esc(t("templateLabel"))}</span></div>
        <select id="add-tpl">${templates.map((item) => `<option value="${esc(item.name)}">${esc(item.name)} (${esc(item.transport)}${item.source === "custom" ? " · custom" : ""})</option>`).join("")}</select>
        <div id="add-tpl-desc" class="field-help"></div>
      </div>
      <div class="field">
        <div class="field-label"><span>${esc(t("serverAlias"))}</span></div>
        <input type="text" id="add-alias" class="mono" autocomplete="off">
      </div>
      <div class="field">
        <div class="field-label"><span>${esc(t("extraArgs"))}</span></div>
        <textarea id="add-args" class="mono" rows="2" spellcheck="false"></textarea>
      </div>
      <div class="field">
        <div class="field-label"><span>${esc(t("envLines"))}</span></div>
        <textarea id="add-env" class="mono" rows="2" spellcheck="false" autocomplete="off"></textarea>
      </div>
    </div>`;
  openModal(t("addTemplate"), html, [
    { label: t("cancel"), onClick: closeModal },
    {
      label: t("previewChanges"),
      variant: "primary",
      onClick: () => {
        const target = +el("add-target").value;
        const template = el("add-tpl").value;
        const name = el("add-alias").value.trim() || null;
        const args = el("add-args").value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        const env = el("add-env").value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        reviewAndApply(
          "/api/add",
          `${t("addTemplate")} · ${template} → ${clientLabel(target)}`,
          { target, template, name, args, env },
          onApplied,
        );
      },
    },
  ]);

  const updateDesc = () => {
    const selected = templates.find((item) => item.name === el("add-tpl").value);
    if (selected) {
      const req = selected.required_env?.length ? ` · env: ${selected.required_env.join(", ")}` : "";
      el("add-tpl-desc").textContent = selected.description + req;
    }
  };
  el("add-tpl").onchange = updateDesc;
  updateDesc();
}

export function openSyncModal(sourceIdx, rowIdx, onApplied) {
  const targets = (store.data?.targets || []).filter((i) => i !== sourceIdx);
  const server = store.data.matrix.rows[rowIdx].server;
  if (!targets.length) return;
  const html = `
    <div class="form-grid">
      <div class="small muted">${esc(clientLabel(sourceIdx))} / <strong class="mono">${esc(server)}</strong></div>
      <div class="field">
        <div class="field-label"><span>${esc(t("destClient"))}</span></div>
        <select id="sync-target">${targets.map((i) => `<option value="${i}">${esc(clientLabel(i))}</option>`).join("")}</select>
      </div>
    </div>`;
  openModal(t("sync"), html, [
    { label: t("cancel"), onClick: closeModal },
    {
      label: t("previewChanges"),
      variant: "primary",
      onClick: () => {
        const target = +el("sync-target").value;
        reviewAndApply(
          "/api/sync",
          `${t("sync")} · ${server} (${clientLabel(sourceIdx)} → ${clientLabel(target)})`,
          { source: sourceIdx, target, row: rowIdx },
          onApplied,
        );
      },
    },
  ]);
}
