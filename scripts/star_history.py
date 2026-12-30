"""Run python scripts/star_history.py with an authenticated gh CLI to refresh the README chart."""

import csv
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "docs" / "visuals"
REPO = "niyaazshaikhh/Labelit"


def chart(history: dict[date, int]) -> str:
    dates = sorted(history)
    start, end = dates[0], dates[-1]
    span = max(1, (end - start).days)
    peak = max(1, *history.values())
    points = [
        (round(315 + 704 * (d - start).days / span), round(118 - 88 * history[d] / peak))
        for d in dates
    ]
    path = " ".join(f"{x},{y}" for x, y in points)
    x, y = points[-1]
    count = history[end]
    unit = "star" if count == 1 else "stars"
    start_label = start.isoformat() if len(dates) > 1 else "First snapshot"
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 174" width="1080" height="174">
  <title>{count} {unit} on {end.isoformat()} UTC</title>
  <rect width="1080" height="174" rx="16" fill="#171a21"/>
  <path d="M55 44L62 59L79 61L66 73L69 90L55 82L40 90L43 73L31 61L48 59Z" fill="#ffd05a"/>
  <g font-family="Segoe UI,Arial,sans-serif">
    <text x="95" y="82" font-weight="bold" font-size="38" fill="white">{count} {unit}</text>
    <text x="34" y="126" font-size="20" fill="#c4c8d4">{end.isoformat()} UTC</text>
    <path d="M315 30H1019M315 74H1019M315 118H1019" stroke="#39404d" fill="none"/>
    <g fill="#c4c8d4" font-size="18">
      <text x="300" y="36" text-anchor="end">{peak}</text>
      <text x="300" y="124" text-anchor="end">0</text>
      <text x="315" y="151">{start_label}</text>
      <text x="1019" y="151" text-anchor="end">{"Latest" if len(dates) > 1 else ""}</text>
    </g>
    <polyline points="{path}" stroke="#ffd05a" stroke-width="4" fill="none"/>
    <circle cx="{x}" cy="{y}" r="7" fill="#ffd05a" stroke="#171a21" stroke-width="2"/>
  </g>
</svg>
"""


def main() -> None:
    # Only store counts. No external chart service or list of stargazers is needed.
    count = int(subprocess.check_output(
        ["gh", "api", f"repos/{REPO}", "--jq", ".stargazers_count"], text=True
    ))
    data = OUT / "stars.csv"
    with data.open(encoding="utf-8") as file:
        history = {date.fromisoformat(d): int(n) for d, n in csv.reader(file)}
    history[datetime.now(timezone.utc).date()] = count
    with data.open("w", encoding="utf-8", newline="") as file:
        csv.writer(file, lineterminator="\n").writerows(sorted(history.items()))
    (OUT / "stars.svg").write_text(chart(history), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
