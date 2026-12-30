/** Diagnostics findings, 8-stage localization, token budget chart, diff, and exports. */

import { downloadExport, postJson } from "../api.js";
import { closeModal, esc, formatNum, openModal, showToast } from "../dom.js";
import { getLang, t } from "../i18n.js";
import { clientLabel, store } from "../state.js";

const STAGE_KEY = {
  discovery: "stageDiscovery",
  parse: "stageParse",
  input_resolution: "stageInputResolution",
  executable_lookup: "stageExecutableLookup",
  launch_or_connect: "stageLaunchOrConnect",
  auth: "stageAuth",
  negotiation: "stageNegotiation",
  inventory: "stageInventory",
};

const STATUS_STYLE = {
  passed: ["ok", "✓", "stPassed"],
  failed: ["err", "✗", "stFailed"],
  not_run: ["", "○", "stNotRun"],
  not_applicable: ["", "—", "stNotApplicable"],
  unknown: ["warn", "?", "stUnknown"],
};

const SCOPE_I18N = {
  global: "visScopeGlobal",
  workspace: "visScopeWorkspace",
  custom: "visScopeCustom",
};

const FILTER_STATE_I18N = {
  configured: "visFilterConfigured",
  no_filter: "visFilterNoFilter",
  allowed: "visFilterAllowed",
  excluded: "visFilterExcluded",
  unsupported_client: "visFilterUnsupported",
  invalid_filter: "visFilterInvalid",
  unknown: "visFilterUnknown",
};

const INV_STATE_ZH = {
  not_probed: "未探测",
  not_applicable: "未声明 tools 能力",
  complete_empty: "已完整返回空列表",
  complete: "已完整返回",
  complete_with_duplicates: "已完整返回（含重名工具）",
  pagination_interrupted: "分页中断",
  timeout: "请求超时",
  auth_denied: "认证被拒绝",
  failed: "探测失败",
};

const FILTER_REASON_ZH = {
  explicitly_excluded: "显式黑名单排除",
  excluded_overrides_allowlist: "显式排除优先于白名单",
  empty_allowlist: "空白名单排除全部工具",
  not_in_allowlist: "未列入白名单",
  in_allowlist: "命中白名单",
  in_allowlist_param_pattern: "命中带参数形式白名单（仅代表工具发现匹配）",
  not_in_denylist: "未被黑名单排除",
  no_filter_configured: "未配置过滤字段",
  standalone_custom_file: "独立自定义配置文件未绑定已验证客户端",
  client_filter_unverified: "该客户端过滤规则尚未验证",
  shared_candidates_ambiguous: "共享配置文件存在多个候选客户端",
  overlay_scopes_unverified: "同客户端多作用域叠加优先级未验证",
  invalid_filter_type: "过滤字段类型无效",
  invalid_server_definition: "服务定义存在结构错误",
};

function scopeLabel(scope) {
  return t(SCOPE_I18N[scope] || scope, scope, scope);
}

function filterLabel(state) {
  return t(FILTER_STATE_I18N[state] || state, state, state);
}

function formatFilterBasis(d, vis) {
  const entries = Object.entries(vis.configured_filters || {});
  if (entries.length) {
    return entries.map(([k, vals]) => `${k}=[${(vals || []).join(", ")}]`).join("; ");
  }
  const zh = getLang() === "zh";
  const invalidFields = vis.invalid_filter_fields || [];
  if (invalidFields.length) {
    return zh
      ? `过滤字段类型无效：${invalidFields.join(", ")}`
      : `Invalid filter field(s): ${invalidFields.join(", ")}`;
  }
  const code = vis.filter_reason_code || vis.filter_state;
  if (!zh) {
    return vis.filter_rationale || vis.filter_state;
  }
  switch (code) {
    case "no_filter_configured":
    case "no_filter":
      return `当前 ${d.client_name} 配置文件未设置单服务工具过滤字段。`;
    case "standalone_custom_file":
      return "独立自定义配置文件未绑定已验证的客户端配置规范，无法判定工具过滤规则。";
    case "client_filter_unverified":
    case "unsupported_client":
      return `Remedy 尚未验证 ${d.client_name} 的单服务工具过滤规则。`;
    case "shared_candidates_ambiguous":
      return "共享配置文件对应多个候选客户端，请显式指定单一客户端后再判断过滤规则。";
    case "overlay_scopes_unverified":
    case "unknown":
      return `多个 ${d.client_name} 配置作用域均定义了服务「${d.server_name}」，合并后的过滤优先级尚未验证。`;
    case "invalid_server_definition":
      return "服务定义存在结构或字段类型错误，无法可靠解析过滤规则。";
    case "invalid_filter_type":
    case "invalid_filter":
      return "工具过滤字段类型无效，请检查配置中的数组与字符串格式。";
    default:
      return FILTER_REASON_ZH[code] || vis.filter_state;
  }
}

