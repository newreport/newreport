#!/usr/bin/env python3
"""Build the newreport GitHub profile cards from live GitHub data.

The script deliberately uses only the Python standard library so the daily
GitHub Action has nothing to install and nothing to break. It reads every
public repository owned by the account, aggregates language bytes, stars,
forks and public contribution activity, then writes self-hosted SVG cards to
``assets/``.

Environment:
    GITHUB_TOKEN / GH_TOKEN   token used for the API (required in Actions)
    GITHUB_LOGIN              defaults to ``newreport``
"""

from __future__ import annotations

import html
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
LOGIN = os.environ.get("GITHUB_LOGIN", "newreport").strip() or "newreport"
TOKEN = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
API = "https://api.github.com"
USER_AGENT = f"{LOGIN}-profile-cards"

# ---------------------------------------------------------------------------
# Palette
# ---------------------------------------------------------------------------

BG = "#0d1117"
BG_SOFT = "#11161d"
BORDER = "#30363d"
GRID = "#21262d"
TEXT = "#e6edf3"
MUTED = "#8b949e"
FAINT = "#6e7681"
BLUE = "#58a6ff"
CYAN = "#39c5cf"
GREEN = "#3fb950"
YELLOW = "#d29922"
ORANGE = "#f0883e"
PURPLE = "#bc8cff"
RED = "#ff7b72"

SANS = (
    "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
)
MONO = (
    "ui-monospace,SFMono-Regular,'SF Mono',Menlo,Consolas,"
    "'Liberation Mono',monospace"
)

LANGUAGE_COLORS = {
    "CSS": "#663399",
    "JavaScript": "#f1e05a",
    "TypeScript": "#3178c6",
    "Go": "#00add8",
    "Python": "#3572a5",
    "C#": "#178600",
    "C++": "#f34b7d",
    "C": "#555555",
    "HTML": "#e34c26",
    "Vue": "#41b883",
    "React": "#61dafb",
    "Stylus": "#ff6347",
    "Nunjucks": "#3d8137",
    "Rust": "#dea584",
    "Shell": "#89e051",
    "PowerShell": "#012456",
    "Dockerfile": "#384d54",
    "Batchfile": "#c1f12e",
    "Java": "#b07219",
    "Kotlin": "#a97bff",
    "Swift": "#f05138",
    "Ruby": "#701516",
    "PHP": "#4f5d95",
    "Lua": "#000080",
    "Makefile": "#427819",
    "Smalltalk": "#596706",
    "Other": "#8b949e",
}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def fmt_int(value: int) -> str:
    return f"{value:,}"


def truncate(value: str, limit: int) -> str:
    value = " ".join(str(value).split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)].rstrip() + "…"


def text(
    x: float,
    y: float,
    value: object,
    *,
    size: float = 12,
    weight: int | str = 400,
    fill: str = TEXT,
    anchor: str = "start",
    family: str = SANS,
    opacity: float = 1.0,
    spacing: float | None = None,
) -> str:
    attrs = [
        f'x="{x:g}"',
        f'y="{y:g}"',
        f'font-family="{family}"',
        f'font-size="{size:g}"',
        f'font-weight="{weight}"',
        f'fill="{fill}"',
        f'text-anchor="{anchor}"',
    ]
    if opacity != 1.0:
        attrs.append(f'opacity="{opacity:g}"')
    if spacing is not None:
        attrs.append(f'letter-spacing="{spacing:g}"')
    return f'<text {" ".join(attrs)}>{esc(value)}</text>'


def rect(
    x: float,
    y: float,
    width: float,
    height: float,
    *,
    rx: float = 0,
    fill: str = "none",
    stroke: str | None = None,
    stroke_width: float = 1,
    opacity: float = 1.0,
) -> str:
    attrs = [
        f'x="{x:g}"',
        f'y="{y:g}"',
        f'width="{width:g}"',
        f'height="{height:g}"',
    ]
    if rx:
        attrs.append(f'rx="{rx:g}"')
    attrs.append(f'fill="{fill}"')
    if stroke:
        attrs.append(f'stroke="{stroke}"')
        attrs.append(f'stroke-width="{stroke_width:g}"')
    if opacity != 1.0:
        attrs.append(f'opacity="{opacity:g}"')
    return f'<rect {" ".join(attrs)}/>'


