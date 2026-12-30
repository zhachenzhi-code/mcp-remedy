"""Offline diagnostic catalog shared by producers, renderers and the MCP server."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from difflib import get_close_matches

from .models import DiagnosticIssue, Severity


@dataclass(frozen=True)
class Rule:
    code: str
    title: str
    default_severity: Severity
    fixable: bool
    summary: str
    remediation: str
    example: str

    def issue(self, *, fixable: bool | None = None, **details) -> DiagnosticIssue:
        return DiagnosticIssue(
            code=self.code,
            severity=self.default_severity,
            fixable=self.fixable if fixable is None else fixable,
            **details,
        )


MCP000 = Rule(
    "MCP000",
    "Configuration access denied",
    "error",
    False,
    "The current account cannot read the file, so its servers cannot be checked.",
    "Verify the path and grant the intended account read access to that file.",
    "Before: config.json denied to the client account\nAfter: config.json readable by that account",
)
MCP001 = Rule(
    "MCP001",
    "Unreadable configuration",
    "error",
    False,
    "Invalid syntax, encoding or document structure prevents reliable discovery.",
    "Check UTF-8 encoding, delimiters, duplicate keys and the client's server collection.",
    'Before: {"mcpServers": []}\nAfter: {"mcpServers": {}}',
)
MCP002 = Rule(
    "MCP002",
    "Invalid server entry",
    "error",
    False,
    "Each server needs a structured definition that the client can interpret.",
    "Use an object or table with the fields required by the client.",
    'Before: "demo": "runner"\nAfter: "demo": {"command": "runner"}',
)
MCP003 = Rule(
    "MCP003",
    "Missing transport",
    "error",
    False,
    "The client has no executable to launch or URL to contact.",
    "Specify a stdio command or an HTTP or SSE endpoint.",
    'Before: {}\nAfter: {"url": "https://example.org/mcp"}',
)
MCP004 = Rule(
    "MCP004",
    "Empty stdio command",
    "error",
    False,
    "A stdio server requires a non-empty executable name.",
    "Set command to the executable and put each argument in the args array.",
    'Before: {"type":"stdio","command":""}\nAfter: {"type":"stdio","command":"runner"}',
)
MCP005 = Rule(
    "MCP005",
    "Command not found",
    "error",
    True,
    "The executable cannot be located in the checked environment or working directory.",
    "Check installation and PATH. On Windows fix can remove literal quotes around existing .exe paths.",
    'Before: "command":"my-runner"\nAfter: "command":"/opt/mcp/bin/my-runner"',
)
MCP006 = Rule(
    "MCP006",
    "Missing working directory",
    "error",
    False,
    "Process startup can fail before any protocol messages if cwd is missing.",
    "Create the directory or set cwd to an existing project directory.",
    'Before: "cwd":"/old/project"\nAfter: "cwd":"/home/me/project"',
)
MCP007 = Rule(
    "MCP007",
    "Invalid HTTP endpoint",
    "error",
    False,
    "Invalid authorities, embedded credentials and fragments make requests unsafe or ambiguous.",
    "Use an HTTP(S) URL with a valid host and port. Configure credentials separately.",
    'Before: "url":"https://example.org:0/mcp#test"\nAfter: "url":"https://example.org/mcp"',
)
MCP008 = Rule(
    "MCP008",
    "Invalid server fields",
    "error",
    True,
    "Conflicting endpoints or invalid field types can change the meaning of a definition.",
    "Use one transport, string arguments and string-valued maps. Use fix for boolean strings and empty optional fields.",
    'Before: "args":"--stdio", "disabled":"false"\nAfter: "args":["--stdio"], "disabled":false',
)
MCP010 = Rule(
    "MCP010",
    "Server disabled",
    "info",
    False,
    "Disabled entries are skipped during probes and drift checks.",
    "Leave intentional exclusions in place. Enable the server if it should participate.",
    'Before: "disabled":true\nAfter: "disabled":false',
)
MCP011 = Rule(
    "MCP011",
    "Whitespace around command",
    "warning",
    True,
    "Surrounding whitespace can become part of the executable name.",
    "Preview fix --dry-run to remove outer whitespace and keep internal spaces.",
    'Before: "command":" runner "\nAfter: "command":"runner"',
)
MCP012 = Rule(
    "MCP012",
    "Whitespace around URL",
    "warning",
    True,
    "Some clients reject URLs padded with whitespace.",
    "Preview fix --dry-run to trim the endpoint.",
    'Before: "url":" https://example.org/mcp "\nAfter: "url":"https://example.org/mcp"',
)
MCP013 = Rule(
    "MCP013",
    "Undeclared VS Code input variable",
    "warning",
    False,
    "An ${input:...} reference does not match any entry declared in this file's top-level inputs list.",
    "Add the matching input id to the file's inputs array or fix the misspelled reference.",
    'Before: "${input:region_typo}"\nAfter: "${input:region}" with {"inputs":[{"id":"region","type":"promptString"}]}',
)
MCP014 = Rule(
    "MCP014",
    "Project configuration requires host trust",
    "info",
    False,
    "This project configuration was discovered statically, but the host client only loads it when the project is trusted.",
    "Confirm project trust in the host client. Pass --file explicitly to probe or edit this file directly.",
    "mcp-remedy check --file ./.codex/config.toml --probe",
)
MCP015 = Rule(
    "MCP015",
    "Shared configuration has diverging client interpretations",
    "warning",
    False,
    "Multiple selected clients can read this physical file, and their variable or placeholder rules resolve different launch parameters.",
    "Select one target client explicitly with --client ID before probing or connecting.",
    "mcp-remedy check --workspace-only . --client claude-code --probe",
)
WIN001 = Rule(
    "WIN001",
    "Windows batch runner",
    "warning",
    True,
    "Windows clients may fail to launch package runners supplied as batch shims.",
    "Preview fix --dry-run for a cmd /c wrapper. Use a native executable for complex shell arguments.",
    'Before: {"command":"npx","args":["demo"]}\nAfter: {"command":"cmd","args":["/c","npx","demo"]}',
)
WIN002 = Rule(
    "WIN002",
    "WindowsApps Python alias",
    "error",
    True,
    "The Microsoft Store alias may open the Store or fail to start an interpreter.",
    "Point command at an installed Python. Preview fix --dry-run to check the chosen path.",
    'Before: "command":"python"\nAfter: "command":"C:/Python312/python.exe"',
)
WIN003 = Rule(
    "WIN003",
    "Non-ASCII launch path or argument",
    "info",
    False,
    "A legacy code page can corrupt Unicode paths in server input or output.",
    "Keep the original path and use UTF-8 for Python server I/O if startup fails.",
    'Before: "env":{}\nAfter: "env":{"PYTHONUTF8":"1"}',
)
SEC001 = Rule(
    "SEC001",
    "Possible secret in environment",
    "warning",
    True,
    "A literal credential in an environment mapping can leak through shared configuration.",
    "Preview fix --extract-secrets --dry-run and configure the client environment. Rotate exposed keys.",
    'Before: "API_KEY":"example-literal-value"\nAfter: "API_KEY":"${env:API_KEY}"',
)
SEC002 = Rule(
    "SEC002",
    "Possible secret in HTTP header",
    "warning",
    False,
    "A saved authentication header can expose access to the remote service.",
    "Use the client's credential provider or environment reference. Rotate exposed tokens.",
    'Before: "Authorization":"Bearer example-literal-value"\nAfter: "Authorization":"Bearer ${env:TOKEN}"',
)
SEC003 = Rule(
    "SEC003",
    "Unpinned package launch",
    "warning",
    True,
    "A package runner can resolve a different release each time the server starts.",
    "Review the package. Use fix --pin-versions PINS.json for bare packages or latest tags.",
    "npx demo@1.2.3 or uvx demo==1.2.3",
)
SEC004 = Rule(
    "SEC004",
    "Broad filesystem access",
    "warning",
    False,
    "The filesystem server appears to expose a volume root or a home directory.",
    "Grant access only to the specific project directory needed.",
    "Use /work/project instead of /.",
)
SEC005 = Rule(
    "SEC005",
    "Sensitive launch options",
    "warning",
    False,
    "Shell interpretation, privileged containers or host mounts can expand access.",
    "Prefer direct argv execution and narrow, unprivileged mounts. Review shell syntax.",
    "Run the executable directly with separate arguments.",
)
SEC006 = Rule(
    "SEC006",
    "Remote transport or authentication review",
    "warning",
    False,
    "Non-loopback HTTP lacks transport encryption. Public HTTPS may rely on external credentials.",
    "Prefer HTTPS and verify how the client authenticates. Public read-only endpoints can be intentional.",
    "Use https://example.org/mcp with a client credential provider.",
)
SEC007 = Rule(
    "SEC007",
    "Unresolved environment reference",
    "warning",
    False,
    "A referenced variable is missing or empty in the checking process. Client environments can differ.",
    "Set the variable in the launching client or its secret store and check the reference syntax.",
    "Confirm SERVICE_TOKEN is available for ${env:SERVICE_TOKEN}.",
)
SEC008 = Rule(
    "SEC008",
    "Suspicious tool description",
    "warning",
    False,
    "A tool description resembles an instruction override or a request for hidden access to secrets.",
    "Review the provider and tool definition before enabling it. This is a heuristic finding.",
    "Describe the tool purpose without instructions to override the calling agent.",
)
PROTO001 = Rule(
    "PROTO001",
    "Invalid or missing tool input schema",
    "warning",
    False,
    "A tool needs an object input schema with well-formed common JSON Schema keywords.",
    "Check type, properties, items and required. Validate the full schema with a dedicated validator.",
    '{"type":"object","properties":{}}',
)
PROTO002 = Rule(
    "PROTO002",
    "Missing or verbose tool description",
    "warning",
    False,
    "Missing descriptions make selection harder. Descriptions over 1200 characters consume more context.",
    "Describe the purpose, important preconditions and result concisely.",
    "Find a project by its identifier.",
)
PROTO003 = Rule(
    "PROTO003",
    "Deeply nested tool schema",
    "warning",
    False,
    "A schema deeper than eight levels can make tool arguments difficult to construct.",
    "Flatten repeated wrappers or split the tool into smaller operations.",
    "Prefer a directly accessible project identifier.",
)
PROTO004 = Rule(
    "PROTO004",
    "Undocumented required property",
    "warning",
    False,
    "A required field is absent from the object's local properties. This can be intentional in composed schemas.",
    "Document required fields or verify the constraints are supplied by another schema.",
    '{"type":"object","properties":{"id":{"type":"string"}},"required":["id"]}',
)
PROTO005 = Rule(
    "PROTO005",
    "Non-JSON stdout output during stdio handshake",
    "warning",
    False,
    "The server wrote non-protocol text to stdout before or during MCP JSON-RPC framing. Strict clients can fail to parse stdout.",
    "Send server logs, banners, and diagnostics to stderr instead of stdout.",
    "Before: console.log('ready')\nAfter: console.error('ready')",
)
PROTO006 = Rule(
    "PROTO006",
    "Missing required MCP 2026-07-28 response field",
    "warning",
    False,
    "The server negotiated MCP 2026-07-28, but a JSON-RPC result omitted or mistyped required fields such as resultType, cacheScope, or ttlMs.",
    "Return resultType on all 2026-07-28 results, plus cacheScope ('private'|'public') and non-negative integer ttlMs on discover and list responses.",
    'Before: {"tools":[]}\nAfter: {"resultType":"complete","cacheScope":"private","ttlMs":0,"tools":[]}',
)
DUP001 = Rule(
    "DUP001",
    "Server definitions differ",
    "warning",
    False,
    "Enabled servers with the same name use different settings across clients or scopes.",
    "Inspect diff, then preview sync --dry-run if both clients should use the same definition.",
    "Before: editor runs v1, terminal runs v2\nAfter: both run v2",
)
TOOL001 = Rule(
    "TOOL001",
    "Duplicate tool name",
    "warning",
    False,
    "Multiple tool listings share a name, which can make tool selection ambiguous.",
    "Disable a redundant provider or assign distinct tool names where supported.",
    "Before: docs.search and web.search\nAfter: docs.search_docs and web.search_web",
)
PROBE001 = Rule(
    "PROBE001",
    "Live handshake failed",
    "error",
    False,
    "Initialization or tool discovery failed, so this server's tool inventory is incomplete.",
    "Check the reported stage, server logs, authentication and timeout. Retry only trusted servers.",
    "Before: initialize times out after 1 second\nAfter: check --probe --timeout 8 completes",
)

CATEGORIES = {
    "Configuration": (
        MCP000,
        MCP001,
        MCP002,
        MCP003,
        MCP004,
        MCP005,
        MCP006,
        MCP007,
        MCP008,
        MCP010,
        MCP011,
        MCP012,
        MCP013,
        MCP014,
        MCP015,
    ),
    "Windows": (WIN001, WIN002, WIN003),
    "Security": (SEC001, SEC002, SEC003, SEC004, SEC005, SEC006, SEC007, SEC008),
    "Protocol": (PROTO001, PROTO002, PROTO003, PROTO004, PROTO005, PROTO006),
    "Drift": (DUP001,),
    "Tools": (TOOL001,),
    "Probes": (PROBE001,),
}
RULES = {rule.code: rule for group in CATEGORIES.values() for rule in group}


def get_rule(code: str, extra: tuple[Rule, ...] = ()) -> Rule:
    key = code.strip().upper()
    for rule in extra:
        if key == rule.code:
            return rule
    if key not in RULES:
        match = get_close_matches(key, RULES, n=1)
        hint = (
            f"Did you mean {match[0]}?"
            if match
            else "Run 'mcp-remedy rules' for available codes."
        )
        raise ValueError(f"Unknown rule {code!r}. {hint}")
    return RULES[key]


def list_rules(code: str | None = None, extra: tuple[Rule, ...] = ()) -> dict:
    if code is not None:
        return {"rule": asdict(get_rule(code, extra))}
    return {"rules": [asdict(rule) for rule in (*RULES.values(), *extra)]}
