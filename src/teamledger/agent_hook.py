"""Turn a coding agent's hook event into a record entry.

The developer keeps the agent they already use. Its hooks call
``teamledger hook``, which reads the hook's JSON from standard input. The
shape handled here is Claude Code's (``UserPromptSubmit`` and
``PostToolUse``).

What is stored is set by the detail level:

``minimal`` (default)
    That a prompt was given, which files the agent changed, and that a
    command or outside tool ran. No prompt text, no command text.
``full``
    Also the prompt text and the command text, cut to a fixed length.
"""

from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime, timezone
from typing import Any

from .record import AGENT, NewEntry

SOURCE = "claude-code"
MINIMAL = "minimal"
FULL = "full"

PROMPT_LIMIT = 2000
COMMAND_LIMIT = 500

_EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
_COMMAND_TOOLS = {"Bash", "PowerShell"}

_REMOTE = re.compile(r"[:/]([^/:]+/[^/]+?)(?:\.git)?/?$")


def _git(cwd: str, *args: str) -> str:
    try:
        done = subprocess.run(
            ["git", *args], cwd=cwd or None, capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def repo_of(cwd: str) -> str:
    """``owner/repo`` from the origin remote, else the folder name."""
    match = _REMOTE.search(_git(cwd, "remote", "get-url", "origin"))
    if match:
        return match.group(1)
    return os.path.basename(os.path.normpath(cwd)) if cwd else ""


def actor_of(cwd: str, env: dict[str, str] | None = None) -> str:
    """Whose agent this is: ``TEAMLEDGER_ACTOR``, else the git email."""
    env = os.environ if env is None else env
    if env.get("TEAMLEDGER_ACTOR"):
        return env["TEAMLEDGER_ACTOR"]
    email = _git(cwd, "config", "user.email")
    return f"email:{email}" if email else ""


def _relative(path: str, cwd: str) -> str:
    if not path:
        return ""
    try:
        relative = os.path.relpath(path, cwd) if cwd else path
    except ValueError:  # different drive on Windows
        return path.replace("\\", "/")
    return (path if relative.startswith("..") else relative).replace("\\", "/")


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def entry_from_hook(
    event: dict[str, Any],
    *,
    actor: str,
    subject: str,
    level: str = MINIMAL,
    now: datetime | None = None,
) -> NewEntry | None:
    """The record entry for one hook event, or ``None`` if it is not recorded.

    Reads and searches are not recorded: they are not work done, and they
    would bury the entries that are.
    """
    if level not in (MINIMAL, FULL):
        raise ValueError(f"detail level must be {MINIMAL!r} or {FULL!r}")
    if not actor:
        return None
    name = event.get("hook_event_name")
    cwd = event.get("cwd") or ""
    detail: dict[str, Any] = {"session": event.get("session_id", "")}
    dedupe_key = None

    if name == "UserPromptSubmit":
        prompt = event.get("prompt") or ""
        kind, summary = "prompt", ""
        detail["chars"] = len(prompt)
        if level == FULL:
            detail["text"] = _cut(prompt, PROMPT_LIMIT)
    elif name == "PostToolUse":
        tool = event.get("tool_name") or ""
        tool_input = event.get("tool_input") or {}
        if tool in _EDIT_TOOLS:
            path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
            kind, summary = "agent_edit", _relative(path, cwd)
        elif tool in _COMMAND_TOOLS:
            kind, summary = "agent_command", ""
            if level == FULL:
                detail["command"] = _cut(tool_input.get("command") or "", COMMAND_LIMIT)
        elif tool.startswith("mcp__"):
            # An outside system (a cloud console, a database, a tracker).
            kind, summary = "agent_tool", tool
        else:
            return None
        detail["tool"] = tool
        if event.get("tool_use_id"):
            dedupe_key = f"cc:tool:{event.get('session_id', '')}:{event['tool_use_id']}"
    else:
        return None

    return NewEntry(
        at=(now or datetime.now(timezone.utc)).isoformat(),
        actor=actor, via=AGENT, source=SOURCE, kind=kind, subject=subject,
        summary=summary, detail=detail, dedupe_key=dedupe_key,
    )
