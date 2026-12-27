# Client compatibility · 客户端兼容性

These results cover configuration handling in the 0.5 development branch. Each file is a hand-written example with fictitious values. The matrix uses the following evidence levels.

- **Fixture / 样本验证** — automated tests in a temporary home directory.
- **Client / 真机验证** — requires a recorded client version, OS and a successful connection from that client.
- **Reported / 社区反馈** — requires a link to the report and details of the tested setup.

当前 17 项都是样本验证。样本按客户端配置结构编写，未使用用户真实配置。另有独立进程测试用临时 Codex 配置启动本项目的 MCP 服务，完成握手、工具枚举和 ping。尚未逐个启动客户端验证。

| Client | Target and fixture | Example fields | Evidence |
| --- | --- | --- | --- |
| Amazon Q CLI | [`amazon-q`](../tests/fixtures/amazon-q.json) (JSON) | mcpServers, timeout | Fixture |
| Antigravity | [`antigravity`](../tests/fixtures/antigravity.json) (JSON) | mcpServers, remote serverUrl and headers | Fixture |
| Claude Code | [`claude-code`](../tests/fixtures/claude-code.json) (JSON) | mcpServers alongside projects | Fixture |
| Claude Desktop | [`claude-desktop`](../tests/fixtures/claude-desktop.json) (JSON) | mcpServers alongside preferences | Fixture |
| Cline | [`cline`](../tests/fixtures/cline.json) (JSON) | disabled, autoApprove and timeout | Fixture |
| [Codex CLI](https://developers.openai.com/codex/mcp/) | [`codex`](../tests/fixtures/codex.toml) (TOML) | mcp_servers, startup_timeout_sec, bearer_token_env_var | Fixture |
| [Continue](https://docs.continue.dev/customize/deep-dives/mcp) | [`continue`](../tests/fixtures/continue.json) (JSON) | Legacy JSON experimental.modelContextProtocolServers only. YAML is outside this test. | Fixture |
| GitHub Copilot CLI | [`copilot`](../tests/fixtures/copilot.json) (JSON) | Local entry with a tools allowlist | Fixture |
| Cursor | [`cursor`](../tests/fixtures/cursor.json) (JSON) | mcpServers, remote url with header placeholder | Fixture |
| Gemini CLI | [`gemini-cli`](../tests/fixtures/gemini-cli.json) (JSON) | timeout and trust | Fixture |
| [Kiro](https://kiro.dev/docs/mcp/configuration/) | [`kiro`](../tests/fixtures/kiro.json) (JSON) | disabled and autoApprove | Fixture |
| [OpenCode](https://opencode.ai/docs/mcp-servers/) | [`opencode`](../tests/fixtures/opencode.jsonc) (JSONC) | mcp.servers, command array and environment | Fixture |
| Roo Code | [`roo-code`](../tests/fixtures/roo-code.json) (JSON) | disabled and alwaysAllow | Fixture |
| Trae | [`trae`](../tests/fixtures/trae.json) (JSON) | mcpServers with stdio arguments and env | Fixture |
| [VS Code](https://code.visualstudio.com/docs/copilot/customization/mcp-servers) | [`vscode`](../tests/fixtures/vscode.jsonc) (JSONC) | servers, inputs and a JSONC comment | Fixture |
| Windsurf | [`windsurf`](../tests/fixtures/windsurf.json) (JSON) | mcpServers and disabled | Fixture |
| [Zed](https://zed.dev/docs/ai/mcp) | [`zed`](../tests/fixtures/zed.json) (JSON) | context_servers with a string command alongside theme | Fixture |

## Reproduce

From a checkout or unpacked source distribution, install into a persistent virtual environment and run the matrix.

```sh
python -m pip install -e .
python -m unittest discover -s tests -p "test_v05_install.py" -v
```

[The registration test](../tests/test_v05_install.py) checks discovery, parsed arguments and environment, a dry run without writes, insertion of the local stdio entry, preservation of the existing demo entry, a byte-identical second run, and byte-for-byte backup restoration. The example command `example-server` is never launched. The separate stdio test starts only `mcp-remedy serve` and checks the seven advertised tools.

[Protocol tests](../tests/test_v05_protocol.py) use controlled servers and simulated OAuth responses. The live inventory follows the MCP definitions for [tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools), [resources](https://modelcontextprotocol.io/specification/2025-11-25/server/resources) and [prompts](https://modelcontextprotocol.io/specification/2025-11-25/server/prompts). Challenge handling uses [MCP authorization](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization), [Bearer errors](https://www.rfc-editor.org/rfc/rfc6750) and [protected resource metadata](https://www.rfc-editor.org/rfc/rfc9728). The diagnostic never performs a login.
