"""The agent must survive a dead page: a recorder that loses the meeting is useless.

Every attempt re-enters the room, and the people inside keep their records — a
reconnect is not a reason to start a second "Адель (2)".
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from app import protocol as p
from app.asr import ASREvent
from app.capture import UNNAMED_PREFIX
from app.jazz import JazzPipeline, reconnect_attempts, reconnect_delay


class FlakyAgent:
    """Dies, then comes back — or refuses to, depending on the test."""

    def __init__(self, *, fail_times: int = 0) -> None:
        self._tracks: dict[str, Any] = {}
        self.updates: asyncio.Queue[Any] = asyncio.Queue()
        self.fail_times = fail_times
        self.start_calls = 0
        self.close_calls = 0
        self.reset_calls = 0
        self.crash_reason = "page closed"

    def is_alive(self) -> bool:
        # Alive once a join has succeeded: that is what the pipeline checks.
        return self.start_calls > self.fail_times

    async def close(self) -> None:
        self.close_calls += 1

    async def start(self) -> None:
        self.start_calls += 1
        if self.start_calls <= self.fail_times:
            raise RuntimeError("join failed")

    def has_live_tracks(self) -> bool:
        return any(getattr(info, "present", False) for info in self._tracks.values())

    def reset_connection(self) -> None:
        self.reset_calls += 1
        self._tracks.clear()


def make_pipeline(agent: FlakyAgent) -> tuple[JazzPipeline, list[dict[str, Any]]]:
    pipeline = JazzPipeline("https://salutejazz.ru/calls/abc123", agent=agent)
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    pipeline._emit = emit
    pipeline._clock_start = p.now_ms()
    return pipeline, events


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRANSCRIBE_RECONNECT_DELAY_S", "0")


def test_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRANSCRIBE_RECONNECT_ATTEMPTS", "5")
    monkeypatch.setenv("TRANSCRIBE_RECONNECT_DELAY_S", "2")
    assert reconnect_attempts() == 5
    assert reconnect_delay(3) == 6.0

    monkeypatch.setenv("TRANSCRIBE_RECONNECT_ATTEMPTS", "много")
    assert reconnect_attempts() == 3, "garbage falls back to the default"


def test_reconnect_restarts_the_agent() -> None:
    async def scenario() -> tuple[bool, FlakyAgent, list[dict[str, Any]]]:
        agent = FlakyAgent()
        pipeline, events = make_pipeline(agent)
        return await pipeline._reconnect(lambda: 0), agent, events

    recovered, agent, events = run(scenario())

    assert recovered is True
    assert agent.start_calls == 1
    assert agent.reset_calls == 1, "the dead page's state must be dropped first"
    messages = [event["message"] for event in events if event["type"] == "notice"]
    assert any("Переподключаюсь" in message for message in messages)
    assert any("вернулся" in message for message in messages)


def test_a_second_attempt_after_a_failed_join() -> None:
    async def scenario() -> tuple[bool, FlakyAgent]:
        agent = FlakyAgent(fail_times=1)
        pipeline, _events = make_pipeline(agent)
        return await pipeline._reconnect(lambda: 0), agent

    recovered, agent = run(scenario())

    assert recovered is True
    assert agent.start_calls == 2


def test_it_gives_up_after_the_configured_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRANSCRIBE_RECONNECT_ATTEMPTS", "2")

    async def scenario() -> tuple[bool, FlakyAgent]:
        agent = FlakyAgent(fail_times=99)
        pipeline, _events = make_pipeline(agent)
        return await pipeline._reconnect(lambda: 0), agent

    recovered, agent = run(scenario())

    assert recovered is False
    assert agent.start_calls == 2


def test_zero_attempts_disables_reconnecting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRANSCRIBE_RECONNECT_ATTEMPTS", "0")

    async def scenario() -> tuple[bool, FlakyAgent]:
        agent = FlakyAgent()
        pipeline, _events = make_pipeline(agent)
        return await pipeline._reconnect(lambda: 0), agent

    recovered, agent = run(scenario())

    assert recovered is False
    assert agent.start_calls == 0


def test_people_keep_their_records_across_a_reconnect() -> None:
    """The same name must return to the same participant, not a second one."""

    async def scenario() -> tuple[JazzPipeline, list[dict[str, Any]]]:
        agent = FlakyAgent()
        pipeline, events = make_pipeline(agent)
        await pipeline._register_track("t1", "Адель")
        await pipeline._reset_tracks_after_disconnect()
        await pipeline._register_track("t2", "Адель")
        return pipeline, events

    pipeline, events = run(scenario())

    records = [event["participant"] for event in events if event["type"] == "participant"]
    human = [record for record in records if record["role"] != "bot"]
    assert {record["id"] for record in human} == {"p-1"}, "one person, one record"
    assert all("(2)" not in record["display_name"] for record in human)
    assert not any(name.startswith(UNNAMED_PREFIX) for name in (r["display_name"] for r in human))
    assert pipeline._live == {"p-1": "t2"}


def test_reset_keeps_who_these_people_are_but_drops_the_page() -> None:
    async def scenario() -> JazzPipeline:
        agent = FlakyAgent()
        pipeline, _events = make_pipeline(agent)
        await pipeline._register_track("t1", "Адель")
        await pipeline._reset_tracks_after_disconnect()
        return pipeline

    pipeline = run(scenario())

    assert pipeline._by_name["Адель"]["id"] == "p-1", "identity survives"
    assert pipeline._participants == {}, "the dead track is forgotten"
    assert pipeline._asr == {}
    assert pipeline._live == {}


def test_stale_audio_from_the_dead_page_is_dropped() -> None:
    """Queued chunks of the lost page must not re-register its tracks: that is
    exactly how the returning people became "Анна Соколова (2)"."""
    from app.capture import AudioChunk, BrowserAgent

    agent = BrowserAgent("https://salutejazz.ru/calls/abc123")
    agent._queue.put_nowait(AudioChunk("track-old", "Адель", b"\x00\x00", 0))

    agent.reset_connection()

    assert agent._queue.empty(), "stale audio would look like a new participant"
    assert agent._tracks == {}


def test_buffered_speech_is_published_before_the_reset() -> None:
    """The last words before the crash must not disappear with the page."""

    async def scenario() -> list[dict[str, Any]]:
        agent = FlakyAgent()
        pipeline, events = make_pipeline(agent)
        await pipeline._register_track("t1", "Адель")
        # Simulate buffered speech: flush returns the pending final.
        pipeline._asr["t1"].flush = lambda: [
            ASREvent(kind="final", text="последняя фраза", start_ms=0, end_ms=900)
        ]
        await pipeline._reset_tracks_after_disconnect()
        return events

    events = run(scenario())

    segments = [event["segment"]["text"] for event in events if event["type"] == "segment"]
    assert segments == ["последняя фраза"]


def test_the_watchdog_fires_when_people_are_listed_but_no_track_lives(monkeypatch) -> None:
    """A browser can stay in the room with a dead media layer: no error, no text."""
    monkeypatch.setenv("TRANSCRIBE_ROOM_WATCHDOG_S", "60")
    monkeypatch.setenv("TRANSCRIBE_RECONNECT_ATTEMPTS", "1")

    async def scenario() -> tuple[bool, list[dict[str, Any]]]:
        agent = FlakyAgent()
        agent.human_present = True
        pipeline, events = make_pipeline(agent)
        pipeline._saw_tracks = True
        kept = {"t": 0}

        def at() -> int:
            kept["t"] += 61_000
            return kept["t"]

        # The first call starts the timer, the second one sees it expire.
        await pipeline._room_watchdog(at)
        return await pipeline._room_watchdog(at), events

    fired, events = run(scenario())

    assert fired is True, "the dead media layer must be noticed"
    messages = [event["message"] for event in events if event["type"] == "notice"]
    assert any("ни одна дорожка не жива" in message for message in messages)


def test_the_watchdog_stays_quiet_while_audio_flows(monkeypatch) -> None:
    monkeypatch.setenv("TRANSCRIBE_ROOM_WATCHDOG_S", "60")

    async def scenario() -> bool:
        agent = FlakyAgent()
        agent.human_present = True
        agent._tracks["t1"] = type("T", (), {"present": True})()
        pipeline, _events = make_pipeline(agent)
        pipeline._saw_tracks = True
        return await pipeline._room_watchdog(lambda: 120_000)

    assert run(scenario()) is False


def test_the_watchdog_can_be_disabled(monkeypatch) -> None:
    monkeypatch.setenv("TRANSCRIBE_ROOM_WATCHDOG_S", "0")

    async def scenario() -> bool:
        agent = FlakyAgent()
        agent.human_present = True
        pipeline, _events = make_pipeline(agent)
        pipeline._saw_tracks = True
        return await pipeline._room_watchdog(lambda: 999_000)

    assert run(scenario()) is False

def test_the_watchdog_survives_a_bad_setting(monkeypatch) -> None:
    from app.jazz import room_watchdog_timeout

    monkeypatch.setenv("TRANSCRIBE_ROOM_WATCHDOG_S", "много")
    assert room_watchdog_timeout() == 60.0

    monkeypatch.setenv("TRANSCRIBE_ROOM_WATCHDOG_S", "-5")
    assert room_watchdog_timeout() == 0.0, "a negative value must not arm the watchdog"

    monkeypatch.setenv("TRANSCRIBE_ROOM_WATCHDOG_S", "15")
    assert room_watchdog_timeout() == 15.0
