"""How many people can one agent transcribe at once?

Runs the test meeting with 2, 4 and 8 participants in turn and reports what a
reviewer would ask for: how late the final text appears, whether any audio was
dropped, and how much memory the server grows by.

    .\\.venv\\Scripts\\python.exe tools\\bench_tracks.py --tracks 2,4,8 --seconds 90
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
import urllib.request
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8000"
#: Fixtures that exist in .artifacts/speech; participants reuse them in turn.
CLIPS = ["ru-1.wav", "ru-2.wav", "en-1.wav"]


def api(path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        BASE + path,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if data else "GET",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
        return json.loads(body) if body else {}


def meeting_url(tracks: int) -> str:
    parts = [f"peers={tracks}"]
    for index in range(1, tracks + 1):
        clip = CLIPS[(index - 1) % len(CLIPS)]
        parts.append(f"name{index}=%D0%A3%D1%87%D0%B0%D1%81%D1%82%D0%BD%D0%B8%D0%BA%20{index}")
        parts.append(f"audio{index}=/fixtures/{clip}")
        parts.append(f"face{index}=/fixtures/face-test.jpg")
        parts.append(f"delay{index}={3 + index}")
    return f"{BASE}/fake-meeting/?{'&'.join(parts)}"


def server_rss_mb() -> float | None:
    """Working set of the process listening on :8000, in megabytes."""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-NetTCPConnection -LocalPort 8000 -State Listen | Select-Object -First 1).OwningProcess"],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        if not out:
            return None
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", f"(Get-Process -Id {out}).WorkingSet64"],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        return round(int(out) / 1_048_576, 1)
    except Exception:  # noqa: BLE001 - a missing number must not fail the bench
        return None


def percentiles(values: list[int]) -> tuple[int, int]:
    if not values:
        return 0, 0
    ordered = sorted(values)
    p95 = ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]
    return int(median(ordered)), int(p95)


def run_case(tracks: int, seconds: int) -> dict:
    rss_before = server_rss_mb()
    started = time.time()
    session = api(
        "/api/sessions",
        {"meeting_url": meeting_url(tracks), "title": f"Замер {tracks} дорожек",
         "speed": 1.0, "pipeline": "jazz"},
    )
    session_id = session["id"]
    # Measure a fixed window that starts with the first final, not with the
    # session: browser startup and joining take 20-50 s and made two runs
    # incomparable (one captured 137 s of speech, the next only 35).
    first_final_at: float | None = None
    deadline = started + seconds + 120
    while time.time() < deadline:
        time.sleep(2)
        detail = api(f"/api/sessions/{session_id}")
        if first_final_at is None and any(s.get("final") for s in detail["segments"]):
            first_final_at = time.time()
        if first_final_at is not None and time.time() - first_final_at >= seconds:
            break
        if detail["session"]["state"] in ("finished", "failed"):
            break

    # Stop first: the closing notice with chunk counts is written during shutdown.
    api(f"/api/sessions/{session_id}/stop", {})
    time.sleep(3)
    with urllib.request.urlopen(f"{BASE}/api/sessions/{session_id}/log", timeout=30) as response:
        events = [json.loads(line) for line in response.read().decode().splitlines() if line.strip()]
    wall = time.time() - started

    finals = [e for e in events if e["type"] == "segment" and e["segment"].get("final")]
    # Lag is what the operator feels: when the words appeared minus when they ended.
    lags = [
        (e["segment"].get("arrival_ms") or e["at_ms"]) - (e["segment"].get("end_ms") or e["segment"].get("start_ms") or 0)
        for e in finals
        if e["at_ms"] and (e["segment"].get("end_ms") or e["segment"].get("start_ms"))
    ]
    notices = [e["message"] for e in events if e["type"] == "notice"]
    done = next((m for m in reversed(notices) if m.startswith("Готово")), "")
    match = re.search(r"чанков (\d+), речи (\d+)", done)
    speech = (
        int(match.group(2)) if match
        else round(sum((e["segment"].get("end_ms") or 0) - (e["segment"].get("start_ms") or 0) for e in finals) / 1000)
    )
    chunks = int(match.group(1)) if match else int(speech * 10)
    expected = int(speech * 10)  # 100 ms chunks

    return {
        "tracks": tracks,
        "finals": len(finals),
        "speech_s": speech,
        "chunks": chunks,
        "dropped_chunks": max(0, expected - chunks),
        "lag_p50_ms": percentiles(lags)[0],
        "lag_p95_ms": percentiles(lags)[1],
        "silence_warnings": sum(1 for m in notices if "нет звука" in m),
        "wall_s": round(wall, 1),
        "window_from_first_final": seconds,
        "rss_mb_before": rss_before,
        "rss_mb_after": server_rss_mb(),
        "session": session_id,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tracks", default="2,4,8", help="сколько дорожек проверять")
    parser.add_argument("--seconds", type=int, default=90, help="длина одного прогона")
    parser.add_argument("--out", default=".artifacts/bench-tracks.json")
    args = parser.parse_args()

    cases = [int(value) for value in args.tracks.split(",") if value.strip()]
    results = [run_case(tracks, args.seconds) for tracks in cases]

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    header = f"{'tracks':>6} {'finals':>7} {'speech':>7} {'dropped':>8} {'lag p50':>8} {'lag p95':>8} {'RSS':>7}"
    print(header)
    for case in results:
        print(
            f"{case['tracks']:>6} {case['finals']:>7} {case['speech_s']:>7} "
            f"{case['dropped_chunks']:>8} {case['lag_p50_ms']:>8} {case['lag_p95_ms']:>8} "
            f"{str(case['rss_mb_after']):>7}"
        )
    print(f"\nотчёт: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
