# mcp-remedy

[![CI](https://github.com/zhachenzhi-code/mcp-remedy/actions/workflows/ci.yml/badge.svg)](https://github.com/zhachenzhi-code/mcp-remedy/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/mcp-remedy.svg)](https://pypi.org/project/mcp-remedy/)
[![Glama MCP Server](https://glama.ai/mcp/servers/zhachenzhi-code/mcp-remedy/badges/score.svg)](https://glama.ai/mcp/servers/zhachenzhi-code/mcp-remedy)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](https://www.python.org/)

[English README](README.md)

**面向 17 款 AI 客户端的本地 MCP 配置管理、跨端兼容性诊断与实时调试平台。** Python 3.11+ 默认仅需标准库（零外部运行时依赖；Python 3.10 安装 `tomli`）。

## 安装与快速上手

```sh
pip install mcp-remedy
# 或免安装直接运行：
uvx mcp-remedy --version
```

> 请仅对可信配置启用实时探测与会话——实时操作会启动配置中的本地程序或访问远端接口。

```sh
# 静态检查、八阶段定位与单工具可见性排查
mcp-remedy check --client cursor
mcp-remedy check --workspace-only . --explain
mcp-remedy doctor --client codex --server docs --probe --explain --why-tool write
mcp-remedy doctor --client codex --server docs --probe --require-tool read
mcp-remedy check --file ./trusted.json --probe --require-probes --explain

# 事务化编辑、跨端同步与本地可视化控制台
mcp-remedy edit github --to cursor --set-env MODE=debug --dry-run
mcp-remedy sync --from cursor --to codex --dry-run
mcp-remedy ui --allow-writes --allow-probes
```

| 工作流 | 命令 |
| --- | --- |
| 扫描配置、查看客户端能力与差异对比 | `scan`、`clients`、`matrix`、`diff`、`snapshot-schema` |
| 诊断故障、八阶段定位、审计 Token 与规则 | `check`（`--explain`、`--require-probes`）、`doctor`（`--why-tool`、`--require-tool`）、`audit`、`rules` |
| 编辑、添加、启停、修复与回滚配置 | `edit`、`add`、`enable`、`disable`、`remove`、`fix`、`restore` |
| 实时调试工具、资源、提示词与 OAuth 登录 | `call`、`resource`、`prompt`、`auth` |
| 跨端迁移、本地可视化控制台与 MCP 服务 | `sync`、`export`、`import`、`ui`、`serve`、`self-install`、`contract` |

[完整指南](docs/guide.zh-CN.md) · [客户端兼容性与实测证据](docs/compatibility.md) · [团队规则与契约](docs/v1.md) · [更新记录](CHANGELOG.md)

## 静态检查、八阶段 `--explain` 与宿主交互输入

- **静态检查（`mcp-remedy check`）** 零进程启动、零联网请求。按各客户端真实语法解析变量与输入引用（Claude Code 区分未定义与显式空串的 `${VAR:-default}`、Gemini CLI 的 `${VAR}`/`$VAR`/`%VAR%`、OpenCode 的 `{env:VAR}`、Codex 的 `env_vars`、VS Code 的 `${input:...}`），检查缺失可执行文件、硬编码凭据与跨端漂移。
- **宿主交互输入阻断**：VS Code `${input:...}` 会对照文件顶层 `inputs[]` 校验；未声明或拼写错误报 **`MCP013`** 并指出具体字段和 ID，已声明的交互输入不误报缺失，且两类在未取得实际值前均在 CLI、Web、MCP、单次 `call` 与持久会话中统一阻止启动/连接。
- **八阶段诊断（`--explain`）、单工具可见性排查（`--why-tool`）与 CI 门禁（`--require-tool` / `--require-probes`）**：为 `check` 和 `doctor` 增加 `--explain`（覆盖 8 个阶段、具体证据、选中配置内的跨客户端对照与探测覆盖统计）；使用 `--why-tool NAME`（纯静态或搭配 `--probe`）回答“服务已连上，为什么 AI 看不到某个工具？”，严格区分服务端原始返回、客户端过滤规则（Codex `enabled_tools`/`disabled_tools`、Gemini CLI `includeTools`/`excludeTools`，未验证客户端标为未知而非允许）与宿主会话可见性（恒为未验证）；在 CI 中使用 `--require-tool NAME` 断言单一探测目标唯一返回该工具且未被配置过滤（绝不调用 `tools/call`，参数/多目标歧义启动前即报退出码 `2`），搭配 `--require-probes` 可防止 0 探测或未确认信任配置（`MCP014`）被静默跳过。

## 本地可视化控制台（`mcp-remedy ui`）

`mcp-remedy ui` 使用原生 ES Modules（零前端打包链）在 `127.0.0.1` 提供本地控制平面，具备私密会话令牌、严格 CSP、深浅主题与中英文切换。可运行 `mcp-remedy ui --demo` 体验纯合成数据（不读取本机文件）。

- **权限开关与前后端一致**：默认只读；写入配置需显式 `--allow-writes`，实时会话与探测需显式 `--allow-probes`。后端按目标返回 `can_edit`、`can_probe`、`can_connect` 与中英文原因/下一步，并保留后端独立校验；受限条目（未确认信任的 Codex 项目配置、未解析 VS Code 输入、共享配置解释冲突、已停用条目）在界面直接禁用受限按钮并给出原因，避免点击后才触发 HTTP 400。
- **服务矩阵（Servers & Matrix）**：查看配置结构状态（`配置有效`、`有差异`、`无效`、`已停用`）、受限标识及开关支持模式；内置可视化 **编辑服务**（展示脱敏的**字段级变更摘要**——新增/已修改/已删除/未变化，零明文/前缀/长度/摘要）、**+ 新建服务**、**+ 从模板添加**、**同步**、**安全修复** 与 **备份与还原**。
- **会话调试台（Session Inspector，需 `--allow-probes`）**：基于 `SessionPool` 复用持久进程（同键并发单飞共享、跨目标并行建连、直接 `acquire` 前空闲超时回收，以及文件修订/客户端解释/显式转发环境变量变化时自动失效，无关变量变化保持复用），支持手动 **刷新工具清单** 及前后增删差异对比（失败时保留旧清单并标记过期、不同认证身份严格隔离），并提供保留草稿参数的 **JSON Schema 自动表单**、**资源**、**提示词**、脱敏 **Stderr 日志**、**Ping** 与内存态 **OAuth 2.1** 控制。
- **诊断与 Token（Diagnostics & Tokens）**：内置交互式 **工具可见性与过滤分析** 查询栏（仅查静态配置或已有探测快照，绝不隐式触发实时探测）、带具体字段与 ID 详情的诊断表、八阶段诊断定位卡片与探测覆盖统计、Token 预算占比、跨客户端字段对比及脱敏 Markdown / HTML / SARIF 2.1.0 导出。

请勿分享终端输出的本机私密链接。

![MCP Remedy 本地面板，展示跨客户端服务矩阵、状态指标栏及中文界面](docs/dashboard-zh.png)

## 事务化配置编辑与字段级脱敏预览

所有配置修改统一走 `MutationEngine`：保留 JSONC 注释、TOML 结构与未知自定义字段，校验文件修订防止并发覆盖，预览输出字段级脱敏变更（如 `env.MODE: modified`、`headers.Authorization: credential replaced`）及备份/重连提示，并自动生成 `.bak.*` 备份（`--no-backup` 可跳过）。空操作不写盘也不生成备份。

```sh
mcp-remedy clients cursor --json
mcp-remedy edit github --to cursor --set-env LOG_LEVEL=debug --dry-run
mcp-remedy disable github --to gemini-cli --dry-run
mcp-remedy remove github --to .vscode/mcp.json --dry-run
```

对不读取配置文件单服务开关的客户端（Cursor、VS Code、Claude Desktop、Claude Code、Copilot CLI、Zed、Continue、Trae），会明确拒绝写入无效字段；对 Gemini CLI 则通过原生 `mcp.excluded` 列表启停。

## 双轨协议（`2026-07-28` + 旧版）、调试与 OAuth 2.1

支持无状态 **MCP `2026-07-28`**（`server/discover`、单请求 `_meta`、HTTP 路由头、`-32022` 回退、MRTR `resultType: "input_required"`）及有状态 **`2025-11-25` ~ `2024-11-05`** 服务端。

```sh
# 试调工具、读取资源、渲染提示词
mcp-remedy call --client cursor --server filesystem --tool list_directory --args '{"path":"."}'
mcp-remedy resource --client cursor --server filesystem --uri file:///workspace/README.md
mcp-remedy prompt --client cursor --server docs --name summarize --args '{"topic":"mcp"}'

# 统一 OAuth 2.1 端点解析与浏览器 PKCE S256 登录（仅存内存，永不落盘）
mcp-remedy auth discover --url https://mcp.example.com/mcp
mcp-remedy auth login --client opencode --server remote-docs --probe
```

## 让 AI 助手自主管理 MCP（`mcp-remedy serve`）

运行 `mcp-remedy self-install --to cursor` 即可注册 `mcp-remedy serve`。默认通过双轨 `2026-07-28` + 旧版 stdio JSON-RPC 提供 **13 个** 诊断与规划工具：

- 纯静态 / 只读与规划（`readOnlyHint: true`）：`scan_configs`、`explain_configs`、`diff_configs`、`list_backups`、`server_matrix`、`list_rules`、`inspect_client_capabilities`、`plan_edit`、`plan_fix`、`plan_sync`、`snapshot_schema`。
- 可选实时探测（`readOnlyHint: false`）：`check_configs`（支持可选 `probe`、`deep`、`explain`）与 `audit_tokens`。
- 显式写入（仅在 `serve --allow-writes` 时暴露）：`apply_edit`（需 `confirm: true` 与 `expected_revision`）。

## 退出码

- `0`：执行完成且无错误（未开启 `--strict` 时忽略告警；开启 `--require-probes` 时所有选中启用目标均完成探测并通过）。
- `1`：存在诊断错误、实时探测失败、审计不完整、Token 增长超限、`diff` 发现差异、`--strict` 下存在告警，或 `--require-probes` 下 0 探测/存在跳过目标。
- `2`：命令行参数错误、显式目标文件不存在或策略文件无效。

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。欢迎反馈问题或提交经过真实客户端验证的兼容性报告（见 [CONTRIBUTING.md](CONTRIBUTING.md)）。
