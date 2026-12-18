from datetime import date, timedelta, timezone

import pytest

from teamledger.people import People
from teamledger.record import AGENT
from teamledger.report import daily_report, parse_tz

IST = timezone(timedelta(hours=5, minutes=30))
DAY = date(2026, 12, 18)

PEOPLE = """
[people.ravi]
name = "Ravi Joshi"
role = "business analyst"
github = "ravi-ba"

[people.asha]
name = "Asha Verma"
role = "developer"
github = "asha-v"
emails = ["asha@example.com"]
reports_to = "meera"

[people.kiran]
name = "Kiran Rao"
role = "DevOps"
github = "dev-ops-kiran"
reports_to = "meera"

[people.meera]
name = "Meera Shah"
role = "manager"
github = "meera-s"
"""


@pytest.fixture
def people(tmp_path):
    path = tmp_path / "people.toml"
    path.write_text(PEOPLE, encoding="utf-8")
    return People.load(path)


@pytest.fixture
def day_of_work(ledger, make):
    """A requirement, the code for it, a review and a deploy, across three roles."""
    for fields in [
        dict(actor="github:ravi-ba", kind="issue_opened", subject="acme/api#5",
             summary="Login with phone number", at="2026-12-18T04:00:00Z"),
        dict(actor="email:asha@example.com", via=AGENT, source="claude-code", kind="prompt",
             summary="", at="2026-12-18T05:00:00Z"),
        dict(actor="email:asha@example.com", via=AGENT, source="claude-code", kind="agent_edit",
             summary="src/login.py", at="2026-12-18T05:01:00Z"),
        dict(actor="email:asha@example.com", via=AGENT, source="claude-code", kind="agent_command",
             summary="", at="2026-12-18T05:02:00Z"),
        dict(actor="github:asha-v", via=AGENT, summary="Add phone login",
             detail={"branch": "feature/phone"}, at="2026-12-18T05:30:00Z"),
        dict(actor="github:asha-v", summary="Fix typo", detail={"branch": "feature/phone"},
             at="2026-12-18T05:40:00Z"),
        dict(actor="github:asha-v", kind="pr_opened", subject="acme/api#12",
             summary="Phone login", at="2026-12-18T06:00:00Z"),
        dict(actor="github:meera-s", kind="review_approved", subject="acme/api#12",
             summary="Phone login", at="2026-12-18T07:00:00Z"),
        dict(actor="github:kiran-typo", kind="deploy_succeeded", summary="production",
             at="2026-12-18T08:00:00Z"),
        dict(actor="github:asha-v", summary="Next day's work", at="2026-12-18T19:00:00Z"),
    ]:
        ledger.append(make(**fields))
    return ledger


def test_report_tells_each_persons_work_in_words(day_of_work, people):
    text = daily_report(day_of_work, people, DAY, IST)
    assert text.startswith("# Work report for Friday 18 December 2026\n")
    assert '- Opened issue #5 "Login with phone number"' in text
    assert ('- Pushed 2 commits to `feature/phone` (1 with their agent): '
            '"Add phone login", "Fix typo"') in text
    assert '- Opened pull request #12 "Phone login"' in text
    assert "- Directed their agent: gave 1 prompt; changed `src/login.py`; ran 1 command" in text
    assert '- Approved pull request #12 "Phone login"' in text


def test_one_person_is_one_section_whatever_identity_was_used(day_of_work, people):
    text = daily_report(day_of_work, people, DAY, IST)
    assert text.count("## Asha Verma (developer)") == 1


def test_people_are_listed_by_name_not_by_amount(day_of_work, people):
    text = daily_report(day_of_work, people, DAY, IST)
    names = ["## Asha Verma", "## Meera Shah", "## Ravi Joshi"]
    assert [text.index(name) for name in names] == sorted(text.index(name) for name in names)


def test_day_ends_at_local_midnight(day_of_work, people):
    # 19:00 UTC on the 18th is 00:30 on the 19th in India.
    assert "Next day's work" not in daily_report(day_of_work, people, DAY, IST)
    assert "Next day's work" in daily_report(day_of_work, people, date(2026, 12, 19), IST)


def test_unknown_identity_is_shown_not_dropped(day_of_work, people):
    text = daily_report(day_of_work, people, DAY, IST)
    unmatched = text[text.index("# Not matched to a person"):]
    assert "## github:kiran-typo" in unmatched and "- Deployed to production" in unmatched


def test_report_says_what_it_cannot_see(day_of_work, people):
    text = daily_report(day_of_work, people, DAY, IST)
    assert "Record: 10 entries in total, chain intact" in text
    assert "other work are in it only if someone noted them." in text


def test_person_view_holds_only_their_section(day_of_work, people):
    text = daily_report(day_of_work, people, DAY, IST, only_person="asha")
    assert "## Asha Verma" in text
    assert "Meera" not in text and "Ravi" not in text and "kiran-typo" not in text


def test_person_view_of_an_unknown_person_is_an_error(day_of_work, people):
    with pytest.raises(ValueError):
        daily_report(day_of_work, people, DAY, IST, only_person="nobody")


def test_empty_day(ledger, people):
    assert "Nothing was recorded on this day." in daily_report(ledger, people, DAY, IST)


def test_people_file_refuses_one_identity_for_two_people(tmp_path):
    path = tmp_path / "people.toml"
    path.write_text('[people.a]\ngithub = "same"\n[people.b]\ngithub = "Same"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="claimed by both"):
        People.load(path)


def test_parse_tz_offsets():
    assert parse_tz("+05:30") == IST
    assert parse_tz("-08:00") == timezone(timedelta(hours=-8))
