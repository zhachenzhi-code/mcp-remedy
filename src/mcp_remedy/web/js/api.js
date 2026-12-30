/** Authenticated same-origin API client for the local dashboard server. */

let sessionToken = "";
let currentRevision = "";

export function initToken() {
  const hash = window.location.hash.replace(/^#/, "");
  if (hash) {
    sessionToken = hash;
    try {
      window.history.replaceState(null, "", window.location.pathname);
    } catch {}
  }
  return Boolean(sessionToken);
}

export function setRevision(rev) {
  currentRevision = rev || "";
}

export function getRevision() {
  return currentRevision;
}

export async function postJson(path, payload = {}) {
  const body = JSON.stringify({ revision: currentRevision, ...payload });
  const resp = await fetch(path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: "Bearer " + sessionToken,
    },
    body,
    credentials: "omit",
  });
  if (!resp.ok) {
    let serverDetail = null;
    if ((resp.headers.get("Content-Type") || "").includes("application/json")) {
      try {
        serverDetail = await resp.json();
      } catch {}
    }
    const messages = {
      400: "Invalid request parameters.",
      403: "Action is disabled or unauthorized in this session.",
      409: "Configuration changed or another request is busy. Refresh and retry.",
      413: "Request payload exceeds the 64 KiB limit.",
      422: "This operation is not supported for the target or conflicts with an existing entry.",
      500: "Internal server error while executing operation.",
    };
    const err = new Error(
      (serverDetail && typeof serverDetail.error === "string" && serverDetail.error)
      || messages[resp.status]
      || `HTTP ${resp.status}`,
    );
    err.status = resp.status;
    if (serverDetail && typeof serverDetail.reason_code === "string") {
      err.reasonCode = serverDetail.reason_code;
    }
    if (serverDetail && serverDetail.reconnect_required) {
      err.reconnectRequired = true;
    }
    throw err;
  }
  const data = await resp.json();
  if (data && typeof data.revision === "string") {
    currentRevision = data.revision;
  }
  return data;
}

export async function downloadExport(ext) {
  const resp = await fetch(`/api/export/${ext}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: "Bearer " + sessionToken,
    },
    body: JSON.stringify({ revision: currentRevision }),
    credentials: "omit",
  });
  if (!resp.ok) {
    throw new Error(`Export failed (HTTP ${resp.status})`);
  }
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `mcp-remedy.${ext}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
