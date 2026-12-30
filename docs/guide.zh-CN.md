# MCP Remedy 使用指南

[README](../README.zh-CN.md)

## 安装说明

通过 PyPI 安装 `mcp-remedy`（`pip install mcp-remedy` 或 `uvx mcp-remedy`）。Python 3.11+ 默认仅需标准库，Python 3.10 自动安装 `tomli`。

## 团队配置与兼容性契约

新增 CLI、JSON 输出、Bundle v1 和 7 个 MCP 工具的[兼容性契约](v1.md)。通过 [TOML 示例](examples/team.toml) 声明团队客户端、私有规则和按服务限定的豁免。仅在显式传入 `--config` 时加载，请先审核路径及规则。示例只做静态检查，预期返回一条 TEAM001 告警。

```sh
mcp-remedy --config docs/examples/team.toml check --client team --json
mcp-remedy contract outputs
```

可用 `contract cli`、`contract outputs`、`contract bundle` 和 `contract tools` 离线查看各契约。

## 本地面板

在浏览器里对比多个客户端的服务定义，查看规则说明和工具上下文占用。在当前源码目录中运行以下命令即可试用演示数据。

```sh
python -m pip install -e .
mcp-remedy ui --demo
```

按 `Ctrl+C` 停止。`ui` 和 `dashboard` 是同一命令，每次会话选择一种模式。

| 命令 | 检查范围 |
| --- | --- |
| `mcp-remedy ui --demo` | 仅使用模拟配置和结果，不读取用户配置，不启动配置中的程序。 |
| `mcp-remedy ui` | 只读扫描本机配置并显示静态告警。在客户端矩阵里点“全部客户端”可查看支持的 17 款客户端。 |
| `mcp-remedy ui --workspace-only .` | 只检查当前工作区。可改用 `--file 路径` 或 `--client 客户端ID` 缩小范围。 |
| `mcp-remedy ui --file ./trusted.json --allow-probes` | 启用“运行探测”按钮，点击后需再次确认。深度探测可能启动程序并携带凭据访问网络，请仅用于可信配置。 |

