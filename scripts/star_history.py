"""Refresh the repository's Dark and Light star history SVG charts.

Works both inside GitHub Actions (via ``GITHUB_TOKEN`` + Python stdlib) and
locally (via an authenticated ``gh`` CLI). Only aggregate ``(date, count)``
snapshots are written to ``docs/visuals/stars.csv`` — no usernames or profile
data are stored.
"""

from __future__ import annotations

import csv
import json
import os
import subprocess
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "visuals"
DATA_CSV = OUT / "stars.csv"
DARK_SVG = OUT / "stars.svg"
LIGHT_SVG = OUT / "stars-light.svg"
DEFAULT_REPO = "niyaazshaikhh/Labelit"

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#141820",
        "border": "#30363d",
        "star": "#ffcb47",
        "line": "#ffcb47",
        "area_top": "#ffcb47",
        "area_opacity": "0.24",
        "grid": "#2d333b",
        "text": "#f0f6fc",
        "muted": "#9198a1",
        "dot_stroke": "#141820",
        "grad_id": "areaDark",
    },
    "light": {
        "bg": "#f6f8fa",
        "border": "#d0d7de",
        "star": "#d97706",
        "line": "#d97706",
        "area_top": "#f59e0b",
        "area_opacity": "0.22",
        "grid": "#d8dee4",
        "text": "#1f2328",
        "muted": "#57606a",
        "dot_stroke": "#f6f8fa",
        "grad_id": "areaLight",
    },
}


def _api_get(url: str, token: str, accept: str) -> tuple[object, str]:
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "labelit-star-history",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        link = resp.headers.get("Link", "")
        return json.loads(resp.read().decode("utf-8")), link


def _next_link(link_header: str) -> str | None:
    if not link_header:
        return None
    for part in link_header.split(","):
        segs = [s.strip() for s in part.split(";")]
        if len(segs) >= 2 and segs[1] == 'rel="next"':
            return segs[0].strip("<>")
    return None


def _fetch_via_token(repo: str, token: str) -> tuple[int, dict[date, int]]:
    meta, _ = _api_get(
        f"https://api.github.com/repos/{repo}",
        token,
        "application/vnd.github+json",
    )
    live_count = int(meta["stargazers_count"])  # type: ignore[index]

    daily_adds: dict[date, int] = {}
    url: str | None = f"https://api.github.com/repos/{repo}/stargazers?per_page=100"
    try:
        while url:
            rows, link = _api_get(url, token, "application/vnd.github.star+json")
            if isinstance(rows, list):
                for row in rows:
                    ts = row.get("starred_at") if isinstance(row, dict) else None
                    if isinstance(ts, str) and len(ts) >= 10:
                        d = date.fromisoformat(ts[:10])
                        daily_adds[d] = daily_adds.get(d, 0) + 1
            url = _next_link(link)
    except urllib.error.HTTPError:
        # Fall back cleanly to snapshot-only count if stargazers endpoint is unavailable.
        daily_adds = {}

    return live_count, daily_adds


def _fetch_via_gh(repo: str) -> tuple[int, dict[date, int]]:
    raw_count = subprocess.check_output(
        ["gh", "api", f"repos/{repo}", "--jq", ".stargazers_count"],
        text=True,
    ).strip()
    live_count = int(raw_count)

    daily_adds: dict[date, int] = {}
    try:
        raw_dates = subprocess.check_output(
            [
                "gh",
                "api",
                "--paginate",
                "-H",
                "Accept: application/vnd.github.star+json",
                f"repos/{repo}/stargazers?per_page=100",
                "--jq",
                ".[] | .starred_at[0:10]",
            ],
            text=True,
        )
        for line in raw_dates.splitlines():
            s = line.strip()
            if len(s) == 10:
                d = date.fromisoformat(s)
                daily_adds[d] = daily_adds.get(d, 0) + 1
    except (subprocess.CalledProcessError, ValueError):
        daily_adds = {}

    return live_count, daily_adds


def _load_history(path: Path) -> dict[date, int]:
    if not path.exists():
        return {}
    history: dict[date, int] = {}
    with path.open(encoding="utf-8") as f:
        for row in csv.reader(f):
            if len(row) >= 2 and row[0].strip():
                history[date.fromisoformat(row[0].strip())] = int(row[1].strip())
    return history


def _merge_history(
    existing: dict[date, int],
    daily_adds: dict[date, int],
    live_count: int,
    today: date,
) -> dict[date, int]:
    history = dict(existing)

    # Seed any earlier star dates not yet tracked in CSV using aggregate cumulative counts.
    if daily_adds:
        running = 0
        for d in sorted(daily_adds):
            running += daily_adds[d]
            if d < today and (d not in history or history[d] < running):
                history[d] = running

    # Today's snapshot is always the authoritative live stargazers_count (handles unstars too).
    history[today] = live_count
    return dict(sorted(history.items()))


