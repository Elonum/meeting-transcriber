"""Choosing the adapter decides which page knowledge the agent uses."""

from __future__ import annotations

from app import vcs


def test_salutejazz_links_pick_its_adapter() -> None:
    for url in (
        "https://salutejazz.ru/calls/abc123?psw=x",
        "https://jazz.sber.ru/meeting/x",
    ):
        assert vcs.adapter_for(url).name == "salutejazz", url


def test_telemost_links_pick_its_adapter() -> None:
    assert vcs.adapter_for("https://telemost.yandex.ru/j/123456789").name == "telemost"


def test_unknown_platform_is_not_refused() -> None:
    adapter = vcs.adapter_for("https://meet.example.com/room/1")

    assert adapter.name == "generic"
    assert adapter.hint, "the operator needs to know nothing special was assumed"


def test_matching_is_on_the_host_not_on_a_substring() -> None:
    """A lookalike domain must not borrow another platform's selectors."""
    assert vcs.adapter_for("https://salutejazz.ru.evil.example/calls/1").name == "generic"
    assert vcs.adapter_for("https://notsalutejazz.ru/calls/1").name == "generic"


def test_subdomains_of_a_known_host_match() -> None:
    assert vcs.adapter_for("https://app.salutejazz.ru/calls/1").name == "salutejazz"


def test_the_salutejazz_name_scraper_ignores_our_own_tile() -> None:
    assert "Это вы" in vcs.SALUTEJAZZ_NAMES_JS
    assert "participantItem-" in vcs.SALUTEJAZZ_NAMES_JS


def test_telemost_is_described_but_not_yet_trusted() -> None:
    """Selectors for Telemost are written from its public pages; they must be
    verified against a real room before being relied on."""
    assert vcs.TELEMOST.name == "telemost"
    assert vcs.TELEMOST.hint
    assert not vcs.TELEMOST.participant_names_js, "unverified DOM must stay empty"
