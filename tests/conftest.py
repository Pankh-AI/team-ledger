import pytest

from teamledger.record import MANUAL, Ledger, NewEntry


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "record.db")


@pytest.fixture
def make():
    def _make(**overrides):
        fields = dict(
            at="2026-12-18T06:00:00Z", actor="github:asha-v", via=MANUAL,
            source="github", kind="commit", subject="acme/api",
            summary="Add login", detail={"branch": "main"},
        )
        fields.update(overrides)
        return NewEntry(**fields)

    return _make