def _y_ticks(peak: int) -> tuple[int, list[int]]:
    max_val = max(1, peak)
    if max_val <= 2:
        return max_val, [0, max_val]
    if max_val % 2 == 0:
        return max_val, [0, max_val // 2, max_val]
    rounded = max_val + 1
    return rounded, [0, rounded // 2, rounded]


def render_chart(history: dict[date, int], theme_name: str = "dark") -> str:
    t = THEMES[theme_name]
    dates = sorted(history)
    start, end = dates[0], dates[-1]
    span = max(1, (end - start).days)
    raw_peak = max(history.values(), default=0)
    y_max, ticks = _y_ticks(raw_peak)

    left, right, top, bottom = 320, 1020, 32, 122
    width = right - left
    height = bottom - top

    def pt_y(val: int) -> int:
        return round(bottom - height * val / y_max)

    if len(dates) == 1:
        y = pt_y(history[end])
        points = [(left, y), (right, y)]
        start_label = start.isoformat()
        mid_label = ""
        end_label = "Today"
    else:
        points = [
            (round(left + width * (d - start).days / span), pt_y(history[d]))
            for d in dates
        ]
        start_label = start.isoformat()
        mid_label = (
            dates[len(dates) // 2].isoformat()
            if len(dates) >= 3 and span >= 2
            else ""
        )
        end_label = end.isoformat()

    line_pts = " ".join(f"{x},{y}" for x, y in points)
    area_pts = f"{points[0][0]},{bottom} {line_pts} {points[-1][0]},{bottom}"
    end_x, end_y = points[-1]

    count = history[end]
    unit = "star" if count == 1 else "stars"

    grid_lines = "\n    ".join(
        f'<path d="M{left} {pt_y(v)}H{right}" stroke="{t["grid"]}" stroke-width="1" fill="none"/>'
        for v in ticks
    )
    y_labels = "\n      ".join(
        f'<text x="{left - 16}" y="{pt_y(v) + 5}" text-anchor="end">{v}</text>'
        for v in ticks
    )
    mid_svg = (
        f'<text x="{(left + right) // 2}" y="150" text-anchor="middle">{mid_label}</text>'
        if mid_label
        else ""
    )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 176" width="1080" height="176" role="img" aria-label="{count} {unit} on {end.isoformat()} UTC">
  <title>{count} {unit} on {end.isoformat()} UTC</title>
  <defs>
    <linearGradient id="{t['grad_id']}" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="{t['area_top']}" stop-opacity="{t['area_opacity']}"/>
      <stop offset="100%" stop-color="{t['area_top']}" stop-opacity="0"/>
    </linearGradient>
  </defs>
  <rect x="0.75" y="0.75" width="1078.5" height="174.5" rx="16" fill="{t['bg']}" stroke="{t['border']}" stroke-width="1.5"/>
  <path d="M55 44L62 59L79 61L66 73L69 90L55 82L40 90L43 73L31 61L48 59Z" fill="{t['star']}"/>
  <g font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Arial, sans-serif">
    <text x="96" y="81" font-weight="700" font-size="38" fill="{t['text']}">{count} {unit}</text>
    <text x="34" y="122" font-size="16" fill="{t['muted']}">Updated {end.isoformat()} UTC</text>
    <text x="34" y="144" font-size="13" fill="{t['muted']}">Auto-updated on star &amp; daily</text>
    {grid_lines}
    <g fill="{t['muted']}" font-size="15">
      {y_labels}
      <text x="{left}" y="150">{start_label}</text>
      {mid_svg}
      <text x="{right}" y="150" text-anchor="end">{end_label}</text>
    </g>
    <polygon points="{area_pts}" fill="url(#{t['grad_id']})"/>
    <polyline points="{line_pts}" stroke="{t['line']}" stroke-width="3.5" stroke-linejoin="round" stroke-linecap="round" fill="none"/>
    <circle cx="{end_x}" cy="{end_y}" r="6.5" fill="{t['line']}" stroke="{t['dot_stroke']}" stroke-width="2.5"/>
  </g>
</svg>
"""


def main() -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO).strip() or DEFAULT_REPO
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    today = datetime.now(timezone.utc).date()

    if token:
        live_count, daily_adds = _fetch_via_token(repo, token)
    else:
        live_count, daily_adds = _fetch_via_gh(repo)

    existing = _load_history(DATA_CSV)
    history = _merge_history(existing, daily_adds, live_count, today)

    OUT.mkdir(parents=True, exist_ok=True)
    with DATA_CSV.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(
            (d.isoformat(), n) for d, n in history.items()
        )

    DARK_SVG.write_text(render_chart(history, "dark"), encoding="utf-8", newline="\n")
    LIGHT_SVG.write_text(render_chart(history, "light"), encoding="utf-8", newline="\n")
    print(f"Updated star history: {live_count} star(s), {len(history)} snapshot day(s).")


if __name__ == "__main__":
    main()