面板使用 Python 标准库，只监听 `127.0.0.1`，默认随机分配端口。`--no-browser` 只打印链接。**请勿分享包含会话令牌的完整链接。** 使用页面里的“刷新”重新扫描，浏览器重新载入后可从终端再次打开原链接。配置写入需显式启用 `--allow-writes`，详见[本地可视化控制台](../README.zh-CN.md#本地可视化控制台mcp-remedy-ui)。

矩阵表示配置结构状态。完成探测后才会显示实际连接状态和 Token 估算。重新扫描会清空上次探测结果。对比页只显示差异字段名称。可下载 HTML、Markdown 和 SARIF 2.1.0 报告，默认省略原始日志、命令行及本机路径。分享前仍应检查服务名和工具名。

### 持久会话调试台、权限一致性、自动表单与 OAuth 2.1 *(开发版)*

1. 运行 `mcp-remedy ui --file ./trusted.json --allow-probes`（如需同时编辑或新建自定义服务，可追加 `--allow-writes`）。
2. 后端按目标统一计算 `can_edit`、`can_probe`、`can_connect` 能力及中英文原因/下一步，并保留后端独立校验。未确认信任的 `.codex/config.toml` 项目配置、未声明或需宿主交互的 VS Code `${input:...}`、共享解释冲突的 `.mcp.json` 与已停用服务在矩阵与调试台中均会提前禁用受限操作，不会点击后才返回 HTTP 400。
3. 切换到 **会话调试台（Session Inspector）**（或在服务矩阵点击任意可连接服务的 **调试** 按钮），选择目标客户端与服务后点击 **连接会话** 并确认。远程 HTTP/SSE 服务与 CLI `mcp-remedy auth` 复用同一 `resolve_remote_oauth_url` 地址解析引擎，支持内存态 **OAuth 登录 / 清除令牌**。
4. 在 **工具** 页签中选择工具，在根据 `inputSchema` 自动生成的 **表单** 或 **原始 JSON** 模式中输入参数；连续多次点击 **执行工具** 时草稿与模式自动保留。
5. **会话失效与并发控制**：`SessionPool` 对同一键的并发建连做单飞共享、不同目标并行建连，每次 `acquire()` / `get_active()` 复用前先检查空闲超时，并在文件修订、客户端解释或显式转发环境变量（`env_vars`、`env_http_headers`、`bearer_token_env_var`）变化时自动关闭旧进程重建；无关环境变量变动继续复用。

单次调用请求上限为 64 KiB。图片、音频及内嵌资源以 MIME 类型和字节数摘要展示，超长输出标记 `[truncated]`。修改某个客户端配置时仅失效该路径对应的会话。可视化编辑预览会按字段展示 `新增 / 已修改 / 已删除 / 未变化`（如 `env.MODE`、`headers.Authorization`）及自动备份/重连说明，不暴露敏感原文、前缀、长度或摘要。自动脱敏无法识别所有隐私信息，共享屏幕前请检查参数及结果；面板导出的报告不包含调用参数、调用结果、本机路径和完整 Schema 正文。

### 工具可见性诊断（`--why-tool`）、CI 断言（`--require-tool`）与手动刷新差异对比

```sh
# 纯静态配置过滤检查（零启动、零联网）
mcp-remedy doctor --client codex --server docs --why-tool write

# 实时单轮探测诊断：为什么 AI 看不到 write 工具？
mcp-remedy doctor --client codex --server docs --probe --explain --why-tool write

# CI 指定工具门禁：要求唯一探测目标唯一返回 read 且未被配置过滤
mcp-remedy doctor --client codex --server docs --probe --require-tool read --json
```

- **三层结论严格分离**：服务端观测（`inventory_state` 明确区分 `not_probed`、`not_applicable`、`complete_empty`、`complete`、`complete_with_duplicates`、`pagination_interrupted`、`timeout`、`auth_denied`、`failed`）、当前配置过滤分析（Codex `enabled_tools`/`disabled_tools`、Gemini CLI `includeTools`/`excludeTools`——其中 Gemini CLI `includeTools` 支持精确名称及 `toolName(...)` 参数范围发现形式并保持 `excludeTools` 优先，仅代表工具发现而不保证任意参数运行时授权；未验证客户端/自定义文件/多作用域叠加保持 `unsupported_client`/`unknown` 且 `estimated_kept_count: null`）以及宿主会话可见性（恒为 `unknown`）。
- **`--require-tool` 退出码**：`0` 仅在清单完整、精确唯一匹配、过滤规则可判定且未排除、基础检查通过时返回；`1` 返回明确 `reason_code`（`tool_not_returned`、`tool_excluded`、`tool_duplicate`、`tool_visibility_unknown`、`pagination_interrupted` 等）；`2` 在未传 `--probe`/`--deep`、工具名非法、无匹配或多目标歧义时于启动前即失败。绝不调用 `tools/call`。
- **Web 控制台**：诊断页新增只读 **工具可见性与过滤分析** 查询栏（`POST /api/why-tool`，不隐式触发探测），支持中英文正文与跨客户端对照实时无重探切换；会话调试台新增手动 **刷新工具清单** 按钮（`POST /api/session/refresh-tools`），展示带时间戳的 `新增`/`移除`/`未变` 差异，刷新失败时保留旧清单并标记过期，对外递归脱敏配置级与运行时解析敏感值，且在 OAuth 切换账号、注销、过期或令牌轮换时同步失效同地址下跨别名/跨文件的所有 OAuth 会话（返回 `409` 与 `reconnect_required: true`，不误断独立静态凭据服务）。

### 八阶段诊断（`--explain`）、宿主交互输入与 `--require-probes`

```sh
# 纯静态八阶段解释（零进程启动、零网络请求）
mcp-remedy check --workspace-only . --explain
mcp-remedy doctor --workspace-only . --explain --json

# CI 强制探测门禁：0 探测或存在跳过目标时返回退出码 1
mcp-remedy check --file ./trusted.json --probe --require-probes --explain
```

- **八个观测阶段与深度明细**：`discovery` → `parse` → `input_resolution` → `executable_lookup` → `launch_or_connect` → `auth` → `negotiation` → `inventory`，严格基于实际执行记录标记 `passed`、`failed`、`not_run`、`not_applicable`、`unknown`；深度探测项（`ping`、`resources`、`prompts`）单列于 `deep_checks`，后续 `ping` 失败不会抹掉已通过的协议协商和工具枚举（不假设认证必然早于协商，协议兼容回退成功不记为最终失败）。
- **固定输出顺序**：影响 → 具体证据（含精确字段与缺失 ID，如 `env.REVIEW_REGION` 与 `region_typo`）→ 跨客户端对照（直接复用各对端经策略过滤后的单目标静态判定，扫描顺序无关，同名不代表同一后端）→ 最小下一步 → 尚未验证范围。
- **静态健康与宿主信任分离**：即使项目配置尚未确认宿主信任（如 `.codex/config.toml`），缺失命令等静态错误仍明确报 `status: "error"`，同时通过 `execution_eligibility: "host_trust_required"` 单独说明为何禁止自动探测。
- **宿主交互输入**：未声明 VS Code `${input:...}` 报 `MCP013`，已声明交互输入不误报缺失；两类在未取得实际值前均阻止创建子进程或发起网络请求。
- **客户端空值语义**：Claude Code 的 `${VAR:-default}` 仅在变量未定义时使用默认值，显式空串 `""` 保持为空串（空启动命令禁止执行）；Gemini CLI 支持 `${VAR}`、`$VAR`、`%VAR%`；OpenCode 支持 `{env:VAR}`。
- **旧版 JSON 兼容与探测覆盖统计**：未传 `--explain` 时保持原有 6 个顶层字段；传入 `--explain` 时追加结构化 `diagnoses` 与 `probe_coverage`（`selected`、`executed`、`passed`、`failed`、`skipped`、`skip_reasons`，纯静态模式另标 `not_requested`）。启动前拦截计入 `skipped` 而非 `executed`（请求探测时严格满足 `selected = executed + skipped`、`executed = passed + failed`），零探测时不会提示全部连接成功。

[查看终端演示](demo.svg)

如果你同时使用 Claude Desktop、Claude Code、Cursor、VS Code、Windsurf、Codex CLI、Gemini CLI 或 Antigravity，大概率遇到过这些“玄学”问题：
- `npx` 在终端里能跑，放到 Windows 桌面客户端里因为少了 `cmd /c` 直接静默挂掉；
- `python` 指向了微软商店 `WindowsApps\python.exe` 空壳别名（`os error 1920`）；
- Windows 用户名含中文或路径含空格导致启动失败；
- MCP 服务启动崩溃，但客户端只提示“连接关闭”，根本看不到 `stderr` 报错；
- 在 Cursor 里配好了一堆 MCP，换到 Claude Code 或 Codex（TOML 格式）又要重新手写一遍。

`mcp-remedy` 用一个轻量、零重依赖的命令行工具把这些问题一次解决。

---

## Token 审计与修复

在虚拟环境中从源码目录执行 `python -m pip install -e .`。Python 3.11 及以上默认模式仍只用标准库。

### 不启动服务也能审计工具成本

```sh
mcp-remedy audit --schema-file docs/examples/tools.json --context-window 200K --strict --budget 12000
mcp-remedy audit --schema-file docs/examples/tools.json --snapshot before.json
mcp-remedy audit --schema-file docs/examples/tools.json --baseline before.json --max-growth 200 --json
```

`--schema-file` 接受工具数组、包含 `tools` 的对象或完整的 JSON-RPC `result.tools` 响应。请先合并所有分页。多个文件可重复传入，文件名去掉扩展名后用作服务名，基线对比时请保持名称一致。离线审计跳过客户端发现，报告中省略描述和 Schema 正文。

- `--context-window` 接受正整数，或 `128K`（默认 128,000）、`200K`、`1M`。报告列出占用最高的服务、停用它可节省的 Token 数量和窗口占比，并指出超过 300 Token 的工具描述。
- 多次传入 `--baseline` 可对照多份历史快照。任一增长量超过 `--max-growth` 时退出码为 1。`--strict` 还会拦截预算超限和工具重名。参数错误、分页未合并或分词方式不一致时退出码为 2。
- JSON 字段 `comparisons` 返回所有对比结果。只有一份基线时也保留 `comparison`。旧版快照按估算处理，精确快照必须使用相同编码才能比较。

### 可选精确分词

首次联网时执行前两条命令，安装扩展并准备 [tiktoken 词表缓存](https://github.com/openai/tiktoken/blob/main/tiktoken/load.py)。若指定 `TIKTOKEN_CACHE_DIR`，离线执行时请使用同一目录。

```sh
python -m pip install -e ".[tiktoken]"
python -c "import tiktoken as t; t.get_encoding('o200k_base'); t.get_encoding('cl100k_base')"
mcp-remedy audit --schema-file docs/examples/tools.json --tokenizer o200k_base --require-exact
```

默认估算给每个工具预留 12 Token 包装开销。`exact` 按指定编码对每个工具的紧凑 JSON 单独计数，包含 annotations。客户端封装及模型的实际计费可能不同。缺少可选库或本地词表时会明确提示并回退到 `estimated`。加入 `--require-exact` 可禁止回退。MCP 工具 `audit_tokens` 也支持 `tokenizer`、`require_exact` 和整数 `context_window`。

### 先预览修复

```sh
mcp-remedy fix --file ./trusted.json --dry-run
mcp-remedy fix --file ./trusted.json --pin-versions docs/examples/pins.json --dry-run
mcp-remedy fix --file ./trusted.json --extract-secrets --dry-run --json
```

默认 `fix` 修正可明确判断的布尔字符串、清理空的可选字段，还可去掉 Windows 已存在的绝对路径 .exe 两端多余的引号。应用前请检查启用状态。`--pin-versions` 读取[本地版本表示例](examples/pins.json)中的格式，只给匹配的无版本或 `@latest` 包锁定版本，不覆盖显式范围，也不联网查询仓库。

`--extract-secrets` 只在显式启用后替换 stdio 的明文环境凭据。请先在客户端环境中设置所列变量并确认占位符语法，尤其是通用 JSON 文件。Codex 使用 [`env_vars` 转发](https://developers.openai.com/codex/mcp/)。工具不会输出明文或创建 `.env` 文件。**备份仍包含原值，请妥善保管**。同时使用 `--no-backup` 时，仅在当前环境变量与原值一致时写入。检查预览后再移除 `--dry-run`。

## 安全与自注册

在虚拟环境中安装 `mcp-remedy`（Python 3.11 及以上仅用标准库）。

```sh
mcp-remedy check --file ./trusted.json
mcp-remedy check --file ./trusted.json --deep --json --report checks.sarif
mcp-remedy self-install --to cursor --dry-run
mcp-remedy self-install --to cursor
```

- 静态 `check` 新增 `SEC003`–`SEC007`，检查 npx/uvx 版本锁定、文件系统授权范围、危险 shell 和容器参数、远程传输及环境变量。疑似公网 HTTPS 地址未显式配置凭据时只给出信息提示，客户端可能单独管理 OAuth 登录。
- `check --probe` 增加可疑工具指令检查（`SEC008`），命中时隐藏描述原文。`PROTO001`–`PROTO004` 分别检查常见 Schema 结构错误、描述缺失或超过 1,200 字符、嵌套超过 8 层、必填字段未声明。这些规则用于初筛，未覆盖完整 JSON Schema 规范，也不会下载外部引用。
- `check --deep` 包含普通探测，额外执行 `ping`，根据服务端声明的能力分页列出资源和提示词。JSON 中的 `timings_ms` 记录每次请求的耗时。MCP 工具 `check_configs` 也接受 `deep: true`。**仅对可信配置运行探测**，它可能启动本地程序并携带凭据访问远端。探测不会调用工具或读取资源内容。
- HTTP 401/403 诊断会分析 Bearer 响应。深度探测遇到 Bearer 401 时还可读取同源 HTTPS 受保护资源元数据，不转发凭据、不跟随重定向、不代为登录。
- `self-install` 将 `mcp-remedy serve` 注册到[支持的客户端](compatibility.md)或指定的 JSON、JSONC、TOML 文件。先用 `--dry-run` 预览目标。默认备份已有文件，重复注册相同条目会跳过写入。遇到重名可用 `--name` 改名，或用 `--overwrite --dry-run` 预览覆盖。请保留注册时使用的 Python 环境和软件包。

## 命令和集成

可直接通过 PyPI 免安装运行（Python 3.11 及以上只用标准库，3.10 需要 `tomli`）：

```bash
uvx mcp-remedy --version
uvx mcp-remedy rules WIN001
uvx mcp-remedy matrix --workspace .
```

### 查询内置诊断规则字典（`rules`）

```bash
mcp-remedy rules
mcp-remedy rules WIN001
mcp-remedy rules --json
```

当前分支列出 35 条诊断规则（`MCP000`–`MCP008`、`MCP010`–`MCP015`、`WIN001`–`WIN003`、`SEC001`–`SEC008`、`PROTO001`–`PROTO006`、`DUP001`、`TOOL001`、`PROBE001`）的严重级别、自动修复能力、成因说明、修复建议与前后示例，同时在 `mcp-remedy serve`（`list_rules` 工具）和 SARIF 2.1.0 报告中复用。

### 从离线模板添加服务

```bash
mcp-remedy templates --json
mcp-remedy add filesystem --to cursor --name docs --arg /absolute/path/to/docs --dry-run
mcp-remedy add memory --to .vscode/mcp.json --env MEMORY_FILE_PATH=notes.jsonl
mcp-remedy add github --to codex --json
```

`templates` 列出服务用途、传输方式和所需环境变量。内置模板包括 `filesystem`、`github`、`fetch`、`memory`、`postgres`、`sqlite`、`playwright`、`sequential-thinking`、`brave-search` 和 `context7`。生成配置时无需联网。之后启动服务时，`npx`、`uvx` 或 Docker 可能下载依赖，请先检查命令。[SQLite 参考实现已归档](https://github.com/modelcontextprotocol/servers-archived)。

用 `--name` 指定别名，重复使用 `--arg` 和 `--env KEY=VALUE` 可逐项添加参数和环境变量。以短横线开头的参数可写成 `--arg=--flag`。用 `--arg` 为 filesystem 指定允许访问的目录，或为 SQLite 指定数据库文件。省略路径会保留 `${MCP_ROOT}` 或 `${SQLITE_DB_PATH}`。凭据默认使用占位符，直接传入 `--env` 的明文会写入配置，也可能留在命令历史中。Windows 下会自动为 `npx` 等批处理命令添加 `cmd /c`，遇到不安全的 shell 元字符时拒绝包装。可用 `--raw-command` 保留原命令。

### 迁移服务配置

```bash
mcp-remedy export --from cursor -o profile.json --only docs,github
mcp-remedy import profile.json --to codex --only docs --dry-run
mcp-remedy import profile.json --to codex --only docs
```

`export` 写入新的 JSON 文件，包含 `schema_version: 1`、按服务名索引的 `servers` 和排序后的 `required_env`。用逗号分隔 `--only` 和 `--exclude` 的服务名。默认跳过已禁用的服务，加 `--include-disabled` 可导出并在导入时保留禁用状态。

默认把识别出的敏感环境变量值、HTTP 凭据、含密钥的参数和带凭据的 URL 替换成 `${VAR_NAME}`。**分享前请检查文件**，尤其是自定义参数、路径和名称。`--include-secrets` 会导出明文。例如，名为 `remote` 的服务若在 URL 中包含用户凭据或查询参数，整个 URL 会替换为 `${REMOTE_URL}`。导入时会先校验所有服务，再读取目标配置，即使使用 `--only` 也一样。导入保留占位符，不读取本机密钥。启动服务前，请按目标客户端的变量语法或密钥管理方式配置凭据。外部配置包可能指定可执行命令，导入前请先审核。

`add` 和 `import` 复用 `sync` 的校验、原子写入和 JSONC 注释保留机制。默认跳过同名服务，用 `--overwrite` 可替换。用 `--dry-run` 预览，`--no-backup` 跳过已有目标文件的备份，`--json` 输出机器可读结果。若发现多个全局配置，请指定文件路径。

### 对比各客户端的服务配置

```bash
mcp-remedy matrix
mcp-remedy matrix --workspace .
mcp-remedy matrix --workspace-only . --json
mcp-remedy matrix --workspace . --workspace-only --client cursor
```

```text
Server      cursor  vscode
----------  ------  --------
filesystem  ok      -
github      drift   drift
memory      ok      disabled
```

每行对应一个服务名。`ok` 表示定义结构有效，且与其他已启用的有效同名配置一致。可迁移字段有差异时，所有参与对比的同名配置都会标记为 `drift`。`disabled` 表示已禁用，不参与对比。`-` 表示缺失，`err` 表示定义无效或文件无法解析。此命令不会启动服务。用 `diff` 查看差异字段，用 `check` 排查具体问题。

`--workspace` 同时检查全局和项目配置。执行 `matrix` 时，单独使用 `--workspace-only` 会采用 `--workspace` 指定的目录，未指定时使用当前目录。同一客户端有多个配置时，列名附带作用域，必要时再加序号。JSON 包含列名列表 `clients`、行列表 `rows`（每行含 `server` 和按列名索引的 `cells`），以及无法读取的列名列表 `errors`。矩阵生成成功时退出码为 0，即使存在差异或错误单元格。

### 启用命令行补全

在当前终端运行对应的命令即可补全子命令、选项、全部 17 个客户端 ID 和 10 个模板名。生成器只输出脚本，不修改终端配置文件。

```bash
# Bash
source <(mcp-remedy completion bash)

# Zsh
autoload -Uz compinit && compinit
source <(mcp-remedy completion zsh)
```

```powershell
# PowerShell
mcp-remedy completion powershell | Out-String | Invoke-Expression
```

### 作为 MCP 服务运行

在可信客户端中启动 `mcp-remedy serve` 或 `python -m mcp_remedy serve`。使用 `mcpServers` 的客户端可合并以下配置。

```json
{
  "mcpServers": {
    "remedy": { "command": "mcp-remedy", "args": ["serve"] }
  }
}
```

`mcp-remedy serve` 通过标准输入输出收发逐行 JSON-RPC 消息，默认提供 **13 个** 工具（仅在显式启动 `mcp-remedy serve --allow-writes` 时增加受 `confirm: true` 与 `expected_revision` 保护的 `apply_edit`）：

- **纯静态 / 只读与规划（`readOnlyHint: true`）**：`scan_configs`、`explain_configs`（纯静态八阶段诊断，零启动、零联网）、`diff_configs`、`list_backups`、`server_matrix`、`list_rules`、`inspect_client_capabilities`、`plan_edit`（含字段级脱敏 `field_changes`）、`plan_fix`、`plan_sync` 与 `snapshot_schema`。
- **可选实时探测（`readOnlyHint: false`）**：`check_configs`（默认静态，支持可选 `probe`、`deep`、`explain`、`timeout`、`jobs`）与 `audit_tokens`。

**仅对可信配置批准实时探测（`probe: true`、`deep: true` 或 `audit_tokens`）。** 工作区工具均支持可选 `client`、`workspace` 与 `workspace_only`，自动发现的未确认信任项目配置（如 `.codex/config.toml`）仅做静态检查，不参与自动批量探测。

### 先比较再同步

```bash
mcp-remedy diff --from cursor --to codex
mcp-remedy sync --from cursor --to codex --only filesystem --dry-run
```

`diff` 列出仅一端存在的服务和发生变化的字段名，隐藏字段值。比较范围包括传输类型、命令、参数、环境变量、URL、请求头、工作目录、启用状态和 Codex 请求头环境引用。客户端 ID 指向全局配置，项目配置可直接传文件路径。

`fix` 和 `sync` 会在写入前重新解析并核对候选文件，默认先备份，再替换目标。未涉及的服务保留原配置。修改过的 TOML 表可能重新排版并丢失表内注释，部分内联表需要手动编辑。`--overwrite` 会替换选中的服务定义，可能丢弃客户端专有字段。同步可能复制明文凭据，请检查源文件并妥善保管备份。涉及多个文件时，每个文件独立写入。

### 只查当前项目，追踪工具开销变化

```bash
mcp-remedy check --workspace-only . --strict
mcp-remedy check --workspace-only . --report findings.sarif
mcp-remedy check --file ./trusted.json --probe -j 4 --report report.html
mcp-remedy audit --file ./trusted.json --snapshot before.json
mcp-remedy audit --file ./trusted.json --baseline before.json --max-growth 200 --json
```

- 从仓库根目录运行可生成相对路径。即使检查退出码为 1，也可把 `findings.sarif` 上传到 [GitHub Code Scanning](https://docs.github.com/en/code-security/reference/code-scanning/sarif-files/sarif-support)。SARIF 2.1.0 报告会脱敏静态诊断和探测失败信息，仍保留文件路径。
- `--workspace-only DIR` 只查指定目录下的项目配置。`--workspace DIR` 同时查全局配置。项目配置链接若指向项目目录之外，扫描会拒绝读取。扫描所有客户端时，Claude Code 和 Copilot 共用的 `.mcp.json` 只处理一次，列在 Claude Code 下。
- `check --probe` 和 `audit` 都可能启动程序、继承当前环境变量，并携带配置中的凭据联系远端。请先用 `scan`、静态 `check` 或 `diff` 检查配置。避免在未审核的外部贡献上运行实时探测。
- `-j` 接受 1 到 32，默认串行。结果保留发现顺序。对声明有工具的服务，会逐页获取工具。单条响应上限 4 MiB，每个服务最多 100 页、10,000 个工具。
- HTTP 探测支持静态请求头和 Codex 环境变量引用。不会弹出 OAuth 登录、跟随重定向或模拟所有客户端的变量展开规则。报告和 JSON 会遮盖常见凭据，外发前仍需人工检查。
- `--snapshot` 要求使用新的 JSON 文件名。只有审计完整时才写入客户端、范围、服务名、工具名、分词方式和 Token 数量。快照省略路径、参数和工具描述。前后两次请使用相同筛选条件。总数累加选中配置的工具，含重复项。`--max-growth 200` 允许最多增加 200 个 Token。估算值与具体模型的分词结果可能不同。
- 配置与协议参考 [MCP 传输规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)、[OpenCode](https://opencode.ai/docs/mcp-servers/) 和 [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers)。

### 退出码

- `0` 表示完成且未触发失败条件（启用 `--require-probes` 时要求所有选中的已启用目标均完成探测并通过）。
- `1` 表示检查出错、实时探测失败、审计不完整、增长超限、`diff` 发现配置差异、`--strict` 下存在警告/预算超限/重名工具，或 `--require-probes` 下 0 探测/存在跳过目标。
- `2` 表示参数、策略文件、路径或操作有误。

---

## 核心特性

- **多客户端自动发现（`scan`）** 支持扫描本机与当前工作区下 **17 款 AI 客户端**的 MCP 配置文件。
- **静态体检 + Windows 专属规则（`check`）**：
  - 校验 JSON / JSONC / TOML 配置语法与字段结构
  - 检查可执行文件是否在 `PATH` 或指定路径存在
  - 检测 Windows 下 `npx` / `npm` / `pnpm` / `yarn` / `bunx` 缺少 `cmd /c` 包装
  - 识别微软商店 `WindowsApps` Python 空壳别名
  - 提示非 ASCII 路径和跨客户端同名配置漂移（`DUP001`）
  - 检测 `env` / HTTP Header 中硬编码的明文 API Key / Token
- **真实 MCP 协议握手探测（`check --probe`）**：
  - 实际启动 `stdio` 服务并完成标准 JSON-RPC 握手（`initialize` -> `notifications/initialized` -> `tools/list`）
  - 探测远程 `HTTP` / `SSE` MCP 端点
  - 输出启动耗时、服务版本、暴露的 Tool 数量、估算 Token 开销，以及失败时捕获的经脱敏处理的 `stderr`
- **上下文 Token 占用审计（`audit`）**：
  - 按 Server / Tool 统计工具 Schema 占用的 Prompt Token 比例（带 ASCII 占比条与 `A`–`D` 评级）
  - 标出体积臃肿的高耗工具，以及多服务间重名工具冲突（`TOOL001`）
- **安全自动修复（`fix`）与一键回滚（`restore`）**：
  - 一键修复 Windows 下 `npx` 等 Node 命令的 `cmd /c` 包装、替换失效的 `WindowsApps` Python 别名、清理命令与 URL 首尾空白等常见问题
  - 修改前自动生成带时间戳的备份文件（`.bak.<timestamp>`），并可通过 `mcp-remedy restore` 随时列出与安全回滚
- **跨客户端配置同步（`sync`）**：
  - 支持任意受支持客户端之间同步 MCP 配置
  - 自动转换配置结构（`mcpServers` JSON <-> VS Code `servers` <-> Codex TOML <-> Zed `context_servers` <-> Continue MCP 列表）
  - 支持 `--dry-run` 差异预览、`--only` 按名称筛选、`--overwrite` 覆盖模式及自动备份
- **脱敏诊断报告导出（`check --report`）**：
  - 支持导出自动脱敏的 Markdown、独立 HTML 或 SARIF 2.1.0 报告。

---

## 快速开始

### 运行已发布版本（推荐 `uvx`）

```bash
uvx mcp-remedy scan
uvx mcp-remedy check
```

### 安装为全局命令

```bash
uv tool install mcp-remedy
# 或使用 pip
pip install mcp-remedy
```

---

## 常用命令示例

```bash
# 1. 扫描本机及当前项目下的所有 MCP 配置
mcp-remedy scan --workspace .

# 2. 静态体检所有已发现的配置
mcp-remedy check

# 3. 静态体检 + 真实 MCP 握手测试（含耗时、Tool 数与 stderr 捕获）
mcp-remedy check --probe --timeout 8

# 4. 仅检查指定客户端或指定配置文件
mcp-remedy check --client cursor --probe
mcp-remedy check --file ~/.cursor/mcp.json --probe

# 5. 预览并一键修复常见配置问题（会自动创建备份）
mcp-remedy fix --dry-run
mcp-remedy fix --client claude-desktop

# 6. 跨客户端同步（例如从 Cursor 同步到 Codex CLI，自动转 TOML）
mcp-remedy sync --from cursor --to codex --dry-run
mcp-remedy sync --from cursor --to codex --only github,filesystem

# 7. 审计 MCP 工具的 LLM 上下文 Token 占用与重名工具冲突
mcp-remedy audit --budget 12000

# 8. 导出自动脱敏的 Markdown / HTML 诊断报告
mcp-remedy check --probe --report mcp-report.html

# 9. 查看历史备份并一键回滚
mcp-remedy restore --list
mcp-remedy restore --client cursor
```

---

## 支持的客户端

| Client ID | 客户端 | 配置格式 | 默认配置路径 |
| --- | --- | --- | --- |
| `opencode` | OpenCode | JSONC（`mcp.servers` 或旧版 `mcp`） | `~/.config/opencode/opencode.json[c]`、`<workspace>/[.opencode/]opencode.json[c]` |
| `copilot` | GitHub Copilot CLI | JSON（`mcpServers`） | `~/.copilot/mcp-config.json` 或 `COPILOT_HOME`、`<workspace>/.github/mcp.json`、`<workspace>/.mcp.json` |
| `claude-desktop` | Claude Desktop | JSON (`mcpServers`) | `%APPDATA%/Claude/claude_desktop_config.json` 等 |
| `claude-code` | Claude Code | JSON (`mcpServers`) | `~/.claude.json`、`<workspace>/.mcp.json` |
| `cursor` | Cursor | JSON (`mcpServers`) | `~/.cursor/mcp.json`、`<workspace>/.cursor/mcp.json` |
| `vscode` | VS Code | JSON (`servers`) | `%APPDATA%/Code/User/mcp.json`、`<workspace>/.vscode/mcp.json` |
| `windsurf` | Windsurf | JSON (`mcpServers`) | `~/.codeium/windsurf/mcp_config.json` |
| `codex` | Codex CLI | TOML (`[mcp_servers.*]`) | `~/.codex/config.toml`、`<workspace>/.codex/config.toml` *（项目信任提示 `MCP014`）* |
| `gemini-cli` | Gemini CLI | JSON (`mcpServers`) | `~/.gemini/settings.json` |
| `antigravity` | Antigravity | JSON (`mcpServers`) | `~/.gemini/antigravity/mcp_config.json`、`~/.gemini/config/mcp_config.json` |
| `trae` | Trae | JSON (`mcpServers`) | %APPDATA%、macOS Application Support 或 XDG 配置目录下的 `Trae/User/mcp.json`、`~/.trae/mcp.json`、`<workspace>/.trae/mcp.json` |
| `amazon-q` | Amazon Q CLI | JSON (`mcpServers`) | `~/.aws/amazonq/mcp.json` |
| `kiro` | Kiro | JSON (`mcpServers`) | `~/.kiro/settings/mcp.json`、`<workspace>/.kiro/settings/mcp.json` |
| `cline` | Cline (VS Code) | JSON (`mcpServers`) | `Code/User/globalStorage/saoudrizwan.claude-dev/...` |
| `roo-code` | Roo Code (VS Code) | JSON (`mcpServers`) | `Code/User/globalStorage/rooveterinaryinc.roo-cline/...` |
| `zed` | Zed | JSON (`context_servers`) | `%APPDATA%/Zed/settings.json` / `~/.config/zed/settings.json` |
| `continue` | Continue | JSON (`modelContextProtocolServers`) | `~/.continue/config.json` |