function formatToolQueryCopy(d, tq) {
  if (getLang() !== "zh") {
    return { summary: tq.summary || "", nextStep: tq.next_step || "" };
  }
  const tool = tq.tool_name;
  const srv = d.server_name || "(config)";
  const client = d.client_name;
  const obs = tq.server_observation || {};
  const flt = tq.config_filter || {};
  const field = flt.matched_field || "当前配置";
  const reasonZh = FILTER_REASON_ZH[flt.reason] || filterLabel(flt.decision);
  const decisionZh = filterLabel(flt.decision);
  const invStateZh = INV_STATE_ZH[obs.inventory_state] || obs.inventory_state || "未知";
  const rawCnt = obs.raw_tool_count;
  const occ = obs.occurrence_count;
  const allowDetailZh = flt.reason === "in_allowlist_param_pattern" && flt.matched_entry
    ? `命中 ${field} 中的参数形式条目「${flt.matched_entry}」（仅代表发现阶段允许，不保证任意参数调用授权）`
    : (flt.matched_field ? `由 ${field} 判定：${reasonZh}` : reasonZh);
  const caseHintZh = flt.case_hint
    ? `（注意：${field} 中存在大小写不同的「${flt.case_hint}」，匹配严格区分大小写）`
    : "";
  const dupNoteZh = obs.duplicate_in_server
    ? `（同时服务端在 tools/list 中重复返回了 ${occ} 次该工具）`
    : "";

  switch (tq.verdict) {
    case "server_disabled":
      return {
        summary: `服务「${srv}」在 ${client} 配置中已停用，不会加载工具「${tool}」。`,
        nextStep: `请先确认服务「${srv}」是否按预期保持停用，确认后再决定是否启用。`,
      };
    case "not_probed_excluded_by_config":
      return {
        summary: `静态配置分析：当前 ${client} 配置（${field}）排除了工具「${tool}」（${reasonZh}）${caseHintZh}；尚未执行实时探测。`,
        nextStep: `修改过滤前请先确认通过 ${field} 排除「${tool}」是否符合预期策略；如配置可信，可运行实时探测核实服务端是否暴露该工具。`,
      };
    case "not_probed_allowed_by_config":
      return {
        summary: `静态配置分析：当前 ${client} 配置文件未排除工具「${tool}」（${allowDetailZh}），但尚未启动服务端进行实时探测。`,
        nextStep: `如配置可信，请运行实时探测以确认服务端是否实际返回工具「${tool}」。`,
      };
    case "not_probed_filter_unknown":
      return {
        summary: `静态配置分析：无法判定 ${client} 对工具「${tool}」的过滤结果（${decisionZh}），且尚未执行实时探测。`,
        nextStep: `如配置可信，请运行实时探测查看服务端原始工具清单，并直接核对 ${client} 客户端侧过滤配置。`,
      };
    case "inventory_incomplete":
      return {
        summary: `服务「${srv}」的工具清单不完整（${invStateZh}），无法确认服务端是否提供工具「${tool}」。${
          flt.decision === "excluded" ? `另外，当前 ${client} 配置（${field}）会排除该工具（${reasonZh}）。` : ""
        }`,
        nextStep: "请先解决探测失败原因（超时、认证拒绝或分页中断），待完整获取工具清单后再重新排查。",
      };
    case "server_no_tools_capability":
      return {
        summary: `服务「${srv}」已连接，但未声明 MCP tools 能力，未发送 tools/list，因此不包含工具「${tool}」。`,
        nextStep: "请确认该服务是否仅提供资源或提示词，或是否需要特定启动参数、环境变量与权限才会启用工具能力。",
      };
    case "server_returned_empty":
      return {
        summary: `服务「${srv}」声明了 tools 能力，但 tools/list 完整返回了 0 个工具，未包含工具「${tool}」。`,
        nextStep: "请检查服务端运行参数、工作目录或账号权限范围，核实为何返回空工具列表。",
      };
    case "not_returned_by_server": {
      const extraFlt = flt.decision === "excluded"
        ? `，且当前 ${client} 配置（${field}）也排除了该工具`
        : (flt.decision === "allowed" ? `，尽管当前 ${client} 配置（${field}）允许该工具` : "");
      return {
        summary: `服务「${srv}」已完整返回 ${rawCnt ?? 0} 个工具，但其中不包含工具「${tool}」${extraFlt}。`,
        nextStep: "请核对精确工具名（区分大小写）、服务端版本、启动参数与当前认证账号的权限范围。",
      };
    }
    case "returned_and_excluded_by_config":
      return {
        summary: `服务端已返回工具「${tool}」，但当前 ${client} 配置（${field}）将其排除（${reasonZh}）${caseHintZh}${dupNoteZh}。`,
        nextStep: `修改过滤前请先确认在 ${field} 中排除工具「${tool}」是否符合既定策略。`,
      };
    case "returned_with_duplicate_name":
      return {
        summary: `服务端在 tools/list 中重复返回了 ${occ} 次工具「${tool}」，同一服务内存在重名工具会导致调用歧义。`,
        nextStep: "请修复该 MCP 服务端，确保每个导出的工具具有唯一名称。",
      };
    case "returned_and_filter_unknown":
      return {
        summary: `服务端已返回工具「${tool}」，但 ${client} 的配置过滤状态无法判定（${decisionZh}）。`,
        nextStep: `请直接检查 ${client} 客户端界面设置或修正无效过滤字段，Remedy 无法验证该客户端的过滤规则。`,
      };
    case "returned_and_allowed_by_config":
      return {
        summary: `服务端已唯一返回工具「${tool}」，且当前 ${client} 配置未将其排除（${allowDetailZh}；宿主会话可见性仍为未验证）。`,
        nextStep: `若 AI 仍看不到工具「${tool}」，请刷新或重启 ${client} 会话，检查客户端界面开关或项目叠加配置，并查看宿主日志是否拒绝了工具 Schema。`,
      };
    default:
      return { summary: tq.summary || "", nextStep: tq.next_step || "" };
  }
}

