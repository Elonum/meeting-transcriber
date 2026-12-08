"""Which video-conference system are we in, and what does it look like?

Everything below the page — WebRTC hooks, per-track audio, faces, the transcript —
is platform independent. What differs is the *page*: where the name field is, how
the join button is called, what the participant list looks like, which button
mutes you.

Putting those facts behind one small interface is what makes a second VCS a new
file instead of a change to the agent's core. SaluteJazz is the proven one;
Telemost is described from its public pages and will be verified against a real
room before it is switched on.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlparse

#: A room URL carries the id; everything else on the page is a guess until seen.
TELEMOST_ROOM = "telemost.yandex.ru"


@dataclass(frozen=True, slots=True)
class Vcs:
    """What the agent needs to know about one conference product."""

    name: str
    hosts: tuple[str, ...]
    #: Buttons that enter the room, in the order they are worth trying.
    join_selectors: tuple[str, ...] = ()
    #: "Continue in the browser" style blockers.
    blocker_selectors: tuple[str, ...] = ()
    #: The microphone control, whose aria-label says whether we are muted.
    mic_selectors: tuple[str, ...] = ()
    #: True when the page shows a room (form gone, tiles present).
    room_ready_selector: str = ""
    #: JavaScript returning participant names, minus our own tile.
    participant_names_js: str = ""
    #: A human-readable note for the operator, shown when the join fails.
    hint: str = ""
    #: How the room page marks our own tile; kept for future adapters.
    self_markers: tuple[str, ...] = field(default_factory=tuple)

    def matches(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(host == known or host.endswith("." + known) for known in self.hosts)


#: The tile list of SaluteJazz: `participantItem-N` with the name in the aria-label
#: and "Это вы" for our own tile. Verified against live rooms many times.
SALUTEJAZZ_NAMES_JS = """
() => Array.from(document.querySelectorAll('[data-testid^="participantItem-"]'))
  .map((node) => {
    const aria = node.getAttribute('aria-label') || '';
    return { name: aria.split('.')[0].trim(), self: aria.includes('Это вы') };
  })
  .filter((item) => item.name && !item.self)
  .map((item) => item.name)
"""

SALUTEJAZZ = Vcs(
    name="salutejazz",
    hosts=("salutejazz.ru", "jazz.sber.ru"),
    join_selectors=(),  # filled from capture.py during the wiring step
    room_ready_selector='[data-testid="microphone"], [data-testid^="participantItem-"]',
    participant_names_js=SALUTEJAZZ_NAMES_JS,
    hint="Комната SaluteJazz: агент входит по прямой ссылке на встречу.",
)

TELEMOST = Vcs(
    name="telemost",
    hosts=(TELEMOST_ROOM,),
    room_ready_selector="[class*='room'], [data-testid*='room']",
    participant_names_js="",
    hint=(
        "Комната Телемоста: вход выполняется по прямой ссылке на комнату, "
        "поле имени и кнопка «Присоединиться» находятся внутри страницы комнаты."
    ),
)

#: Anything else: the generic path (go to the link, click what looks like a join
#: button, then rely on the WebRTC hook) is better than refusing to try.
GENERIC = Vcs(name="generic", hosts=(), hint="Неизвестная платформа: агент пробует общий сценарий входа.")

ADAPTERS: tuple[Vcs, ...] = (SALUTEJAZZ, TELEMOST)


def adapter_for(url: str) -> Vcs:
    """The adapter for this link, or the generic one."""
    for adapter in ADAPTERS:
        if adapter.matches(url):
            return adapter
    return GENERIC
