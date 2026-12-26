# mcp-remedy

[![CI](https://github.com/zhachenzhi-code/mcp-remedy/actions/workflows/ci.yml/badge.svg)](https://github.com/zhachenzhi-code/mcp-remedy/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/mcp-remedy.svg)](https://pypi.org/project/mcp-remedy/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](https://www.python.org/)

[English README](README.md)

**面向多 AI 编程客户端的 MCP Server 配置体检、真实握手探测、Token 审计、一键修复与跨端同步 CLI —— Windows 痛点优先，Python 3.11+ 零外部运行时依赖。**

![mcp-remedy 终端运行演示](docs/demo.svg)

如果你同时使用 Claude Desktop、Claude Code、Cursor、VS Code、Windsurf、Codex CLI、Gemini CLI 或 Antigravity，大概率遇到过这些“玄学”问题：
- `npx` 在终端里能跑，放到 Windows 桌面客户端里因为少了 `cmd /c` 直接静默挂掉；
- `python` 指向了微软商店 `WindowsApps\python.exe` 空壳别名（`os error 1920`）；
- Windows 用户名含中文或路径含空格导致启动失败；
- MCP 服务启动崩溃，但客户端只提示“连接关闭”，根本看不到 `stderr` 报错；
- 在 Cursor 里配好了一堆 MCP，换到 Claude Code 或 Codex（TOML 格式）又要重新手写一遍。

`mcp-remedy` 用一个轻量、零重依赖的命令行工具把这些问题一次解决。

---

## 核心特性

- **多客户端自动发现（`scan`）**：一键扫描本机与当前工作区下 **12 款主流 AI 客户端**的 MCP 配置文件。
- **静态体检 + Windows 专属规则（`check`）**：
  - 校验 JSON / JSONC / TOML 配置语法与字段结构
  - 检查可执行文件是否在 `PATH` 或指定路径存在
  - 检测 Windows 下 `npx` / `npm` / `pnpm` / `yarn` / `bunx` 缺少 `cmd /c` 包装
  - 识别微软商店 `WindowsApps` Python 空壳别名
  - 提示非 ASCII 路径、未转义空格路径风险，以及跨客户端同名配置漂移（`DUP001`）
  - 检测 `env` / HTTP Header 中硬编码的明文 API Key / Token
- **真实 MCP 协议握手探测（`check --probe`）**：
  - 实际启动 `stdio` 服务并完成标准 JSON-RPC 握手（`initialize` -> `notifications/initialized` -> `tools/list`）
  - 探测远程 `HTTP` / `SSE` MCP 端点
  - 输出启动耗时、服务版本、暴露的 Tool 数量、估算 Token 开销，以及失败时捕获的原始 `stderr`
- **上下文 Token 占用审计（`audit`）**：
  - 按 Server / Tool 统计工具 Schema 占用的 Prompt Token 比例（带 ASCII 占比条与 `A`–`D` 评级）
  - 标出体积臃肿的高耗工具，以及多服务间重名工具冲突（`TOOL001`）
- **安全自动修复（`fix`）与一键回滚（`restore`）**：
  - 一键修复 Windows 下 `npx` 等 Node 命令的 `cmd /c` 包装、替换失效的 `WindowsApps` Python 别名、修正空参数等常见问题
  - 修改前自动生成带时间戳的备份文件（`.bak.<timestamp>`），并可通过 `mcp-remedy restore` 随时列出与安全回滚
- **跨客户端配置同步（`sync`）**：
  - 支持任意受支持客户端之间同步 MCP 配置
  - 自动转换配置结构（`mcpServers` JSON <-> VS Code `servers` <-> Codex TOML <-> Zed `context_servers` <-> Continue MCP 列表）
  - 支持 `--dry-run` 差异预览、`--only` 按名称筛选、`--overwrite` 覆盖模式及自动备份
- **脱敏诊断报告导出（`check --report`）**：
  - 支持导出自动打码敏感 Token 的 `.md`（适合贴 GitHub Issue）或独立暗色 `.html` 排障报告。

---

## 快速开始

### 免安装直接运行（推荐 `uvx`）

```bash
uvx mcp-remedy scan
uvx mcp-remedy check --probe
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
| `claude-desktop` | Claude Desktop | JSON (`mcpServers`) | `%APPDATA%/Claude/claude_desktop_config.json` 等 |
| `claude-code` | Claude Code | JSON (`mcpServers`) | `~/.claude.json`、`<workspace>/.mcp.json` |
| `cursor` | Cursor | JSON (`mcpServers`) | `~/.cursor/mcp.json`、`<workspace>/.cursor/mcp.json` |
| `vscode` | VS Code | JSON (`servers`) | `%APPDATA%/Code/User/mcp.json`、`<workspace>/.vscode/mcp.json` |
| `windsurf` | Windsurf | JSON (`mcpServers`) | `~/.codeium/windsurf/mcp_config.json` |
| `codex` | Codex CLI | TOML (`[mcp_servers.*]`) | `~/.codex/config.toml` |
| `gemini-cli` | Gemini CLI | JSON (`mcpServers`) | `~/.gemini/settings.json` |
| `antigravity` | Antigravity | JSON (`mcpServers`) | `~/.gemini/antigravity/mcp_config.json` |
| `cline` | Cline (VS Code) | JSON (`mcpServers`) | `Code/User/globalStorage/saoudrizwan.claude-dev/...` |
| `roo-code` | Roo Code (VS Code) | JSON (`mcpServers`) | `Code/User/globalStorage/rooveterinaryinc.roo-cline/...` |
| `zed` | Zed | JSON (`context_servers`) | `%APPDATA%/Zed/settings.json` / `~/.config/zed/settings.json` |
| `continue` | Continue | JSON (`modelContextProtocolServers`) | `~/.continue/config.json` |

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