function formatContrastPeer(c, fmtCount) {
  const zh = getLang() === "zh";
  const ctq = c.tool_query;
  const cvis = c.tool_visibility;
  const scopeTxt = scopeLabel(c.scope);
  const unverifiedTag = `[${t("visSameBackendUnverified")}]`;
  if (ctq) {
    const f = ctq.matched_field ? ` (${ctq.matched_field})` : "";
    if (zh) {
      const rZh = ctq.server_returned === true
        ? "服务已返回"
        : (ctq.server_returned === false ? "服务未返回" : "返回未知");
      return `${c.client_name}（${scopeTxt}）：${rZh}，过滤=${filterLabel(ctq.filter_decision)}${f} ${unverifiedTag}`;
    }
    const rEn = ctq.server_returned === true ? "yes" : (ctq.server_returned === false ? "no" : "unknown");
    return `${c.client_name} (${scopeTxt}): returned=${rEn}, filter=${ctq.filter_decision}${f} ${unverifiedTag}`;
  }
  if (cvis) {
    if (zh) {
      return `${c.client_name}（${scopeTxt}）：原始=${fmtCount(cvis.raw_tool_count)}，预计保留=${fmtCount(cvis.estimated_kept_count)}，过滤=${filterLabel(cvis.filter_state)} ${unverifiedTag}`;
    }
    return `${c.client_name} (${scopeTxt}): raw=${fmtCount(cvis.raw_tool_count)}, kept=${fmtCount(cvis.estimated_kept_count)}, filter=${cvis.filter_state} ${unverifiedTag}`;
  }
  return zh
    ? `${c.client_name}（${scopeTxt}）：${c.summary} ${unverifiedTag}`
    : `${c.client_name} (${scopeTxt}): ${c.summary} ${unverifiedTag}`;
}

