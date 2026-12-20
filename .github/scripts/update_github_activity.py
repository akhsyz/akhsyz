"""Refresh the profile's contribution card from GitHub's authenticated calendar."""

from datetime import UTC, datetime, timedelta, timezone
from http.client import HTTPException
from json import JSONDecodeError, dumps, load
from os import environ, name as os_name
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont, PngImagePlugin

FIRST_YEAR = 2024
FIRST_CARD_COUNTS = {2024: 20, 2025: 104, 2026: 212}
CARD = Path("github-activity.png")
COUNTS_KEY = "github-activity-counts"
WIB = timezone(timedelta(hours=7))


def calendar_query(now):
    """Ask for one calendar-year range at a time in a single API request."""
    years = range(FIRST_YEAR, now.year + 1)
    fields = []
    for year in years:
        start = datetime(year, 1, 1, tzinfo=UTC)
        end = min(now, datetime(year + 1, 1, 1, tzinfo=UTC) - timedelta(seconds=1))
        fields.append(
            f'y{year}: contributionsCollection(from: "{start:%Y-%m-%dT%H:%M:%SZ}",'
            f' to: "{end:%Y-%m-%dT%H:%M:%SZ}")'
            ' { contributionCalendar { totalContributions } }'
        )
    return years, "query { viewer { login " + " ".join(fields) + " } }"


def fetch_counts(token, expected_login, now):
    years, query = calendar_query(now)
    request = Request(
        "https://api.github.com/graphql",
        data=dumps({"query": query}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "github-profile-activity",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            scope_header = response.headers.get("X-OAuth-Scopes")
            if scope_header is not None:
                scopes = {scope.strip() for scope in scope_header.split(",")}
                if not scopes.intersection({"read:user", "user"}):
                    raise ValueError("Use a classic GitHub token with the read:user scope.")
            payload = load(response)
    except HTTPError as error:
        raise ValueError(f"GitHub API returned HTTP {error.code}. Check the token and API status.") from None
    except (URLError, HTTPException, TimeoutError, JSONDecodeError, UnicodeError):
        raise ValueError("Could not read the GitHub API response. Try the workflow again.") from None

    if payload.get("errors"):
        raise ValueError("GitHub rejected the contribution calendar query. Check token access.")
    try:
        viewer = payload["data"]["viewer"]
        if viewer["login"].casefold() != expected_login.casefold():
            raise ValueError("The token must belong to the owner of the profile repository.")
        counts = {
            year: viewer[f"y{year}"]["contributionCalendar"]["totalContributions"]
            for year in years
        }
    except (KeyError, TypeError, AttributeError):
        raise ValueError("GitHub returned an incomplete contribution calendar.") from None
    if any(type(count) is not int or count < 0 for count in counts.values()):
        raise ValueError("GitHub returned an invalid contribution count.")
    return counts


def render_card(counts, as_of, output):
    scale, width = 2, 1280
    height = max(376, 137 + 79 * (len(counts) - 1) + 64)
    image = Image.new("RGBA", (width * scale, height * scale))
    draw = ImageDraw.Draw(image)
    navy, panel, border = "#151F34", "#1A2946", "#3C5279"
    cream, muted, blue = "#F4F1E9", "#B9C8E1", "#789DFF"

    if os_name == "nt":
        font_dir = Path(environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        faces = {"plain": "segoeui.ttf", "bold": "segoeuib.ttf", "mono": "consola.ttf"}
    else:
        font_dir = Path("/usr/share/fonts/truetype/dejavu")
        faces = {"plain": "DejaVuSans.ttf", "bold": "DejaVuSans-Bold.ttf", "mono": "DejaVuSansMono.ttf"}

    def point(*values):
        return tuple(round(value * scale) for value in values)

    def text(x, y, value, face, size, color, anchor="lm"):
        font = ImageFont.truetype(str(font_dir / faces[face]), size * scale)
        draw.text(point(x, y), value, font=font, fill=color, anchor=anchor)

    outline = point(1, 1, width - 2, height - 2)
    draw.rounded_rectangle(outline, radius=24 * scale, fill=panel)
    draw.rounded_rectangle(point(1, 1, 403, height - 2), radius=24 * scale, fill=navy)
    draw.rectangle(point(378, 2, 408, height - 3), fill=navy)
    draw.line(point(408, 1, 408, height - 2), fill=border, width=2 * scale)
    draw.rounded_rectangle(outline, radius=24 * scale, outline=border, width=2 * scale)

    total = f"{sum(counts.values()):,}"
    total_font_size = min(136, 440 // len(total))
    draw.rectangle(point(54, 59, 66, 71), fill=blue)
    text(81, 65, "TOTAL CONTRIBUTIONS", "mono", 24, muted)
    text(49, 179, total, "bold", total_font_size, cream)
    draw.line(point(54, 270, 352, 270), fill=border, width=2 * scale)
    text(54, 315, f"Through {as_of:%b} {as_of.day}, {as_of.year}", "plain", 24, muted)

    text(462, 65, "BY YEAR", "mono", 24, muted)
    maximum = max(max(counts.values()), 1)
    bar_start, bar_span = 594, 475
    for index, (year, count) in enumerate(sorted(counts.items(), reverse=True)):
        y = 137 + index * 79
        text(462, y, str(year), "mono", 31, cream)
        draw.rounded_rectangle(point(bar_start, y - 9, bar_start + bar_span, y + 9),
                               radius=5 * scale, fill="#2B3C60")
        if count:
            length = bar_span * count / maximum
            draw.rounded_rectangle(point(bar_start, y - 9, bar_start + length, y + 9),
                                   radius=5 * scale, fill=blue)
        text(1219, y, f"{count:,}", "bold", 34, cream, anchor="rm")

    metadata = PngImagePlugin.PngInfo()
    metadata.add_text(COUNTS_KEY, dumps(counts, sort_keys=True))
    temporary = output.with_suffix(".tmp")
    image.resize((width, height), Image.Resampling.LANCZOS).save(
        temporary, format="PNG", pnginfo=metadata, optimize=True
    )
    temporary.replace(output)


def update_card(counts, as_of, output):
    previous_counts = None
    if output.is_file():
        with Image.open(output) as image:
            previous_counts = image.info.get(COUNTS_KEY)
    if previous_counts is None:
        # The initial image uses totals the profile owner saw while signed in.
        for year, minimum in FIRST_CARD_COUNTS.items():
            current = counts.get(year)
            if current is not None and current < minimum:
                raise ValueError(
                    f"GitHub reported {current} contributions for {year}; the original card "
                    f"already showed {minimum}. The card was preserved. Check private contribution access."
                )
    if previous_counts == dumps(counts, sort_keys=True):
        print("Contribution totals are unchanged.")
        return
    render_card(counts, as_of, output)
    print("Updated the card with " + ", ".join(f"{year}: {counts[year]}" for year in sorted(counts)))


def main():
    token = environ.get("PROFILE_CONTRIBUTIONS_TOKEN")
    if not token:
        raise ValueError("Add the PROFILE_CONTRIBUTIONS_TOKEN Actions repository secret.")
    now = datetime.now(UTC).replace(microsecond=0)
    owner = environ["GITHUB_REPOSITORY_OWNER"]
    counts = fetch_counts(token, owner, now)
    update_card(counts, now.astimezone(WIB).date(), CARD)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError) as error:
        raise SystemExit(f"Activity card update failed: {error}") from None
