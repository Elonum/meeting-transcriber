"""Continuing a meeting after the server restarted.

A restart used to end a live meeting for good. It is still recorded as failed —
that is the honest state — but the operator can ask the service to continue it,
and then the people inside must keep their records and their ids.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from app import protocol as p
from app.jazz import JazzPipeline


class FakeAgent:
    def __init__(self) -> None:
        self._tracks: dict[str, Any] = {}
        self.updates: asyncio.Queue[Any] = asyncio.Queue()

    def is_alive(self) -> bool:
        return True

    async def close(self) -> None:
        return None


def make_pipeline() -> JazzPipeline:
    pipeline = JazzPipeline("https://salutejazz.ru/calls/abc123", agent=FakeAgent())
    pipeline._clock_start = p.now_ms()

    async def emit(event: dict[str, Any]) -> None:
        return None

    pipeline._emit = emit
    return pipeline


def record(participant_id: str, name: str) -> dict[str, Any]:
    return p.new_participant(participant_id, name)


def test_adopting_keeps_names_and_ids() -> None:
    pipeline = make_pipeline()
    existing = [record("p-1", "Адель"), record("p-2", "Борис")]

    pipeline.adopt_existing(existing)

    assert pipeline._by_name["Адель"]["id"] == "p-1"
    assert pipeline._by_id["p-2"]["display_name"] == "Борис"
    assert pipeline._index == 2, "new participants must not reuse p-1 or p-2"


def test_a_returning_name_keeps_its_record_after_a_restart() -> None:
    """The resumed meeting must not create a second 'Адель'."""

    async def scenario() -> tuple[dict[str, Any], int]:
        pipeline = make_pipeline()
        pipeline.adopt_existing([record("p-1", "Адель")])
        participant = pipeline._claim_participant("Адель")
        return participant, pipeline._index

    participant, index = asyncio.run(scenario())

    assert participant["id"] == "p-1"
    assert index == 1, "no new number was burnt"


def test_the_bot_is_not_adopted() -> None:
    pipeline = make_pipeline()

    pipeline.adopt_existing([{"id": "p-agent", "display_name": "Ассистент", "role": "bot"}])

    assert "Ассистент" not in pipeline._by_name
    assert pipeline._by_id == {}


def test_resume_is_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.main import resume_on_start

    monkeypatch.delenv("TRANSCRIBE_RESUME_ON_START", raising=False)
    assert resume_on_start() is False

    monkeypatch.setenv("TRANSCRIBE_RESUME_ON_START", "1")
    assert resume_on_start() is True


def test_an_interrupted_session_is_marked(tmp_path) -> None:
    """The flag is what the startup sweep looks for."""
    from types import SimpleNamespace

    from app.session import Session, SessionManager

    manager = SessionManager(tmp_path)
    session = Session(
        "abc123abc123",
        "https://salutejazz.ru/calls/abc123",
        SimpleNamespace(name="jazz"),
        p.now_ms(),
        data_dir=tmp_path,
    )
    session.dir.mkdir(parents=True, exist_ok=True)
    session._write_meta()
    session.state = p.LIVE
    session._write_meta()
    (session.dir / "events.jsonl").write_text(
        '{"type": "session", "at_ms": 0, "state": "live"}\n', encoding="utf-8"
    )

    manager.sessions.clear()
    manager.load_from_disk()

    loaded = manager.sessions["abc123abc123"]
    assert loaded.state == p.FAILED
    assert loaded.interrupted is True