def time_ago(moment: datetime, now: datetime) -> str:
    days = max(0, (now - moment).days)
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 30:
        return f"{days}d ago"
    if days < 365:
        return f"{days // 30}mo ago"
    return f"{days // 365}y ago"


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def svg_document(width: int, height: int, title: str, desc: str, body: list[str]) -> str:
    return "\n".join(
        [
            (
                f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
                f'height="{height}" viewBox="0 0 {width} {height}" role="img" '
                f'aria-labelledby="title desc">'
            ),
            f'<title id="title">{esc(title)}</title>',
            f'<desc id="desc">{esc(desc)}</desc>',
            *body,
            "</svg>",
            "",
        ]
    )


# ---------------------------------------------------------------------------
# GitHub API
# ---------------------------------------------------------------------------


class GitHubError(RuntimeError):
    pass


def _request(path: str, *, data: bytes | None = None) -> dict:
    url = API + path
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {TOKEN}",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"

    last_error: Exception | None = None
    for attempt in range(1, 8):
        try:
            request = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except Exception:  # pragma: no cover - defensive
                pass
            if exc.code in (401, 403, 404):
                raise GitHubError(f"GitHub API {exc.code} for {path}: {detail}") from exc
            last_error = exc
            if exc.code < 500 or attempt == 7:
                raise GitHubError(f"GitHub API {exc.code} for {path}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last_error = exc
            if attempt == 7:
                raise GitHubError(f"GitHub API unavailable for {path}: {exc}") from exc

        wait = min(30, 3 * attempt)
        print(f"  retrying {path} in {wait}s ({last_error})", file=sys.stderr)
        time.sleep(wait)

    raise GitHubError(f"GitHub API failed for {path}: {last_error}")


def api(path: str) -> dict:
    return _request(path)


def graphql(query: str, variables: dict) -> dict:
    payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    result = _request("/graphql", data=payload)
    if result.get("errors"):
        message = "; ".join(str(item.get("message")) for item in result["errors"])
        raise GitHubError(f"GitHub GraphQL error: {message}")
    return result.get("data") or {}


def fetch_repositories() -> list[dict]:
    repositories: list[dict] = []
    page = 1
    while True:
        batch = api(
            f"/users/{LOGIN}/repos?per_page=100&page={page}"
            "&type=owner&sort=updated&direction=desc"
        )
        if not isinstance(batch, list):
            raise GitHubError("Unexpected repository payload from GitHub")
        repositories.extend(batch)
        if len(batch) < 100:
            return repositories
        page += 1


def fetch_languages(repo_name: str) -> dict[str, int]:
    quoted = urllib.parse.quote(repo_name, safe="")
    payload: dict = {}
    # GitHub occasionally serves an empty language map for a few seconds after
    # a push while linguist recomputes the repository. Retry before giving up.
    for attempt in range(3):
        payload = api(f"/repos/{LOGIN}/{quoted}/languages")
        if payload:
            break
        if attempt < 2:
            time.sleep(2)
    if not isinstance(payload, dict):
        return {}
    return {str(key): int(value) for key, value in payload.items() if int(value) > 0}


def fetch_contributions() -> int | None:
    query = """
    query($login: String!) {
      user(login: $login) {
        contributionsCollection {
          contributionCalendar { totalContributions }
          restrictedContributionsCount
        }
      }
    }
    """
    try:
        data = graphql(query, {"login": LOGIN})
        collection = data["user"]["contributionsCollection"]
        total = int(collection["contributionCalendar"]["totalContributions"])
        restricted = int(collection.get("restrictedContributionsCount") or 0)
        return max(0, total - restricted)
    except (GitHubError, KeyError, TypeError) as exc:
        print(f"warning: contribution calendar unavailable: {exc}", file=sys.stderr)
        return None


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class Repo:
    name: str
    description: str
    language: str | None
    stars: int
    forks: int
    is_fork: bool
    is_archived: bool
    updated: datetime
    languages: dict[str, int] = field(default_factory=dict)


@dataclass
class Profile:
    login: str
    public_repos: int
    followers: int
    created: datetime
    repos: list[Repo]
    contributions: int | None
    language_bytes: dict[str, int]

    @property
    def total_stars(self) -> int:
        return sum(repo.stars for repo in self.repos)

    @property
    def total_forks(self) -> int:
        return sum(repo.forks for repo in self.repos)

    @property
    def language_count(self) -> int:
        return len(self.language_bytes)

    @property
    def top_repo(self) -> Repo | None:
        if not self.repos:
            return None
        return max(self.repos, key=lambda repo: (repo.stars, repo.updated))


def collect_profile() -> Profile:
    if not TOKEN:
        print(
            "warning: no GITHUB_TOKEN/GH_TOKEN set; using the anonymous API limit",
            file=sys.stderr,
        )

    print(f"Reading @{LOGIN} from the GitHub API…")
    user = api(f"/users/{LOGIN}")
    now = datetime.now(timezone.utc)
    raw_repositories = fetch_repositories()

    repositories: list[Repo] = []
    language_bytes: dict[str, int] = {}
    for index, raw in enumerate(raw_repositories, start=1):
        repo = Repo(
            name=str(raw["name"]),
            description=str(raw.get("description") or ""),
            language=raw.get("language"),
            stars=int(raw.get("stargazers_count") or 0),
            forks=int(raw.get("forks_count") or 0),
            is_fork=bool(raw.get("fork")),
            is_archived=bool(raw.get("archived")),
            updated=parse_time(str(raw["updated_at"])).astimezone(timezone.utc),
        )
        # The profile repository only holds this README and its automation.
        # Counting the generator's own bytes would make the language chart
        # measure itself, so keep it in the repository list but out of the
        # language mix.
        if repo.name.lower() != LOGIN.lower() and not repo.is_fork:
            try:
                repo.languages = fetch_languages(repo.name)
            except GitHubError as exc:
                print(f"warning: languages for {repo.name}: {exc}", file=sys.stderr)
            for language, size in repo.languages.items():
                language_bytes[language] = language_bytes.get(language, 0) + size
        repositories.append(repo)
        print(
            f"  [{index:>2}/{len(raw_repositories)}] {repo.name:<24} "
            f"{repo.language or '—':<12} ★{repo.stars}"
        )

    repositories.sort(
        key=lambda repo: (
            repo.name.lower() == LOGIN.lower(),
            -repo.stars,
            -repo.updated.timestamp(),
        )
    )

    return Profile(
        login=str(user.get("login") or LOGIN),
        public_repos=int(user.get("public_repos") or len(repositories)),
        followers=int(user.get("followers") or 0),
        created=parse_time(str(user["created_at"])),
        repos=repositories,
        contributions=fetch_contributions(),
        language_bytes=language_bytes,
    )


# ---------------------------------------------------------------------------
# SVG building blocks
# ---------------------------------------------------------------------------


def card_base(
    width: int,
    height: int,
    title: str,
    subtitle: str,
    accent: str = BLUE,
    accent_to: str = PURPLE,
) -> list[str]:
    return [
        "<defs>",
        '<linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">',
        f'<stop offset="0" stop-color="{BG}"/>',
        f'<stop offset="1" stop-color="{BG_SOFT}"/>',
        "</linearGradient>",
        '<linearGradient id="accent" x1="0" y1="0" x2="1" y2="0">',
        f'<stop offset="0" stop-color="{accent}"/>',
        f'<stop offset="1" stop-color="{accent_to}"/>',
        "</linearGradient>",
        "</defs>",
        rect(0.5, 0.5, width - 1, height - 1, rx=16, fill="url(#bg)", stroke=BORDER),
        rect(24, 22, 4, 22, rx=2, fill="url(#accent)"),
        text(40, 39, title, size=18, weight=700),
        text(
            width - 24,
            38,
            subtitle.upper(),
            size=9.5,
            fill=FAINT,
            anchor="end",
            spacing=1.1,
        ),
    ]


def render_stats(profile: Profile, now: datetime) -> str:
    width, height = 440, 300
    body = card_base(width, height, "GitHub Stats", "all public repos", BLUE)

    metrics = [
        (24, 88, "Public repos", fmt_int(profile.public_repos), BLUE),
        (166, 88, "Stars earned", fmt_int(profile.total_stars), YELLOW),
        (308, 88, "Forks", fmt_int(profile.total_forks), PURPLE),
        (24, 188, "Followers", fmt_int(profile.followers), GREEN),
        (
            166,
            188,
            "Public contrib. · 1y",
            fmt_int(profile.contributions) if profile.contributions is not None else "—",
            ORANGE,
        ),
        (308, 188, "Languages", fmt_int(profile.language_count), CYAN),
    ]
    for x, y, label, value, color in metrics:
        body.append(f'<circle cx="{x + 3}" cy="{y - 3}" r="3" fill="{color}"/>')
        body.append(text(x + 11, y, label.upper(), size=8.5, fill=MUTED, spacing=0.8))
        body.append(text(x, y + 36, value, size=31, weight=700))

    body.append(rect(24, 246, width - 48, 1, fill=GRID))
    body.append(
        text(
            24,
            272,
            f"Member since {profile.created:%b %Y}",
            size=10,
            fill=MUTED,
        )
    )
    body.append(
        text(
            width - 24,
            272,
            f"Updated {now:%Y-%m-%d}",
            size=10,
            fill=FAINT,
            anchor="end",
        )
    )

    return svg_document(
        width,
        height,
        f"{profile.login} GitHub statistics",
        (
            f"{profile.public_repos} public repositories, {profile.total_stars} stars, "
            f"{profile.total_forks} forks, {profile.followers} followers, "
            f"{profile.language_count} languages."
        ),
        body,
    )


def render_languages(profile: Profile, now: datetime) -> str:
    width, height = 440, 300
    body = card_base(
        width, height, "Most Used Languages", "by bytes", PURPLE, accent_to=CYAN
    )

    languages = sorted(
        profile.language_bytes.items(), key=lambda item: item[1], reverse=True
    )
    total = sum(size for _, size in languages)
    visible = languages[:8]
    remainder = sum(size for _, size in languages[8:])
    if remainder:
        visible.append(("Other", remainder))

    if not visible:
        body.append(text(24, 100, "No language data yet.", size=12, fill=MUTED))
        return svg_document(
            width,
            height,
            "Most used languages",
            "No public language data.",
            body,
        )

    max_share = max(size for _, size in visible) / total if total else 1
    y = 76
    for language, size in visible:
        share = size / total if total else 0
        color = LANGUAGE_COLORS.get(language, LANGUAGE_COLORS["Other"])
        bar_width = max(3.0, 198 * (share / max_share)) if max_share else 3.0
        body.append(f'<circle cx="28" cy="{y - 4}" r="4.5" fill="{color}"/>')
        body.append(text(40, y, truncate(language, 13), size=11.5, fill=TEXT))
        body.append(rect(148, y - 9, 198, 7, rx=3.5, fill=GRID))
        body.append(rect(148, y - 9, bar_width, 7, rx=3.5, fill=color))
        body.append(
            text(416, y, f"{share * 100:.1f}%", size=10.5, fill=MUTED, anchor="end")
        )
        y += 21

    body.append(rect(24, 258, width - 48, 1, fill=GRID))
    note = f"{profile.language_count} languages · Rust: currently learning"
    body.append(text(24, 282, note, size=9.5, fill=FAINT))
    body.append(text(width - 24, 282, f"{now:%Y-%m-%d}", size=9.5, fill=FAINT, anchor="end"))

    top = ", ".join(
        f"{language} {size * 100 / total:.1f}%" for language, size in visible[:5]
    )
    return svg_document(
        width,
        height,
        f"{profile.login} most used languages",
        f"Language bytes across public repositories: {top}.",
        body,
    )


def render_repositories(profile: Profile, now: datetime) -> str:
    width = 900
    columns = 2
    rows = max(1, (len(profile.repos) + columns - 1) // columns)
    height = 84 + rows * 46 + 34
    body = card_base(
        width,
        height,
        "Public Repositories",
        f"{profile.public_repos} repos · refreshed daily",
        GREEN,
        accent_to=CYAN,
    )

    column_x = [24, 460]
    row_height = 46
    half = (len(profile.repos) + 1) // 2

    for index, repo in enumerate(profile.repos):
        column = 0 if index < half else 1
        row = index if column == 0 else index - half
        x = column_x[column]
        y = 84 + row * row_height

        language = repo.language or "no language"
        color = LANGUAGE_COLORS.get(language, LANGUAGE_COLORS["Other"])
        meta = f"{language} · ★ {fmt_int(repo.stars)} · updated {time_ago(repo.updated, now)}"

        body.append(f'<circle cx="{x + 4}" cy="{y - 4}" r="4" fill="{color}"/>')
        body.append(text(x + 14, y, truncate(repo.name, 34), size=13, weight=700))
        body.append(text(x + 14, y + 16, truncate(meta, 58), size=9.5, fill=MUTED))

        tag = "FORK" if repo.is_fork else ("ARCHIVED" if repo.is_archived else "")
        if tag:
            tag_width = 38 if tag == "FORK" else 60
            body.append(
                rect(
                    x + 416 - tag_width,
                    y - 13,
                    tag_width,
                    17,
                    rx=8,
                    fill=GRID,
                    stroke=BORDER,
                )
            )
            body.append(
                text(
                    x + 416 - tag_width / 2,
                    y - 1,
                    tag,
                    size=7.5,
                    fill=FAINT,
                    anchor="middle",
                    spacing=0.7,
                )
            )

        if row < rows - 1:
            body.append(rect(x, y + 30, 416, 1, fill=GRID))

    body.append(rect(24, height - 38, width - 48, 1, fill=GRID))
    body.append(
        text(
            24,
            height - 15,
            "Every public repository, including forks and empty repos.",
            size=9.5,
            fill=FAINT,
        )
    )
    body.append(
        text(
            width - 24,
            height - 15,
            f"GitHub REST API · {now:%Y-%m-%d}",
            size=9.5,
            fill=FAINT,
            anchor="end",
        )
    )

    return svg_document(
        width,
        height,
        f"{profile.login} public repositories",
        f"All {profile.public_repos} public repositories with primary language, stars and last update.",
        body,
    )


def render_banner(profile: Profile, now: datetime) -> str:
    width, height = 1000, 260
    top_repo = profile.top_repo
    stars = profile.total_stars
    repo_count = profile.public_repos
    since = profile.created.year

    body = [
        "<defs>",
        '<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">',
        '<stop offset="0" stop-color="#0b1220"/>',
        '<stop offset="0.55" stop-color="#0d1117"/>',
        '<stop offset="1" stop-color="#10161f"/>',
        "</linearGradient>",
        '<linearGradient id="name" x1="0" y1="0" x2="1" y2="0">',
        f'<stop offset="0" stop-color="{TEXT}"/>',
        f'<stop offset="1" stop-color="{BLUE}"/>',
        "</linearGradient>",
        '<radialGradient id="glowBlue" cx="50%" cy="50%" r="50%">',
        '<stop offset="0" stop-color="#1f6feb" stop-opacity="0.28"/>',
        '<stop offset="1" stop-color="#1f6feb" stop-opacity="0"/>',
        "</radialGradient>",
        '<radialGradient id="glowPurple" cx="50%" cy="50%" r="50%">',
        '<stop offset="0" stop-color="#8957e5" stop-opacity="0.22"/>',
        '<stop offset="1" stop-color="#8957e5" stop-opacity="0"/>',
        "</radialGradient>",
        '<pattern id="grid" width="36" height="36" patternUnits="userSpaceOnUse">',
        '<path d="M 36 0 L 0 0 0 36" fill="none" stroke="#1f2937" stroke-width="1" opacity="0.55"/>',
        "</pattern>",
        "</defs>",
        rect(1, 1, width - 2, height - 2, rx=18, fill="url(#bg)", stroke=BORDER),
        rect(1, 1, width - 2, height - 2, rx=18, fill="url(#grid)"),
        f'<circle cx="120" cy="30" r="230" fill="url(#glowBlue)"/>',
        f'<circle cx="820" cy="250" r="220" fill="url(#glowPurple)"/>',
        # Left side
        text(56, 76, "// HELLO, WORLD", size=11, fill=CYAN, family=MONO, spacing=2),
        f'<text x="54" y="128" font-family="{SANS}" font-size="48" font-weight="800" '
        f'fill="url(#name)" letter-spacing="-1">newreport</text>',
        text(
            56,
            160,
            "Full-stack engineer · Go / TypeScript / Python / Rust",
            size=16,
            fill="#c9d1d9",
        ),
        text(
            56,
            186,
            "全栈工程师 · 喜欢把复杂的事情做简单",
            size=13,
            fill=MUTED,
        ),
    ]

    pills = [
        (f"{repo_count} public repos", 126),
        (f"{stars} stars", 90),
        (f"since {since}", 94),
    ]
    x = 56
    for label, pill_width in pills:
        body.append(
            rect(x, 208, pill_width, 28, rx=14, fill="#161b22", stroke=BORDER)
        )
        body.append(
            text(
                x + pill_width / 2,
                226,
                label,
                size=10.5,
                fill="#c9d1d9",
                anchor="middle",
            )
        )
        x += pill_width + 10

    # Terminal panel
    body.extend(
        [
            rect(612, 46, 334, 168, rx=12, fill="#010409", stroke=BORDER),
            rect(612, 46, 334, 28, rx=12, fill="#161b22"),
            rect(612, 64, 334, 10, fill="#161b22"),
            f'<circle cx="630" cy="60" r="4" fill="{RED}"/>',
            f'<circle cx="644" cy="60" r="4" fill="{YELLOW}"/>',
            f'<circle cx="658" cy="60" r="4" fill="{GREEN}"/>',
            text(680, 64, "newreport@github: ~", size=9, fill=FAINT, family=MONO),
            text(632, 100, "$ whoami", size=10.5, fill=GREEN, family=MONO),
            text(632, 120, "full-stack engineer", size=10.5, fill="#c9d1d9", family=MONO),
            text(632, 146, "$ cat stack.txt", size=10.5, fill=GREEN, family=MONO),
            text(
                632,
                166,
                "go · typescript · python · rust",
                size=10.5,
                fill="#c9d1d9",
                family=MONO,
            ),
            text(632, 192, "$ ", size=10.5, fill=GREEN, family=MONO),
            f'<rect x="646" y="182" width="7" height="12" fill="{CYAN}" opacity="0.85"/>',
        ]
    )

    description = (
        f"{profile.login} — {repo_count} public repos, {stars} stars, "
        f"{profile.language_count} languages; top repo {top_repo.name if top_repo else 'none'}."
    )
    return svg_document(width, height, f"{profile.login} profile banner", description, body)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def write_asset(name: str, content: str) -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    path = ASSETS / name
    path.write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {path.relative_to(ROOT)} ({len(content):,} bytes)")


def main() -> int:
    profile = collect_profile()
    now = datetime.now(timezone.utc)

    write_asset("banner.svg", render_banner(profile, now))
    write_asset("stats.svg", render_stats(profile, now))
    write_asset("languages.svg", render_languages(profile, now))
    write_asset("repositories.svg", render_repositories(profile, now))

    print(
        f"\nDone: {profile.public_repos} repos, {profile.total_stars} stars, "
        f"{profile.total_forks} forks, {profile.followers} followers, "
        f"{profile.language_count} languages, "
        f"{profile.contributions if profile.contributions is not None else 'n/a'} contributions."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except GitHubError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
