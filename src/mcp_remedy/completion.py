"""Generate standalone completions from the same catalog as argparse."""

from __future__ import annotations

import argparse

from .discovery import CLIENT_REGISTRY
from .rules import RULES
from .templates import TEMPLATES


def _flags(parser: argparse.ArgumentParser) -> list[str]:
    return [flag for action in parser._actions for flag in action.option_strings]


def generate_completion(
    parser: argparse.ArgumentParser, shell: str, *, extra_clients=(), extra_rules=()
) -> str:
    commands = next(
        a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    )
    options = {key: _flags(command) for key, command in commands.items()}
    options["rules"].extend(RULES)
    options["rules"].extend(extra_rules)
    options["add"].extend(sorted(TEMPLATES))
    options["completion"].extend(
        next(a.choices for a in commands["completion"]._actions if a.dest == "shell")
    )
    root = " ".join([*commands, *_flags(parser)])
    clients = " ".join(sorted([*CLIENT_REGISTRY, *extra_clients]))
    if shell == "powershell":
        cases = "\n".join(
            f"            '{key}' {{ '{' '.join(values)}' }}" for key, values in options.items()
        )
        return _POWERSHELL % (clients, cases, root)

    cases = "\n".join(
        f"            {key}) choices=({' '.join(values)}) ;;" for key, values in options.items()
    )
    body = _CHOICES % (clients, cases, root)
    if shell == "bash":
        return _BASH % body
    if shell == "zsh":
        return _ZSH % body
    raise ValueError("Unsupported completion shell.")


_CHOICES = """    case "$prev" in
        --client|--from|--to) choices=(%s) ;;
        *) case "$cmd" in
%s
            *) choices=(%s) ;;
        esac ;;
    esac"""

_BASH = """_mcp_remedy() {
    local cur="${COMP_WORDS[COMP_CWORD]}" prev="${COMP_WORDS[COMP_CWORD-1]}"
    local cmd="${COMP_WORDS[1]}" word
    local -a choices
    [[ $cmd == --no-color ]] && cmd="${COMP_WORDS[2]}"
%s
    COMPREPLY=()
    for word in "${choices[@]}"; do
        if [[ $word == "$cur"* ]]; then COMPREPLY+=("$word"); fi
    done
}
complete -o default -F _mcp_remedy mcp-remedy"""

_ZSH = """#compdef mcp-remedy
_mcp_remedy() {
    local cmd="$words[2]" prev="$words[CURRENT-1]"
    local -a choices
    [[ $cmd == --no-color ]] && cmd="$words[3]"
%s
    compadd -- "${choices[@]}" || _files
}
compdef _mcp_remedy mcp-remedy"""

_POWERSHELL = """Register-ArgumentCompleter -Native -CommandName mcp-remedy -ScriptBlock {
    param($wordToComplete, $commandAst, $cursorPosition)
    $before = @($commandAst.CommandElements | Where-Object {
        $_.Extent.EndOffset -le ($cursorPosition - $wordToComplete.Length)
    } | ForEach-Object { $_.Extent.Text })
    $cmd = $before[1]
    if ($cmd -eq '--no-color') { $cmd = $before[2] }
    if ($before[-1] -in '--client', '--from', '--to') {
        $choices = '%s'
    } else {
        $choices = switch ([string]$cmd) {
%s
            default { '%s' }
        }
    }
    foreach ($word in $choices.Split(' ')) {
        if ($word.StartsWith($wordToComplete, [StringComparison]::OrdinalIgnoreCase)) {
            [System.Management.Automation.CompletionResult]::new($word, $word, 'ParameterValue', $word)
        }
    }
}"""
