import io
import json
import threading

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
    monkeypatch.setenv("TEAMLEDGER_TOKEN", "an old shared token")  # no longer a way in
    assert main(["--db", db, "serve"]) == 2


PEOPLE = """
[people.asha]
name = "Asha Verma"
github = "asha-v"

[people.ravi]
name = "Ravi Joshi"
"""


@pytest.fixture
def people(tmp_path):
    path = tmp_path / "people.toml"
    path.write_text(PEOPLE, encoding="utf-8")
    return str(path)


def _new_token(db, people, capsys, person="asha"):
    assert main(["--db", db, "token", "create", person, "--people", people]) == 0
    captured = capsys.readouterr()
    assert "shown only now" in captured.err
    return captured.out.strip()


def test_token_create_list_revoke(db, people, capsys):
    plain = _new_token(db, people, capsys)
    assert plain.startswith("tl_")
    token_id = plain.split("_")[1]

    assert main(["--db", db, "token", "list"]) == 0
    listed = capsys.readouterr().out
    assert token_id in listed and "asha" in listed and "active" in listed
    assert plain not in listed

    assert main(["--db", db, "token", "revoke", token_id]) == 0
    assert "stay in the record" in capsys.readouterr().out
    main(["--db", db, "token", "list"])
    assert "revoked" in capsys.readouterr().out
    assert main(["--db", db, "token", "revoke", "nope"]) == 1


def test_token_is_only_for_someone_in_the_people_file(db, people, tmp_path, capsys):
    assert main(["--db", db, "token", "create", "stranger", "--people", people]) == 2
    missing = str(tmp_path / "missing.toml")
    assert main(["--db", db, "token", "create", "asha", "--people", missing]) == 2
    assert capsys.readouterr().out == ""


@pytest.fixture
def receiver(tmp_path):
    from teamledger.server import make_server
    from teamledger.tokens import Tokens

    path = str(tmp_path / "server.db")
    server = make_server(Ledger(path), tokens=Tokens(path), port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield path, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_note_and_hook_reach_the_receiver_as_the_tokens_person(
    db, people, receiver, monkeypatch, tmp_path, capsys
):
    server_db, url = receiver
    plain = _new_token(server_db, people, capsys)
    monkeypatch.setenv("TEAMLEDGER_URL", url)
    monkeypatch.setenv("TEAMLEDGER_TOKEN", plain)
    monkeypatch.setenv("TEAMLEDGER_ACTOR", "person:ravi")  # ignored when sending

    assert main(["--db", db, "note", "Rotated", "the", "password"]) == 0
    event = {"session_id": "s1", "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit",
             "prompt": "add phone login"}
    assert _hook(db, monkeypatch, json.dumps(event)) == 0
    assert capsys.readouterr().err == ""

    entries = list(Ledger(server_db).entries())
    assert [e.kind for e in entries] == ["note", "prompt"]
    assert {e.actor for e in entries} == {"person:asha"}
    assert list(Ledger(db).entries()) == []  # nothing written locally


def test_sending_without_a_token_says_so(db, receiver, monkeypatch, capsys):
    monkeypatch.setenv("TEAMLEDGER_URL", receiver[1])
    monkeypatch.delenv("TEAMLEDGER_TOKEN", raising=False)
    assert main(["--db", db, "note", "lost"]) == 1
    assert "TEAMLEDGER_TOKEN" in capsys.readouterr().err
    event = {"session_id": "s1", "cwd": ".", "hook_event_name": "UserPromptSubmit", "prompt": "x"}
    assert _hook(db, monkeypatch, json.dumps(event)) == 0  # the hook still never fails


def test_revoked_token_note_is_refused(db, people, receiver, monkeypatch, capsys):
    server_db, url = receiver
    plain = _new_token(server_db, people, capsys)
    main(["--db", server_db, "token", "revoke", plain.split("_")[1]])
    monkeypatch.setenv("TEAMLEDGER_URL", url)
    monkeypatch.setenv("TEAMLEDGER_TOKEN", plain)
    assert main(["--db", db, "note", "too late"]) == 1
    assert list(Ledger(server_db).entries()) == []


def test_serve_starts_with_only_a_token(db, people, monkeypatch, capsys):
    monkeypatch.delenv("TEAMLEDGER_GITHUB_SECRET", raising=False)
    _new_token(db, people, capsys)
    started = []
    monkeypatch.setattr("teamledger.cli.make_server",
                        lambda *a, **k: started.append(k) or _Stops())
    assert main(["--db", db, "serve"]) == 0
    assert started and started[0]["tokens"] is not None


class _Stops:
    def serve_forever(self):
        raise KeyboardInterrupt

    def server_close(self):
        pass
