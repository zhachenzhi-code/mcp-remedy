/** Safe DOM helpers and toast notifications. */

export function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
  ));
}

export function el(id) {
  return document.getElementById(id);
}

let toastTimer = null;

export function showToast(message, { error = false, duration = 3800 } = {}) {
  const node = el("toast");
  if (!node) return;
  node.textContent = message;
  node.className = error ? "toast error" : "toast";
  node.hidden = false;
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    node.hidden = true;
  }, duration);
}

export function openModal(title, bodyHtml, footerButtons = []) {
  const modal = el("modal");
  modal.innerHTML = `
    <div class="modal-header">
      <h2 id="modal-title">${esc(title)}</h2>
      <button class="btn ghost sm" id="modal-x" aria-label="Close">✕</button>
    </div>
    <div class="modal-body" id="modal-body">${bodyHtml}</div>
    <div class="modal-footer" id="modal-footer"></div>
  `;
  const footer = el("modal-footer");
  for (const spec of footerButtons) {
    const btn = document.createElement("button");
    btn.className = "btn " + (spec.variant || "");
    btn.textContent = spec.label;
    if (spec.id) btn.id = spec.id;
    btn.onclick = spec.onClick;
    footer.appendChild(btn);
  }
  el("modal-x").onclick = () => modal.close();
  if (!modal.open) modal.showModal();
  return modal;
}

export function closeModal() {
  const modal = el("modal");
  if (modal.open) modal.close();
}

export function formatNum(n) {
  return typeof n === "number" ? n.toLocaleString() : String(n ?? 0);
}