export function renderDiagnostics(container, { onRender }) {
  const data = store.data;
  const rulesByCode = Object.fromEntries((data.rules || []).map((r) => [r.code, r]));

  // 1. Findings panel (now shows concrete scrubbed detail like env.REVIEW_REGION + region_typo)
  const findingsPanel = document.createElement("section");
  findingsPanel.className = "panel";
  const sev = store.severityFilter;
  const filtered = (data.issues || []).filter((i) => sev === "all" || i.severity === sev);

  const sevLabel = {
    all: t("sevAll"),
    error: t("sevError"),
    warning: t("sevWarning"),
    info: t("sevInfo"),
  };

  findingsPanel.innerHTML = `
    <div class="panel-header">
      <h3 class="panel-title">${esc(t("rulesTitle"))} <span class="pill mono">${filtered.length}</span></h3>
      <div class="subtabs" style="margin:0;">
        ${["all", "error", "warning", "info"].map((s) => `<button class="subtab ${sev === s ? "active" : ""}" data-sev="${s}">${esc(sevLabel[s])}</button>`).join("")}
      </div>
    </div>
    ${filtered.length ? `
      <div class="table-wrap">
        <table>
          <thead><tr><th>${esc(t("colCode"))}</th><th>${esc(t("colSeverity"))}</th><th>${esc(t("colClient"))}</th><th>${esc(t("colServer"))}</th><th>${esc(t("colRule"))}</th></tr></thead>
          <tbody>
            ${filtered.map((issue) => {
              const rule = rulesByCode[issue.code];
              const badge = issue.severity === "error" ? "err" : (issue.severity === "warning" ? "warn" : "accent");
              const title = rule?.title || issue.code;
              const detail = issue.detail && issue.detail !== title ? issue.detail : "";
              return `
                <tr>
                  <td><button class="btn ghost sm mono" data-rule="${esc(issue.code)}">${esc(issue.code)}</button></td>
                  <td><span class="pill ${badge}">${esc(issue.severity)}</span></td>
                  <td>${esc(data.registry?.[issue.client] || issue.client)}</td>
                  <td class="mono">${esc(issue.server || "—")}</td>
                  <td>
                    <div>${esc(title)}</div>
                    ${detail ? `<div class="small muted mono" style="margin-top:2px;">${esc(detail)}</div>` : ""}
                  </td>
                </tr>`;
            }).join("")}
          </tbody>
        </table>
      </div>` : `<div class="empty-state">${esc(t("noFindings"))}</div>`}
  `;
  container.appendChild(findingsPanel);

  for (const btn of findingsPanel.querySelectorAll("[data-sev]")) {
    btn.onclick = () => { store.severityFilter = btn.dataset.sev; onRender(); };
  }
  for (const btn of findingsPanel.querySelectorAll("[data-rule]")) {
    btn.onclick = () => {
      const r = rulesByCode[btn.dataset.rule];
      if (!r) return;
      openModal(`${r.code} — ${r.title}`, `
        <p>${esc(r.summary || "")}</p>
        <p><strong>${esc(t("remediationLabel"))}:</strong> ${esc(r.remediation || "")}</p>
        ${r.example ? `<pre class="code-box">${esc(r.example)}</pre>` : ""}
      `, [{ label: t("close"), onClick: closeModal }]);
    };
  }

  // 1.5. 8-Stage Diagnosis, Tool Visibility & Probe Coverage panel
  const diagnoses = data.diagnoses || [];
  const cov = data.probeCoverage || null;
  const snapshotKey = `${data.revision}::${data.updated || ""}::${cov ? cov.executed : 0}`;
  if (store.whyToolRevision !== snapshotKey) {
    store.whyToolResult = null;
    store.whyToolRevision = snapshotKey;
  }

  // 1.4. Tool Visibility & --why-tool query panel (never triggers live probes!)
  const visSource = (store.whyToolResult && store.whyToolResult.diagnoses) || diagnoses;
  const visTargets = visSource.filter((d) => d.server_name && d.tool_visibility);
  if (visTargets.length) {
    const visPanel = document.createElement("section");
    visPanel.className = "panel";
    visPanel.id = "tool-visibility-panel";
    const activeTool = store.whyToolResult ? store.whyToolResult.tool_name : "";

    const fmtCount = (v) => (v === null || v === undefined ? t("visUnknown") : String(v));
    const modeBadgeFor = (vis) => {
      if (vis.inventory_state === "not_probed") {
        return `<span class="pill mono">${esc(t("visStaticBadge"))}</span>`;
      }
      if (!vis.inventory_complete) {
        return `<span class="pill err mono">${esc(t("visIncompleteBadge"))} · ${esc(vis.inventory_state)}</span>`;
      }
      const ts = vis.observed_at ? ` · ${vis.observed_at}` : "";
      return `<span class="pill ok mono">${esc(t("visLiveBadge"))} · ${esc(vis.inventory_state)}${esc(ts)}</span>`;
    };
    const filterPillClass = (fs) => (
      fs === "configured" || fs === "no_filter"
        ? "accent"
        : (fs === "invalid_filter" ? "err" : "warn")
    );

    const rowsHtml = visTargets.map((d) => {
      const vis = d.tool_visibility;
      const tq = d.tool_query || null;
      const dupTag = (vis.duplicate_tool_names || []).length
        ? ` <span class="pill warn mono">${esc(t("visDupLabel"))}: ${esc(vis.duplicate_tool_names.join(", "))}</span>`
        : "";
      const notRetHtml = (vis.configured_not_returned || []).length
        ? `<div class="small warn" style="margin-top:4px;"><strong>${esc(t("visNotReturnedAllow"))}:</strong> <span class="mono">${esc(vis.configured_not_returned.join(", "))}</span></div>`
        : "";
      let queryHtml = "";
      if (tq) {
        const obs = tq.server_observation || {};
        const flt = tq.config_filter || {};
        const retBadge = obs.server_returned === true
          ? `<span class="pill ok mono">${esc(t("visReturnedYes"))}</span>`
          : (obs.server_returned === false
            ? `<span class="pill err mono">${esc(t("visReturnedNo"))}</span>`
            : `<span class="pill warn mono">${esc(t("visReturnedUnknown"))}</span>`);
        const fltCls = flt.decision === "excluded" ? "err" : (
          flt.decision === "allowed" || flt.decision === "no_filter" ? "ok" : "warn"
        );
        const matchedStr = flt.matched_field ? ` (${flt.matched_field})` : "";
        const copy = formatToolQueryCopy(d, tq);
        queryHtml = `
          <div class="banner" data-why-tool-card="${esc(d.client_id)}::${esc(d.server_name)}" style="margin-top:8px;">
            <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
              <strong>${esc(t("visQueryTitle"))}:</strong>
              <span class="mono">${esc(tq.tool_name)}</span>
              <span class="pill mono">${esc(tq.verdict)}</span>
              ${retBadge}
              <span class="pill ${fltCls} mono">${esc(t("visFilterState"))}: ${esc(filterLabel(flt.decision))}${esc(matchedStr)}</span>
              <span class="pill warn mono">${esc(t("visHostVisibility"))}: ${esc(t("visUnverifiedHost"))}</span>
            </div>
            <div class="small" data-why-summary style="margin-top:4px;">${esc(copy.summary)}</div>
            <div class="small" data-why-next style="margin-top:4px;"><strong>${esc(t("nextStepLabel"))}:</strong> ${esc(copy.nextStep)}</div>
          </div>`;
      }
      const peerHtml = (d.cross_client_contrast || []).length
        ? `<div class="small muted" data-vis-contrast style="margin-top:6px;"><strong>${esc(t("contrastLabel"))}:</strong> ${d.cross_client_contrast.map((c) => esc(formatContrastPeer(c, fmtCount))).join(" · ")}</div>`
        : "";

      return `
        <div class="schema-group" data-vis-card="${esc(d.client_id)}::${esc(d.server_name)}" style="margin-bottom:8px;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
            <div>
              <strong class="mono">${esc(d.server_name)}</strong>
              <span class="small muted"> · ${esc(d.client_name)} (${esc(scopeLabel(d.scope))})</span>${dupTag}
            </div>
            <div style="display:flex;gap:5px;flex-wrap:wrap;">
              ${modeBadgeFor(vis)}
              <span class="pill ${filterPillClass(vis.filter_state)} mono">${esc(t("visFilterState"))}: ${esc(filterLabel(vis.filter_state))}</span>
              <span class="pill warn mono">${esc(t("visHostVisibility"))}: ${esc(t("visUnverifiedHost"))}</span>
            </div>
          </div>
          <div class="small mono" style="margin-top:6px;display:flex;gap:14px;flex-wrap:wrap;">
            <span><strong>${esc(t("visRawCount"))}:</strong> <span data-vis-raw>${esc(fmtCount(vis.raw_tool_count))}</span></span>
            <span><strong>${esc(t("visEstimatedKept"))}:</strong> <span data-vis-kept>${esc(fmtCount(vis.estimated_kept_count))}</span></span>
          </div>
          <div class="small muted" data-vis-basis style="margin-top:4px;"><strong>${esc(t("visFilterBasis"))}:</strong> <span class="mono">${esc(formatFilterBasis(d, vis))}</span></div>
          ${notRetHtml}
          ${queryHtml}
          ${peerHtml}
        </div>`;
    }).join("");

    visPanel.innerHTML = `
      <div class="panel-header">
        <h3 class="panel-title">${esc(t("toolVisibilityTitle"))} <span class="pill mono">${visTargets.length}</span></h3>
        <span class="small muted">${esc(t("whyToolStaticNote"))}</span>
      </div>
      <div class="toolbar" style="margin-bottom:10px;">
        <div class="toolbar-group" style="flex:1;min-width:240px;">
          <input type="text" id="why-tool-input" class="mono" style="max-width:300px;" value="${esc(store.whyToolInput)}" placeholder="${esc(t("whyToolPlaceholder"))}" autocomplete="off">
          <button class="btn sm primary" id="btn-why-tool">${esc(t("whyToolButton"))}</button>
          ${activeTool ? `<button class="btn sm" id="btn-why-tool-clear">${esc(t("whyToolClear"))}</button>` : ""}
        </div>
        ${activeTool ? `<span class="pill accent mono">${esc(t("visActiveToolLabel"))}: ${esc(activeTool)}</span>` : ""}
      </div>
      <div class="form-grid">${rowsHtml}</div>
    `;
    container.appendChild(visPanel);

    const inputEl = visPanel.querySelector("#why-tool-input");
    const runQuery = async () => {
      const name = (inputEl?.value || "").trim();
      store.whyToolInput = name;
      if (!name) {
        store.whyToolResult = null;
        onRender();
        return;
      }
      try {
        store.whyToolResult = await postJson("/api/why-tool", { tool_name: name });
        store.whyToolRevision = snapshotKey;
        onRender();
      } catch (err) {
        showToast(err.message, { error: true });
      }
    };
    visPanel.querySelector("#btn-why-tool").onclick = runQuery;
    inputEl.onkeydown = (ev) => { if (ev.key === "Enter") runQuery(); };
    const clearBtn = visPanel.querySelector("#btn-why-tool-clear");
    if (clearBtn) {
      clearBtn.onclick = () => {
        store.whyToolInput = "";
        store.whyToolResult = null;
        onRender();
      };
    }
  }

  if (diagnoses.length || cov) {
    const diagPanel = document.createElement("section");
    diagPanel.className = "panel";
    let covHtml = "";
    if (cov) {
      const covMsg = !cov.requested
        ? t("probeCoverageStatic")
        : (cov.executed === 0 ? t("probeCoverageZero") : "");
      const covBadge = cov.requested && cov.executed > 0 && cov.failed === 0 && cov.skipped === 0
        ? "ok"
        : (cov.failed > 0 ? "err" : "warn");
      const covSummaryText = !cov.requested
        ? `${t("probeCoverageSummary")}: ${t("probesNotRequested")} · selected=${cov.selected} · executed=0`
        : `${t("probeCoverageSummary")}: selected=${cov.selected} · executed=${cov.executed} · passed=${cov.passed} · failed=${cov.failed} · skipped=${cov.skipped}`;
      covHtml = `
        <div class="toolbar" style="margin-bottom:10px;">
          <div class="toolbar-group">
            <span class="pill ${covBadge} mono">${esc(covSummaryText)}</span>
          </div>
          ${covMsg ? `<span class="small muted">${esc(covMsg)}</span>` : ""}
        </div>
      `;
    }

    const cardsHtml = diagnoses.map((d) => {
      const stCls = d.status === "ok" ? "ok" : (d.status === "error" || d.status === "blocked" ? "err" : "warn");
      const stagesHtml = (d.stages || []).map((st) => {
        const [cls, icon] = STATUS_STYLE[st.status] || ["", "?"];
        const stageName = t(STAGE_KEY[st.stage] || st.stage);
        return `<span class="pill ${cls}" title="${esc(st.detail)}">${esc(icon)} ${esc(stageName)}</span>`;
      }).join(" ");
      const deepHtml = d.deep_checks
        ? `<div style="margin-top:6px;display:flex;gap:5px;flex-wrap:wrap;align-items:center;"><span class="small muted">${esc(t("deepChecksLabel"))}:</span> ${Object.entries(d.deep_checks).map(([k, v]) => {
            const [cls, icon] = STATUS_STYLE[v.status] || ["", "?"];
            return `<span class="pill ${cls} mono" title="${esc(v.detail)}">${esc(icon)} ${esc(k)}</span>`;
          }).join(" ")}</div>`
        : "";
      const trustBadge = d.host_trust_required
        ? ` <span class="pill warn mono">${esc(t("hostTrustUnverifiedTag"))}</span>`
        : "";
      const evHtml = (d.evidence || []).length
        ? `<div class="small mono" style="margin-top:6px;"><strong>${esc(t("evidenceLabel"))}:</strong> ${d.evidence.map((e) => `[${esc(e.code)}] ${esc(e.field)}: ${esc(e.detail)}`).join(" · ")}</div>`
        : "";
      const contrastHtml = (d.cross_client_contrast || []).length
        ? `<div class="small muted" style="margin-top:4px;"><strong>${esc(t("contrastLabel"))}:</strong> ${d.cross_client_contrast.map((c) => `${esc(c.client_name)} (${esc(c.scope)}): ${esc(c.summary)}`).join(" · ")}</div>`
        : "";
      return `
        <div class="schema-group" style="margin-bottom:8px;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
            <div>
              <strong class="mono">${esc(d.server_name || "(config)")}</strong>
              <span class="small muted"> · ${esc(d.client_name)} (${esc(d.scope)})</span>${trustBadge}
            </div>
            <span class="pill ${stCls} mono">${esc(d.status)} · ${esc(d.reason_code)}</span>
          </div>
          <div style="margin-top:6px;display:flex;gap:5px;flex-wrap:wrap;">${stagesHtml}</div>
          ${deepHtml}
          <div class="small" style="margin-top:6px;">${esc(d.impact)}</div>
          ${evHtml}
          ${contrastHtml}
          <div class="small" style="margin-top:4px;"><strong>${esc(t("nextStepLabel"))}:</strong> ${esc(d.next_step)}</div>
          ${(d.unverified || []).length ? `<div class="small muted" style="margin-top:4px;"><strong>${esc(t("unverifiedLabel"))}:</strong> ${esc(d.unverified.join(" "))}</div>` : ""}
        </div>`;
    }).join("");

    diagPanel.innerHTML = `
      <div class="panel-header">
        <h3 class="panel-title">${esc(t("stageDiagnosisTitle"))} <span class="pill mono">${diagnoses.length}</span></h3>
      </div>
      ${covHtml}
      <div class="form-grid">${cardsHtml}</div>
    `;
    container.appendChild(diagPanel);
  }

  // 2. Two-column: Tokens + Diff/Export
  const two = document.createElement("div");
  two.className = "two-col";

  const tok = data.tokens || { total: 0, tools: 0, budget: 12000, rows: [] };
  const pct = tok.budget ? Math.min(100, Math.round((tok.total / tok.budget) * 100)) : 0;
  const tokenPanel = document.createElement("section");
  tokenPanel.className = "panel";
  tokenPanel.innerHTML = `
    <div class="panel-header">
      <h3 class="panel-title">${esc(t("tokensTitle"))}</h3>
      <span class="mono small">${esc(formatNum(tok.total))} / ${esc(formatNum(tok.budget))} (${pct}%)</span>
    </div>
    <div class="bar-track"><div class="bar-fill ${tok.total > tok.budget ? "over" : ""}" style="width:${pct}%"></div></div>
    <div style="margin-top:12px;">
      ${tok.rows.length ? `
        <table>
          <thead><tr><th>${esc(t("colServer"))}</th><th>${esc(t("colTools"))}</th><th>${esc(t("colTokens"))}</th></tr></thead>
          <tbody>
            ${tok.rows.map((r) => `<tr><td class="mono">${esc(r.name)}</td><td class="mono">${r.tools}</td><td class="mono">${esc(formatNum(r.tokens))}</td></tr>`).join("")}
          </tbody>
        </table>` : `<div class="empty-state">${esc(t("runProbesForTokens"))}</div>`}
    </div>
  `;
  two.appendChild(tokenPanel);

  const rightCol = document.createElement("div");
  rightCol.className = "form-grid";

  // Diff panel
  const diffPanel = document.createElement("section");
  diffPanel.className = "panel";
  const clientCount = data.matrix?.clients?.length || 0;
  if (clientCount >= 2) {
    const opts = (selected) => data.matrix.clients.map((_, i) => `<option value="${i}" ${i === selected ? "selected" : ""}>${esc(clientLabel(i))}</option>`).join("");
    diffPanel.innerHTML = `
      <div class="panel-header"><h3 class="panel-title">${esc(t("diffTitle"))}</h3></div>
      <div class="toolbar">
        <select id="diff-a" style="width:auto;flex:1;">${opts(store.diffPair[0])}</select>
        <select id="diff-b" style="width:auto;flex:1;">${opts(store.diffPair[1])}</select>
        <button class="btn sm primary" id="btn-diff">${esc(t("compare"))}</button>
      </div>
      <div id="diff-out">
        ${store.diffRows === null ? "" : (
          store.diffRows.length
            ? `<table><thead><tr><th>${esc(t("colServer"))}</th><th>${esc(t("colStatus"))}</th><th>${esc(t("colFields"))}</th></tr></thead><tbody>
                ${store.diffRows.map((d) => `<tr><td class="mono">${esc(d.server)}</td><td><span class="pill warn">${esc(d.status)}</span></td><td class="mono small">${esc((d.fields || []).join(", ") || "—")}</td></tr>`).join("")}
              </tbody></table>`
            : `<div class="empty-state">${esc(t("noDiff"))}</div>`
        )}
      </div>
    `;
    diffPanel.querySelector("#btn-diff").onclick = async () => {
      const a = +diffPanel.querySelector("#diff-a").value;
      const b = +diffPanel.querySelector("#diff-b").value;
      store.diffPair = [a, b];
      try {
        store.diffRows = await postJson("/api/diff", { pair: [a, b] });
        onRender();
      } catch (err) {
        showToast(err.message, { error: true });
      }
    };
  } else {
    diffPanel.innerHTML = `<div class="panel-header"><h3 class="panel-title">${esc(t("diffTitle"))}</h3></div><div class="empty-state">${esc(t("needTwoConfigs"))}</div>`;
  }
  rightCol.appendChild(diffPanel);

  // Export panel
  const expPanel = document.createElement("section");
  expPanel.className = "panel";
  expPanel.innerHTML = `
    <div class="panel-header"><h3 class="panel-title">${esc(t("exportTitle"))}</h3></div>
    <div class="toolbar-group">
      <button class="btn sm" data-exp="md">Markdown (.md)</button>
      <button class="btn sm" data-exp="html">HTML (.html)</button>
      <button class="btn sm" data-exp="sarif">SARIF (.sarif)</button>
    </div>
  `;
  for (const btn of expPanel.querySelectorAll("[data-exp]")) {
    btn.onclick = async () => {
      try {
        await downloadExport(btn.dataset.exp);
      } catch (err) {
        showToast(err.message, { error: true });
      }
    };
  }
  rightCol.appendChild(expPanel);

  two.appendChild(rightCol);
  container.appendChild(two);
}
