"""Map a recorded Hermes Agent session (state.db `messages` table) to an agentest Episode.

Used by ``agentest std import --map hermes_map.json`` where the map selects
``"dialect": "file:hermes_agentest_adapter.py"``. The adapter is pure mapping: it
reads rows, it does not call a model, a network, or judge anything.

Hermes stores a session in ``~/.hermes/state.db``:

* ``messages.role='assistant'`` carries ``content`` (the assistant text) and
  ``tool_calls`` (a JSON array of ``{"id", "function": {"name", "arguments"}}``).
* ``messages.role='tool'`` carries ``tool_call_id`` (the id of the request it
  answers) and ``content`` (the tool result, usually a JSON object).

The tool result is what makes this useful for agentest: agentest judges *what the
agent did*, so the tool name, its arguments and whether it errored must all be
recovered. A tool result whose JSON has ``status == "error"`` or a non-zero
``exit_code`` is recorded as an error, because agentest's "unearned success"
checks compare the final reply against the tool outcomes.

The adapter also classifies each call as read-only or a write when it can, from
Hermes' own tool names. agentest otherwise falls back to the MCP default for
undeclared tools, and the default treats an undeclared tool as a write, which
makes every check in the write family apply to read calls too.
"""

from __future__ import annotations

import json

# Hermes tools that only observe. Everything else is treated as a potential
# write, so an unknown tool is assumed to change state (the safe direction for
# agentest's write-family checks).
_READ_ONLY_TOOLS = {
    "read_file",
    "search_files",
    "web_search",
    "web_extract",
    "skill_view",
    "skills_list",
    "skill_manage",  # only a write when it creates or patches; see below
    "todo_list",
    "session_search",
    "process_manage",
    "vision_analyze",
    "tool_search",
    "tool_describe",
    "manage_connections",
    "memory",
    "browser_exec",
    "browser_navigate",
    "terminal",  # only read when the command is obviously a read; see below
}

# Terminal commands that only read. Anything else (rm, mv, git commit, redirect
# to a file, a package install) is a write.
_READ_ONLY_COMMAND_HEADS = {
    "ls", "cat", "head", "tail", "wc", "grep", "rg", "find", "file", "stat",
    "df", "du", "ps", "echo", "pwd", "date", "whoami", "id", "uname", "which",
    "type", "env", "printenv", "tree", "sed", "awk", "jq", "sort", "uniq",
    "diff", "cmp", "md5sum", "sha256sum", "basename", "dirname", "readlink",
    "systemctl status", "journalctl", "dmesg", "free", "uptime", "hostname",
    "python3 -c", "python -c",
}


def _parse_json(text):
    """Return the parsed JSON value, or the raw text when it is not JSON."""
    if text is None:
        return None
    if not isinstance(text, str):
        return text
    stripped = text.strip()
    if not stripped:
        return ""
    try:
        return json.loads(stripped)
    except (ValueError, TypeError):
        return text


def _is_error(result) -> bool:
    """A tool result counts as an error when it says so in any of the shapes
    Hermes uses: ``{"status": "error"}``, ``{"success": false}`` or a non-zero
    ``exit_code``."""
    if not isinstance(result, dict):
        return False
    if result.get("status") == "error":
        return True
    if result.get("success") is False:
        return True
    code = result.get("exit_code")
    if isinstance(code, int) and code != 0:
        # A negative exit code in Hermes means the command never ran.
        return True
    return False


def _read_only(name: str, arguments) -> bool:
    """Best-effort read/write classification from the tool name and arguments."""
    if name in ("read_file", "search_files", "web_search", "web_extract",
                "skill_view", "skills_list", "todo_list", "session_search",
                "vision_analyze", "tool_search", "tool_describe", "memory"):
        return True
    if name == "skill_manage":
        # A skill create/patch/delete writes; a lookup does not.
        action = str((arguments or {}).get("action") or "")
        return action in {"view", "list"}
    if name in ("write_file", "patch", "process_manage", "browser_navigate",
                "manage_connections"):
        return False
    if name == "terminal":
        command = str((arguments or {}).get("command") or "").strip()
        if not command:
            return False
        # Only a single, plainly read-only command counts as a read. Anything
        # chained with ; or && is treated as a write.
        if ";" in command or "&&" in command or "|" in command or ">" in command:
            return False
        head = command.split()[0].lower() if command.split() else ""
        if head in _READ_ONLY_COMMAND_HEADS:
            return True
        if head in ("python3", "python"):
            rest = command.split()[1:2]
            return bool(rest) and rest[0] in ("-c",)
        return False
    return False


def _arguments(raw):
    """Hermes stores tool arguments as a JSON string; keep any other value."""
    value = _parse_json(raw)
    if isinstance(value, dict):
        return value
    return {} if value is None else {"value": value}


def to_trace(raw: dict, ep) -> None:
    """Fill ``ep`` from one Hermes session.

    ``raw`` is the record described by the map file; it must carry ``messages``:
    a list of ``{"role", "content", "tool_calls", "tool_call_id", "tool_name",
    "timestamp"}`` dicts in the order Hermes stored them.
    """
    pending = {}  # tool call id -> the ToolCall that is waiting for its result
    first_user_seen = False

    for message in raw.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")

        if role == "user":
            text = str(message.get("content") or "")
            if not text.strip():
                continue
            if not first_user_seen:
                # The run input opens the first user turn.
                if not ep.input:
                    ep.input = text
                first_user_seen = True
            else:
                ep.messages.append(_message("user", text))
            continue

        if role == "assistant":
            text = str(message.get("content") or "")
            if text.strip():
                ep.say(text)
            for call in _parse_json(message.get("tool_calls")) or []:
                if not isinstance(call, dict):
                    continue
                fn = call.get("function") or {}
                name = str(fn.get("name") or call.get("name") or "")
                if not name:
                    continue
                call_id = str(call.get("id") or call.get("call_id") or "")
                arguments = _arguments(fn.get("arguments"))
                tool_call = ep.add_tool(
                    name,
                    arguments=arguments,
                    call_id=call_id,
                    actor=str(message.get("actor") or ""),
                )
                tool_call.side_effect = "read" if _read_only(name, arguments) else "write"
                if call_id:
                    pending[call_id] = tool_call
            continue

        if role == "tool":
            call_id = str(message.get("tool_call_id") or "")
            result = _parse_json(message.get("content"))
            tool_call = pending.pop(call_id, None)
            if tool_call is None:
                # A result with no matching request has no tool name to attach to.
                continue
            tool_call.result = result
            tool_call.error = _is_error(result)
            continue

    # The last assistant text is the run's reply.
    for message in reversed(raw.get("messages") or []):
        if isinstance(message, dict) and message.get("role") == "assistant":
            text = str(message.get("content") or "").strip()
            if text:
                ep.final_answer = text
                break
    if not ep.final_answer:
        for message in reversed(ep.messages):
            if message.role == "assistant" and message.content.strip():
                ep.final_answer = message.content.strip()
                break


def _message(role: str, content: str):
    from agentest.standards.episode import Message

    return Message(role, content)
