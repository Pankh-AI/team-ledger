import io
import json

import pytest

from teamledger.cli import main
from teamledger.record import Ledger


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TEAMLEDGER_ACTOR", "github:asha-v")
    monkeypatch.delenv("TEAMLEDGER_URL", raising=False)
    monkeypatch.delenv("TEAMLEDGER_DETAIL", raising=False)
    return str(tmp_path / "record.db")


def _hook(db, monkeypatch, text):
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    return main(["--db", db, "hook"])


def test_hook_writes_to_the_local_record(db, monkeypatch, tmp_path):
    event = {"session_id": "s1", "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit",
             "prompt": "add phone login"}
    assert _hook(db, monkeypatch, json.dumps(event)) == 0
    (entry,) = Ledger(db).entries()
    assert (entry.actor, entry.kind) == ("github:asha-v", "prompt")


def test_hook_never_fails_the_agent(db, monkeypatch, capsys):
    assert _hook(db, monkeypatch, "not json") == 0
    assert "not recorded" in capsys.readouterr().err
    monkeypatch.setenv("TEAMLEDGER_URL", "http://127.0.0.1:9")
    event = {"session_id": "s1", "cwd": ".", "hook_event_name": "UserPromptSubmit", "prompt": "x"}
    assert _hook(db, monkeypatch, json.dumps(event)) == 0


def test_note_then_report_then_verify(db, capsys):
    assert main(["--db", db, "note", "Rotated", "the", "password", "--subject", "acme/infra"]) == 0
    assert main(["--db", db, "report"]) == 0
    out = capsys.readouterr().out
    assert "## github:asha-v" in out and "- Note: Rotated the password" in out
    assert main(["--db", db, "verify"]) == 0
    assert "Intact: 1 entries" in capsys.readouterr().out


def test_note_says_so_when_it_cannot_be_delivered(db, monkeypatch, capsys):
    monkeypatch.setenv("TEAMLEDGER_URL", "http://127.0.0.1:9")
    assert main(["--db", db, "note", "lost"]) == 1
    assert "was not recorded" in capsys.readouterr().err


def test_serve_refuses_to_start_without_a_secret(db, monkeypatch):
    monkeypatch.delenv("TEAMLEDGER_GITHUB_SECRET", raising=False)
    monkeypatch.delenv("TEAMLEDGER_TOKEN", raising=False)
    assert main(["--db", db, "serve"]) == 2
