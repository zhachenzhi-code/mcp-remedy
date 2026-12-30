/** Centralized client-side UI state store. */

export const store = {
  data: null,
  tab: "matrix",
  filter: "",
  severityFilter: "all",
  busy: false,
  // Active persistent inspector state
  inspector: {
    targetIndex: null,
    serverName: null,
    subtab: "tools",
    session: null,
    tools: [],
    toolsObservedAt: null,
    toolsStale: false,
    toolsLastError: null,
    toolsRefresh: null,
    resources: [],
    prompts: [],
    stderr: [],
    selectedTool: null,
    toolResult: null,
    resourceResult: null,
    promptResult: null,
    toolDrafts: {},
    toolModes: {},
    toolJsonDrafts: {},
    promptDrafts: {},
    oauthByTarget: {},
    oauthRevision: null,
  },
  whyToolInput: "",
  whyToolResult: null,
  whyToolRevision: null,
  diffPair: [0, 1],
  diffRows: null,
};

export function clientLabel(idx) {
  const data = store.data;
  if (!data || !data.matrix) return `#${idx}`;
  const col = data.matrix.clients[idx];
  const cid = data.ids[idx];
  const name = data.registry?.[cid] || col || cid || `#${idx}`;
  return col && col !== cid ? `${name} (${col})` : name;
}

export function initTheme() {
  let theme = "light";
  try {
    const saved = localStorage.getItem("mcp-remedy-theme");
    if (saved === "dark" || saved === "light") theme = saved;
    else if (window.matchMedia?.("(prefers-color-scheme: dark)").matches) theme = "dark";
  } catch {}
  document.documentElement.dataset.theme = theme;
  return theme;
}

export function toggleTheme() {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try {
    localStorage.setItem("mcp-remedy-theme", next);
  } catch {}
  return next;
}
