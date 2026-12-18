import os

import pytest

from teamledger.agent_hook import FULL, actor_of, entry_from_hook
from teamledger.record import AGENT

CWD = os.path.abspath(os.path.join("work", "api"))


def _hook(event, **kwargs):
    kwargs.setdefault("actor", "email:asha@example.com")
    kwargs.setdefault("subject", "acme/api")
    return entry_from_hook({"session_id": "s1", "cwd": CWD, **event}, **kwargs)


def test_prompt_is_recorded_without_its_text_by_default():
    entry = _hook({"hook_event_name": "UserPromptSubmit", "prompt": "add phone login"})
    assert (entry.kind, entry.via, entry.source) == ("prompt", AGENT, "claude-code")
    assert entry.detail == {"session": "s1", "chars": 15}


def test_prompt_text_is_kept_at_full_detail():
    entry = _hook({"hook_event_name": "UserPromptSubmit", "prompt": "add phone login"}, level=FULL)
    assert entry.detail["text"] == "add phone login"


def test_edit_records_the_path_inside_the_repository():
    entry = _hook({
        "hook_event_name": "PostToolUse", "tool_name": "Edit", "tool_use_id": "t1",
        "tool_input": {"file_path": os.path.join(CWD, "src", "login.py"),
                       "old_string": "secret code", "new_string": "more secret code"},
    })
    assert (entry.kind, entry.summary) == ("agent_edit", "src/login.py")
    assert entry.dedupe_key == "cc:tool:s1:t1"
    assert "secret" not in str(entry.to_json())


def test_command_text_is_kept_only_at_full_detail():
    event = {"hook_event_name": "PostToolUse", "tool_name": "Bash",
             "tool_input": {"command": "psql -c 'select 1' postgres://user:pw@db"}}
    minimal = _hook(event)
    assert minimal.kind == "agent_command" and "command" not in minimal.detail
    assert "psql" in _hook(event, level=FULL).detail["command"]


def test_outside_tool_is_recorded_by_name():
    entry = _hook({"hook_event_name": "PostToolUse", "tool_name": "mcp__azure__restart_app",
                   "tool_input": {"app": "api-prod"}})
    assert (entry.kind, entry.summary) == ("agent_tool", "mcp__azure__restart_app")


@pytest.mark.parametrize("tool", ["Read", "Grep", "Glob", "WebSearch", "TodoWrite"])
def test_reads_and_searches_are_not_recorded(tool):
    assert _hook({"hook_event_name": "PostToolUse", "tool_name": tool, "tool_input": {}}) is None


def test_other_hook_events_are_not_recorded():
    assert _hook({"hook_event_name": "Stop"}) is None


def test_nothing_is_recorded_without_an_owner():
    assert _hook({"hook_event_name": "UserPromptSubmit", "prompt": "x"}, actor="") is None


def test_unknown_detail_level_is_refused():
    with pytest.raises(ValueError):
        _hook({"hook_event_name": "UserPromptSubmit", "prompt": "x"}, level="everything")


def test_actor_comes_from_the_environment_first(tmp_path):
    assert actor_of(str(tmp_path), {"TEAMLEDGER_ACTOR": "github:asha-v"}) == "github:asha-v"


def test_repo_of_a_plain_folder_is_its_name_even_when_given_as_dot(tmp_path, monkeypatch):
    from teamledger.agent_hook import repo_of

    folder = tmp_path / "phone-app"
    folder.mkdir()
    monkeypatch.chdir(folder)
    assert repo_of(".") == "phone-app"
    assert repo_of(str(folder)) == "phone-app"
