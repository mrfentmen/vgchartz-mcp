#!/usr/bin/env python3
"""MCP server that parses sales charts and game data from VGChartz"""

import argparse
import asyncio
import contextlib
import re

import httpx
from bs4 import BeautifulSoup
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp import types

BASE_URL = "https://www.vgchartz.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

REGIONS_WEEKLY = ["Global", "USA", "Europe", "UK", "Germany", "France", "Japan"]
REGIONS_GAMEDB = ["All", "America", "Japan", "PAL"]
ORDERS = ["Sales", "VGChartzScore", "CriticScore", "UserScore", "Year"]

app = Server("vgchartz-mcp")


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def strip_html(fragment: str) -> str:
    return clean(re.sub(r"<[^>]+>", " ", fragment or ""))


def parse_number_millions(raw: str) -> float | None:
    """Parse a sales figure like '5.26m', '1,561.95' into millions."""
    s = clean(raw).replace(",", "")
    m = re.match(r"^([\d.]+)\s*m$", s, re.I)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    m = re.match(r"^([\d.]+)$", s)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


async def fetch_html(path: str, params: dict | None = None) -> str:
    async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True, timeout=20) as client:
        resp = await client.get(BASE_URL + path, params=params)
        resp.raise_for_status()
        return resp.text


def normalize_game_ref(ref: str) -> str:
    """Accept a game URL, a numeric game id, or an id+slug path -> /game/<id>/<slug>/."""
    ref = (ref or "").strip()
    m = re.search(r"vgchartz\.com/game/(\d+)(/[^/?]*)?", ref)
    if m:
        return f"/game/{m.group(1)}{m.group(2) or ''}/"
    if re.fullmatch(r"\d+", ref):
        return f"/game/{ref}/"
    raise ValueError(f"Cannot interpret game reference: {ref!r}. Pass a VGChartz game URL or numeric id.")


# ----- weekly / yearly chart parsing ------------------------------------------


def parse_chart_entries(html: str) -> list[dict]:
    """Parse the ranked game tables used by weekly (and similar) chart pages.

    Each entry is a <tr> whose first <td> is a rank number and which links to
    a /game/<id>/ page. Nested tables hold title/platform/publisher/genre.
    """
    soup = BeautifulSoup(html, "html.parser")
    entries = []
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td", recursive=False)
        if not tds:
            continue
        rank_text = clean(tds[0].get_text())
        if not re.fullmatch(r"\d+", rank_text):
            continue
        link = tr.find("a", href=re.compile(r"/game/\d+/"))
        if not link:
            continue
        entry = {
            "rank": int(rank_text),
            "title": clean(link.get_text()),
            "url": link.get("href", ""),
            "game_id": int(re.search(r"/game/(\d+)/", link.get("href", "")).group(1)),
            "platform": "",
            "publisher": "",
            "genre": "",
            "weekly_sales": None,
            "total_sales": None,
            "week_number": None,
        }
        plat = tr.find("a", href=re.compile(r"/platform/\d+/"))
        if plat:
            entry["platform"] = clean(plat.get_text())
        company = tr.find("a", href=re.compile(r"/compan(?:y|ies)/\d+/"))
        if company:
            entry["publisher"] = clean(company.get_text())
            # genre is the plain text following the publisher link: "Nintendo, Fighting"
            genre_bits = []
            for sib in company.next_siblings:
                if getattr(sib, "name", None) == "a":
                    break
                genre_bits.append(str(sib))
            genre = strip_html("".join(genre_bits)).lstrip(", ").strip()
            if genre:
                entry["genre"] = genre
        # sales cells: numeric-ish tds after the title cell
        nums = []
        for td in tds[1:]:
            txt = clean(td.get_text())
            if txt and (re.match(r"^[\d,.]+\s*m?$", txt) or txt in ("N/A",)):
                nums.append(txt)
        if len(nums) >= 2:
            entry["weekly_sales"] = nums[0]
            entry["weekly_sales_millions"] = parse_number_millions(nums[0])
            entry["total_sales"] = nums[1]
            entry["total_sales_millions"] = parse_number_millions(nums[1])
            if len(nums) >= 3:
                entry["week_number"] = nums[2]
        entries.append(entry)
    return entries


def parse_chart_index(html: str, path_pattern: str) -> list[dict]:
    """Parse a chart index table: date column + one link column per region.

    path_pattern e.g. r"/weekly/(\\d+)/([A-Za-z]+)/" -> id + region per link.
    """
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for tr in soup.find_all("tr"):
        links = [(clean(a.get_text()), a.get("href", "")) for a in tr.find_all("a", href=re.compile(path_pattern))]
        if not links:
            continue
        tds = tr.find_all("td", recursive=False)
        date = clean(tds[0].get_text()) if tds else ""
        regions = {}
        for region_text, href in links:
            m = re.search(path_pattern, href)
            if m:
                key = region_text or (m.group(2) if m.groups() and m.lastindex and m.lastindex >= 2 else href)
                regions[key] = m.group(1) if m.groups() else href
        rows.append({"date": date, "regions": regions, "links": {r: u for (r, u) in links}})
    return rows


def format_chart(entries: list[dict], header: str) -> str:
    if not entries:
        return f"{header}\n\nNo entries found."
    lines = [header, ""]
    for e in entries:
        weekly = e.get("weekly_sales") or e.get("sales") or "N/A"
        total = e.get("total_sales") or ""
        lines.append(f"{e['rank']}. {e['title']} ({e.get('platform', '')}) — {weekly}" + (f" weekly, {total} total" if total else ""))
        bits = []
        if e.get("publisher"):
            bits.append(f"Publisher: {e['publisher']}")
        if e.get("genre"):
            bits.append(f"Genre: {e['genre']}")
        if e.get("week_number"):
            bits.append(f"Week #: {e['week_number']}")
        if e.get("url"):
            bits.append(e["url"])
        if bits:
            lines.append("   " + "  |  ".join(bits))
    return "\n".join(lines)


def parse_totals_table(html: str, page_title: str) -> dict:
    """Parse /charts/platform_totals/ tables (Pos, Platform, [regions...], Global)."""
    soup = BeautifulSoup(html, "html.parser")
    best_table = None
    for table in soup.find_all("table"):
        text = table.get_text()
        if re.search(r"PlayStation|Nintendo|Xbox|PC", text) and re.search(r"Global|Japan", text):
            if best_table is None or len(table) > len(best_table):
                best_table = table
    if best_table is None:
        return {"title": page_title, "rows": []}
    rows = []
    for tr in best_table.find_all("tr"):
        tds = tr.find_all("td")
        cells = [clean(td.get_text()) for td in tds]
        if len(cells) >= 3 and re.fullmatch(r"\d+", cells[0]):
            cells[0] = int(cells[0])
            rows.append(dict(zip(["pos", "platform"] + _TOTAL_COLS[: len(cells) - 2], cells)))
    return {"title": page_title, "rows": rows}


_TOTAL_COLS = ["north_america", "europe", "japan", "rest_of_world", "global"]


def format_totals(data: dict) -> str:
    lines = [f"# {data['title']}", ""]
    for r in data["rows"]:
        parts = [f"{r.get('platform', '')}"]
        for key in ("north_america", "europe", "japan", "rest_of_world", "global"):
            if r.get(key):
                parts.append(f"{key.replace('_', ' ').title()}: {r[key]}m")
        lines.append(f"{r['pos']}. " + "  |  ".join(parts))
    return "\n".join(lines) if len(lines) > 2 else f"# {data['title']}\n\nNo data found."


# ----- gamedb (game search) parsing -------------------------------------------


GAMEDB_SHOW_FLAGS = {
    "showtotalsales": 1,
    "shownasales": 1,
    "showpalsales": 1,
    "showjapansales": 1,
    "showothersales": 1,
    "showreleasedate": 1,
    "showpublisher": 1,
    "showdeveloper": 1,
    "showvgchartzscore": 1,
    "showuserscore": 1,
    "showcriticscore": 1,
    "showlastupdate": 0,
    "showshipped": 0,
    "showmultiplat": 0,
}


def parse_gamedb(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    result: dict = {"total_results": None, "games": []}
    m = re.search(r"Results:\s*\(([\d,]+)\)", html)
    if m:
        result["total_results"] = int(m.group(1).replace(",", ""))
    # header labels: the tr whose th list contains Pos and Game; the header row
    # also holds junk ths (pagination/alphabet) before Pos and after Release Date.
    keys: list[str | None] = []
    for tr in soup.find_all("tr"):
        ths = [clean(th.get_text()) for th in tr.find_all("th")]
        if "Pos" in ths and "Game" in ths:
            start = ths.index("Pos")
            end = ths.index("Release Date") + 1 if "Release Date" in ths else len(ths)
            for h in ths[start:end]:
                if h == "Pos":
                    keys.append("rank")
                elif h == "Game":
                    keys.append("title")
                else:
                    keys.append(_GAMEDB_KEY_MAP.get(h.lower()))
            break
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td", recursive=False)
        if not tds or not re.fullmatch(r"\d+", clean(tds[0].get_text())):
            continue
        link = tr.find("a", href=re.compile(r"/game/\d+/"))
        if not link:
            continue
        game: dict = {"title": clean(link.get_text()), "url": "", "game_id": 0, "rank": int(clean(tds[0].get_text()))}
        url = link.get("href", "")
        game["game_id"] = int(re.search(r"/game/(\d+)/", url).group(1))
        game["url"] = url if url.startswith("http") else BASE_URL + url
        boxart = tr.find("img", src=re.compile(r"boxart"))
        if boxart is not None:
            src = boxart.get("src", "")
            game["boxart"] = src if src.startswith("http") else BASE_URL + src
        console_img = tr.find("img", src=re.compile(r"/images/consoles/"))
        if console_img is not None:
            alt = clean(console_img.get("alt", ""))
            if alt and alt.lower() != "series":
                game["platform"] = alt
        # data cells start after the Console img cell; labels continue after Console
        console_td = console_img.find_parent("td") if console_img is not None else None
        title_td = link.find_parent("td") if link is not None else None
        try:
            start_idx = tds.index(console_td) + 1 if console_td in tds else (tds.index(title_td) + 1 if title_td in tds else 1)
        except ValueError:
            start_idx = 1
        data_cells = tds[start_idx:]
        data_keys = [k for k in keys[keys.index("platform") + 1 if "platform" in keys else 2:] if k not in ("rank", "title")]
        for td, key in zip(data_cells, data_keys):
            if key is None:
                continue
            val = clean(td.get_text())
            game[key] = val
            if key.endswith("_sales"):
                game[key + "_millions"] = parse_number_millions(val)
        result["games"].append(game)
    return result


_GAMEDB_KEY_MAP = {
    "console": "platform",
    "publisher": "publisher",
    "developer": "developer",
    "vgchartz score": "vgchartz_score",
    "critic score": "critic_score",
    "user score": "user_score",
    "total sales": "total_sales",
    "na sales": "na_sales",
    "pal sales": "pal_sales",
    "japan sales": "japan_sales",
    "other sales": "other_sales",
    "release date": "release_date",
    "last update": "last_update",
}


def _clean_chart_title(raw: str) -> tuple[str, str]:
    """Split link text like 'Red Dead Redemption 2 (PS4)Publisher, Genre'
    into ('Red Dead Redemption 2', 'PS4'). Whole-title links like
    'Super Smash Bros. (2018)' are left untouched."""
    text = clean(raw)
    m = re.match(r"^(.*?)\s*\(([A-Z][A-Z0-9]{0,5})\)\s*(.+)$", text)
    if m and "," in m.group(3):
        return clean(m.group(1)), m.group(2)
    return text, ""


def format_gamedb_games(data: dict, header: str) -> str:
    games = data["games"]
    lines = [header, ""]
    if data.get("total_results") is not None:
        lines.append(f"Total matches on VGChartz: {data['total_results']:,}")
        lines.append("")
    if not games:
        lines.append("No games found.")
        return "\n".join(lines)
    for g in games:
        sales_bits = [f"{k.replace('_sales','').replace('_',' ').title()}: {g[k]}" for k in ("total_sales", "na_sales", "pal_sales", "japan_sales", "other_sales") if g.get(k)]
        lines.append(f"{g.get('rank', '-')}. {g['title']} ({g.get('platform', '')})")
        if sales_bits:
            lines.append("   " + "  |  ".join(sales_bits))
        meta_bits = []
        if g.get("publisher"):
            meta_bits.append(f"Publisher: {g['publisher']}")
        if g.get("developer"):
            meta_bits.append(f"Developer: {g['developer']}")
        if g.get("release_date"):
            meta_bits.append(f"Released: {g['release_date']}")
        if meta_bits:
            lines.append("   " + "  |  ".join(meta_bits))
        score_bits = [f"{k.replace('_',' ').title()}: {g[k]}" for k in ("vgchartz_score", "critic_score", "user_score") if g.get(k) not in (None, "", "N/A")]
        if score_bits:
            lines.append("   Scores: " + "  |  ".join(score_bits))
        if g.get("url"):
            lines.append(f"   {g['url']}")
        lines.append("")
    return "\n".join(lines)


# ----- game detail page parsing ------------------------------------------------


def parse_game_page(html: str, url: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    title_tag = soup.find("title")
    title = clean(title_tag.get_text().split(" - Sales")[0]) if title_tag else ""
    info: dict = {"url": url, "title": title}

    # sales sidebar: <b>0.21m</b><br /><b>Japan</b> pairs (regions + Total may sit in separate tables)
    sales: dict = {}
    pair_re = re.compile(r"<b>([\d,.]+\s*m)</b>\s*<br\s*/?>\s*<b>([^<]+)</b>")
    KNOWN_REGIONS = {"Japan", "NA", "Europe", "Others", "Rest of World", "Total"}
    for value, region in pair_re.findall(html):
        region = clean(region)
        if region not in KNOWN_REGIONS:
            continue
        sales["total" if region == "Total" else region] = clean(value)
    if sales:
        info["sales"] = sales

    text = soup.get_text(" ")
    flat = clean(re.sub(r"\s+", " ", text))

    # info block anchors
    def anchor_value(label: str, next_labels: list[str]) -> str:
        m = re.search(label + r"\s*(.*?)(?=" + "|".join(next_labels) + r"|$)", flat)
        return clean(m.group(1)) if m else ""

    info["developer"] = anchor_value(r"\bDeveloper\b", [r"\bGenre\b", r"\bOther Versions\b", r"\bRelease Dates\b"])
    info["genre"] = anchor_value(r"\bGenre\b", [r"\bOther Versions\b", r"\bRelease Dates\b", r"\bMedia Type\b"])
    info["other_versions"] = anchor_value(r"\bOther Versions\b", [r"\bRelease Dates\b", r"\bMedia Type\b", r"\bRating\b"])
    m_rel = re.search(r"Release Dates?\s*([\d/]+)", flat)
    if m_rel:
        info["release_date"] = m_rel.group(1)
    m_media = re.search(r"Media Type\s*([A-Za-z ]+?)(?=\bRating\b|\bNintendo\b|\bSony\b|\bMicrosoft\b|\bPC\b|$)", flat)
    if m_media:
        info["media_type"] = clean(m_media.group(1))
    m_rating = re.search(r"\bRating\s*([A-Z0-9]{1,6}\b(?:\s*\(\s*[^)]{1,40}\))?)", flat)
    if m_rating:
        info["rating"] = clean(m_rating.group(1))
    m_vgc = re.search(r"VGChartz Score\s*([\d.]+)", flat)
    if m_vgc:
        info["vgchartz_score"] = m_vgc.group(1)
    m_users = re.search(r"User Score\s*:?\s*([\d.]+)", flat, re.I)
    if m_users:
        info["user_score"] = m_users.group(1)
    # summary (anchor is an <h1>Summary</h1>; text follows in the next block)
    summary_el = None
    for tag in soup.find_all(["h1", "h2", "h3", "a", "div"]):
        if tag.get_text(strip=True) == "Summary":
            summary_el = tag
            break
    if summary_el is not None:
        nxt = summary_el.find_next(["p", "div"])
        if nxt is not None:
            info["summary"] = clean(nxt.get_text())[:1200]
    # alternative names
    alt = soup.find(string=re.compile(r"Alternative Names"))
    if alt is not None:
        block = clean(alt.parent.find_next("div").get_text()) if alt.parent and alt.parent.find_next("div") else ""
        if block:
            info["alternative_names"] = block
    # publisher/developer links
    company = soup.find("a", href=re.compile(r"/compan(?:y|ies)/\d+/"))
    if company and not info.get("publisher"):
        info["publisher"] = clean(company.get_text())
    return info


def format_game_sales(info: dict) -> str:
    lines = [f"# {info['title']}", f"URL: {info['url']}", ""]
    sales = info.get("sales", {})
    if sales:
        lines.append("## Sales (units sold, VGChartz estimates)")
        for region in ("total", "NA", "Europe", "Japan", "Others"):
            if region in sales:
                lines.append(f"- {region}: {sales[region]}")
        lines.append("")
    if info.get("developer"):
        lines.append(f"Developer: {info['developer']}")
    if info.get("genre"):
        lines.append(f"Genre: {info['genre']}")
    if info.get("release_date"):
        lines.append(f"Release date: {info['release_date']}")
    if info.get("publisher"):
        lines.append(f"Publisher: {info['publisher']}")
    for k in ("vgchartz_score", "user_score"):
        if info.get(k):
            lines.append(f"{k.replace('_', ' ').title()}: {info[k]}")
    return "\n".join(lines)


def format_game_details(info: dict) -> str:
    lines = [f"# {info['title']}", f"URL: {info['url']}", ""]
    fields = [
        ("Developer", "developer"),
        ("Genre", "genre"),
        ("Publisher", "publisher"),
        ("Release date", "release_date"),
        ("Media type", "media_type"),
        ("Rating", "rating"),
        ("Other versions", "other_versions"),
        ("VGChartz score", "vgchartz_score"),
        ("User score", "user_score"),
    ]
    for label, key in fields:
        if info.get(key):
            lines.append(f"{label}: {info[key]}")
    if info.get("alternative_names"):
        lines.append(f"Alternative names: {info['alternative_names']}")
    if info.get("summary"):
        lines.append("")
        lines.append("## Summary")
        lines.append(info["summary"])
    sales = info.get("sales", {})
    if sales:
        lines.append("")
        lines.append("## Sales")
        for region in ("total", "NA", "Europe", "Japan", "Others"):
            if region in sales:
                lines.append(f"- {region}: {sales[region]}")
    return "\n".join(lines)


# ----- yearly / preorders parsing ----------------------------------------------


def parse_yearly_chart(html: str) -> dict:
    m = re.search(r"<title>([^<]+)</title>", html)
    out = {"title": clean(m.group(1)) if m else "Yearly chart", "rows": []}
    soup = BeautifulSoup(html, "html.parser")
    target = None
    for table in soup.find_all("table"):
        if table.find("a", href=re.compile(r"/game/\d+/")):
            target = table
            break
    if target is None:
        return out
    for tr in target.find_all("tr"):
        tds = tr.find_all("td", recursive=False)
        cells = [clean(td.get_text()) for td in tds]
        if not cells or not re.fullmatch(r"\d+", cells[0]):
            continue
        link = tr.find("a", href=re.compile(r"/game/\d+/"))
        if not link:
            continue
        # cells shift (boxart/tooltip tds) — take title from the link, platform
        # from the console icon, sales from the last comma-numbered cell.
        title, plat_code = _clean_chart_title(link.get_text())
        platform = plat_code
        console_img = tr.find("img", src=re.compile(r"/images/consoles/"))
        if console_img is not None:
            alt = clean(console_img.get("alt", ""))
            if alt and alt.lower() != "series":
                platform = alt
        if not platform:
            for cell in cells[1:]:
                m2 = re.search(r"\(([A-Z][A-Z0-9]{1,5})\)", cell)
                if m2:
                    platform = m2.group(1)
                    break
        # legacy layout: platform code as its own plain td right after the rank
        if not platform and len(cells) >= 3 and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{1,5}", cells[1]):
            platform = cells[1]
        sales = ""
        for cell in reversed(cells):
            if re.fullmatch(r"\d{1,3}(,\d{3})+", cell):
                sales = cell
                break
        row = {
            "rank": int(cells[0]),
            "platform": platform,
            "title": title,
            "url": link.get("href", "") if link else "",
            "sales": sales,
        }
        row["sales_millions"] = parse_number_millions(sales)
        out["rows"].append(row)
    return out


def parse_preorders(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for table in soup.find_all("table"):
        for tr in table.find_all("tr"):
            tds = tr.find_all("td", recursive=False)
            cells = [clean(td.get_text()) for td in tds]
            if len(cells) < 4 or not re.fullmatch(r"\d+", cells[0]):
                continue
            link = tr.find("a", href=re.compile(r"/game/\d+/"))
            if not link:
                continue
            title, plat_code = _clean_chart_title(link.get_text())
            platform = plat_code
            console_img = tr.find("img", src=re.compile(r"/images/consoles/"))
            if console_img is not None:
                alt = clean(console_img.get("alt", ""))
                if alt and alt.lower() != "series":
                    platform = alt
            value = ""
            for cell in reversed(cells):
                if re.fullmatch(r"\d{1,3}(,\d{3})+", cell):
                    value = cell
                    break
            rows.append({
                "rank": int(cells[0]),
                "platform": platform,
                "title": title,
                "url": link.get("href", ""),
                "value": value,
            })
    return rows


def parse_select_options(html: str, name: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    sel = soup.find("select", attrs={"name": name})
    if sel is None:
        return []
    opts = [clean(o.get_text()) for o in sel.find_all("option")]
    return [o for o in opts if o and o != "-"]


# ----- tool definitions --------------------------------------------------------


LIST_TOOLS_SPEC = [
    ("search_games", "Search the VGChartz game database (75k+ games with sales data).",
     {
         "keyword": {"type": "string", "description": "Search term, e.g. 'mario'. Empty = all games.", "default": ""},
         "platform": {"type": "string", "description": "Console filter, e.g. 'Nintendo Switch' (see get_platform_list).", "default": ""},
         "genre": {"type": "string", "description": "Genre filter, e.g. 'Racing' (see get_genre_list).", "default": ""},
         "publisher": {"type": "string", "description": "Publisher filter, e.g. 'Nintendo'.", "default": ""},
         "developer": {"type": "string", "description": "Developer filter.", "default": ""},
         "region": {"type": "string", "description": "Sales region: All (default), America, Japan, PAL.", "default": "All"},
         "order": {"type": "string", "description": "Sort: Sales (default), VGChartzScore, CriticScore, UserScore, Year.", "default": "Sales"},
         "results": {"type": "number", "description": "Results per page: 10, 25, 50, 100 or 200 (default 25).", "default": 25},
         "page": {"type": "number", "description": "Page number (default 1).", "default": 1},
     }),
    ("get_top_selling_games", "Best-selling games of all time, ranked by VGChartz lifetime sales.",
     {
         "results": {"type": "number", "description": "Results per page: 10, 25, 50, 100 or 200 (default 25).", "default": 25},
         "page": {"type": "number", "description": "Page number (default 1).", "default": 1},
     }),
    ("get_games_by_publisher", "All games published by a given publisher, sorted by sales.",
     {
         "publisher": {"type": "string", "description": "Publisher name, e.g. 'Nintendo'.", "required": True},
         "results": {"type": "number", "description": "Results per page (default 25).", "default": 25},
         "page": {"type": "number", "description": "Page number (default 1).", "default": 1},
     }),
    ("get_games_by_platform", "Best-selling games for one console, sorted by sales.",
     {
         "platform": {"type": "string", "description": "Console name, e.g. 'Nintendo Switch' (see get_platform_list).", "required": True},
         "results": {"type": "number", "description": "Results per page (default 25).", "default": 25},
         "page": {"type": "number", "description": "Page number (default 1).", "default": 1},
     }),
    ("get_game_sales", "Sales breakdown (total, NA, PAL, Japan, rest of world) for one game.",
     {
         "game": {"type": "string", "description": "VGChartz game URL or numeric game id.", "required": True},
     }),
    ("get_game_details", "Full game profile: developer, genre, publisher, release date, ratings, summary and sales.",
     {
         "game": {"type": "string", "description": "VGChartz game URL or numeric game id.", "required": True},
     }),
    ("compare_games", "Compare sales breakdowns for 2+ games side by side.",
     {
         "games": {"type": "array", "items": {"type": "string"}, "description": "List of VGChartz game URLs or numeric ids (2+).", "required": True},
     }),
    ("get_weekly_chart", "Top sellers for a specific week (defaults to the latest weekly chart).",
     {
         "week_id": {"type": "number", "description": "VGChartz weekly id (from list_weekly_charts). Omit for the latest week.", "default": None},
         "region": {"type": "string", "description": "Global (default), USA, Europe, UK, Germany, France, Japan.", "default": "Global"},
     }),
    ("list_weekly_charts", "Index of weekly charts: dates, week ids and region links.",
     {
         "limit": {"type": "number", "description": "How many weeks to list (default 20, newest first).", "default": 20},
     }),
    ("get_yearly_chart", "Best sellers for one calendar year.",
     {
         "year": {"type": "number", "description": "Year, e.g. 2018. Omit for the latest available year.", "default": None},
         "region": {"type": "string", "description": "Global, USA, Europe, UK, Germany, France, Japan (default Global).", "default": "Global"},
     }),
    ("get_hardware_totals", "Lifetime hardware (console) unit sales by platform and region.",
     {}),
    ("get_software_totals", "Lifetime software (game) unit sales by platform and region.",
     {}),
    ("get_preorders", "Current USA pre-order chart.",
     {}),
    ("get_platform_list", "All console/platform names usable as the 'platform' filter.",
     {}),
    ("get_genre_list", "All genre names usable as the 'genre' filter.",
     {}),
]


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(name=name, description=description, inputSchema={"type": "object", "properties": props})
        for name, description, props in LIST_TOOLS_SPEC
    ]


def _to_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


PLATFORM_CODES = {
    "switch 2": "NS2", "nintendo switch 2": "NS2", "switch": "NS", "nintendo switch": "NS",
    "ps5": "PS5", "playstation 5": "PS5", "ps4": "PS4", "playstation 4": "PS4",
    "xbox series": "XS", "xbox series x": "XS", "xbox series s": "XS",
    "xbox one": "XOne", "wii u": "WiiU", "wii": "Wii", "3ds": "3DS", "ps vita": "PSV",
    "psvita": "PSV", "vita": "PSV", "ps3": "PS3", "playstation 3": "PS3",
    "xbox 360": "X360", "pc": "PC", "ds": "DS", "nintendo ds": "DS", "psp": "PSP",
    "ps2": "PS2", "playstation 2": "PS2", "gamecube": "GCN", "game boy advance": "GBA",
    "dreamcast": "DC", "n64": "N64", "nintendo 64": "N64", "snes": "SNES", "nes": "NES",
    "genesis": "GEN", "sega genesis": "GEN", "saturn": "SAT", "xbox": "XB", "xbox original": "XB",
}


def _platform_code(value: str) -> str:
    """Map a friendly platform name to VGChartz's console code; pass codes through."""
    v = value.strip()
    if not v:
        return ""
    low = v.lower()
    if low in PLATFORM_CODES:
        return PLATFORM_CODES[low]
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,4}", v) and v.upper() in {"NS", "NS2", "PS", "PS2", "PS3", "PS4", "PS5", "XS", "X360", "XB", "XOne", "Wii", "WiiU", "3DS", "DS", "PSP", "PSV", "PC", "GCN", "GBA", "DC", "N64", "SNES", "NES", "GEN", "SAT"}:
        return v.upper()
    return v


def _gamedb_params(arguments: dict, results: int, page: int, **overrides) -> dict:
    """Base gamedb query params: user filters + the show-* flags the form needs."""
    params = {"keyword": arguments.get("keyword", "") or "", "region": arguments.get("region", "All") or "All",
              "order": arguments.get("order", "Sales") or "Sales", "results": results, "ownership": "Both"}
    if arguments.get("platform"):
        params["console"] = _platform_code(str(arguments["platform"]))
    if arguments.get("genre"):
        params["genre"] = str(arguments["genre"])
    if arguments.get("publisher"):
        params["publisher"] = str(arguments["publisher"])
    if arguments.get("developer"):
        params["developer"] = str(arguments["developer"])
    params.update(GAMEDB_SHOW_FLAGS)
    params.update(overrides)
    if page > 1:
        params["page"] = page
    return params


async def call_tool_implementation(name: str, arguments: dict) -> str:
    page = _to_int(arguments.get("page"), 1)
    results = _to_int(arguments.get("results"), 25)
    if results not in (10, 25, 50, 100, 200):
        results = 25

    if name == "search_games":
        params = _gamedb_params(arguments, results, page)
        data = parse_gamedb(await fetch_html("/gamedb/", params))
        return format_gamedb_games(data, f"## VGChartz search (page {page}, {len(data['games'])} shown)")

    if name == "get_top_selling_games":
        params = _gamedb_params(arguments, results, page, order="Sales")
        data = parse_gamedb(await fetch_html("/gamedb/", params))
        return format_gamedb_games(data, f"## Best-selling games of all time (page {page}, {len(data['games'])} shown)")

    if name == "get_games_by_publisher":
        publisher = (arguments.get("publisher") or "").strip()
        if not publisher:
            return "Error: publisher is required."
        params = _gamedb_params(arguments, results, page, publisher=publisher)
        data = parse_gamedb(await fetch_html("/gamedb/", params))
        return format_gamedb_games(data, f"## Games by publisher '{publisher}' (page {page}, {len(data['games'])} shown)")

    if name == "get_games_by_platform":
        platform = (arguments.get("platform") or "").strip()
        if not platform:
            return "Error: platform is required."
        params = _gamedb_params(arguments, results, page, console=_platform_code(platform))
        data = parse_gamedb(await fetch_html("/gamedb/", params))
        return format_gamedb_games(data, f"## Best sellers on '{platform}' (page {page}, {len(data['games'])} shown)")

    if name == "get_game_sales":
        url = normalize_game_ref(arguments.get("game", ""))
        info = parse_game_page(await fetch_html(url), BASE_URL + url)
        return format_game_sales(info)

    if name == "get_game_details":
        url = normalize_game_ref(arguments.get("game", ""))
        info = parse_game_page(await fetch_html(url), BASE_URL + url)
        return format_game_details(info)

    if name == "compare_games":
        refs = arguments.get("games") or []
        if len(refs) < 2:
            return "Error: pass at least 2 game URLs or ids."
        rows = []
        for ref in refs[:8]:
            url = normalize_game_ref(str(ref))
            info = parse_game_page(await fetch_html(url), BASE_URL + url)
            sales = info.get("sales", {})
            rows.append({
                "title": info["title"],
                "total": sales.get("total", "N/A"),
                "NA": sales.get("NA", "N/A"),
                "Europe": sales.get("Europe", "N/A"),
                "Japan": sales.get("Japan", "N/A"),
                "Others": sales.get("Others", "N/A"),
            })
        lines = ["## Sales comparison", ""]
        headers = ["Game", "Total", "NA", "Europe", "Japan", "Others"]
        lines.append(" | ".join(headers))
        lines.append("|".join(["---"] * len(headers)))
        for r in rows:
            lines.append(" | ".join([r["title"], r["total"], r["NA"], r["Europe"], r["Japan"], r["Others"]]))
        return "\n".join(lines)

    if name == "get_weekly_chart":
        region = arguments.get("region", "Global") or "Global"
        week_id = arguments.get("week_id")
        if week_id is None:
            index = parse_chart_index(await fetch_html("/weekly/"), r"/weekly/(\d+)/([A-Za-z]+)/")
            ids = [int(v) for row in index for v in row["regions"].values() if str(v).isdigit()]
            if not ids:
                return "Error: could not find any weekly chart ids on the index page."
            week_id = max(ids)
        html = await fetch_html(f"/weekly/{int(week_id)}/{region}/")
        entries = parse_chart_entries(html)
        return format_chart(entries, f"## Weekly chart — week {week_id}, {region} ({len(entries)} entries)")

    if name == "list_weekly_charts":
        limit = _to_int(arguments.get("limit"), 20)
        rows = parse_chart_index(await fetch_html("/weekly/"), r"/weekly/(\d+)/([A-Za-z]+)/")
        rows.sort(key=lambda r: max((int(v) for v in r["regions"].values() if str(v).isdigit()), default=0), reverse=True)
        lines = [f"## Weekly chart index (newest {limit} of {len(rows)})", ""]
        for row in rows[:limit]:
            ids = {k: v for k, v in row["regions"].items() if str(v).isdigit()}
            lines.append(f"- {row['date']}: " + ", ".join(f"{k} (id {v})" for k, v in list(ids.items())[:4]) + ("..." if len(ids) > 4 else ""))
        return "\n".join(lines)

    if name == "get_yearly_chart":
        region = arguments.get("region", "Global") or "Global"
        year = arguments.get("year")
        if year is None:
            index = parse_chart_index(await fetch_html("/yearly/"), r"/yearly/(\d+)/([A-Za-z]+)/")
            years = [int(v) for row in index for v in row["regions"].values() if str(v).isdigit()]
            if not years:
                return "Error: could not find any yearly chart ids on the index page."
            year = max(years)
        data = parse_yearly_chart(await fetch_html(f"/yearly/{int(year)}/{region}/"))
        lines = [f"## {region} best sellers, {year} ({len(data['rows'])} shown)", ""]
        for r in data["rows"]:
            lines.append(f"{r['rank']}. {r['title']} ({r['platform']}) — {r['sales']}")
        return "\n".join(lines)

    if name == "get_hardware_totals":
        data = parse_totals_table(await fetch_html("/charts/platform_totals/Hardware.php/"), "Lifetime hardware sales by platform")
        return format_totals(data)

    if name == "get_software_totals":
        data = parse_totals_table(await fetch_html("/charts/platform_totals/Software.php/"), "Lifetime software sales by platform")
        return format_totals(data)

    if name == "get_preorders":
        rows = parse_preorders(await fetch_html("/preorders/"))
        lines = [f"## USA pre-order chart ({len(rows)} shown)", ""]
        for r in rows:
            lines.append(f"{r['rank']}. {r['title']} ({r['platform']}) — {r['value']}")
        return "\n".join(lines)

    if name == "get_platform_list":
        opts = parse_select_options(await fetch_html("/gamedb/"), "console")
        return "## Platform filter values\n\n" + "\n".join(f"- {o}" for o in opts)

    if name == "get_genre_list":
        opts = parse_select_options(await fetch_html("/gamedb/"), "genre")
        return "## Genre filter values\n\n" + "\n".join(f"- {o}" for o in opts)

    return f"Unknown tool: {name}"


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    try:
        text = await call_tool_implementation(name, arguments or {})
    except httpx.HTTPStatusError as e:
        text = f"HTTP error: {e.response.status_code} {e.response.reason_phrase}"
    except ValueError as e:
        text = f"Error: {e}"
    except Exception as e:
        text = f"Error: {type(e).__name__}: {e}"
    return [types.TextContent(type="text", text=text)]


async def _serve_stdio() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


def build_sse_app(message_path: str = "/messages/", sse_path: str = "/sse"):
    """Build a Starlette app that serves the MCP server over SSE."""
    from mcp.server.sse import SseServerTransport
    from starlette.applications import Starlette
    from starlette.routing import Mount, Route

    transport = SseServerTransport(message_path)

    async def handle_sse(request):
        async with transport.connect_sse(
            request.scope, request.receive, request._send
        ) as (read_stream, write_stream):
            await app.run(read_stream, write_stream, app.create_initialization_options())
        from starlette.responses import Response
        return Response()

    return Starlette(
        routes=[
            Route(sse_path, endpoint=handle_sse, methods=["GET"]),
            Mount(message_path, app=transport.handle_post_message),
        ]
    )


def build_streamable_http_app(mount_path: str = "/mcp", *, stateless: bool = False, json_response: bool = False):
    """Build a Starlette app that serves the MCP server over Streamable HTTP."""
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
    from starlette.applications import Starlette
    from starlette.routing import Mount

    manager = StreamableHTTPSessionManager(
        app=app, stateless=stateless, json_response=json_response
    )

    async def handle(scope, receive, send):
        await manager.handle_request(scope, receive, send)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        async with manager.run():
            yield

    return Starlette(routes=[Mount(mount_path, app=handle)], lifespan=lifespan)


def main() -> None:
    parser = argparse.ArgumentParser(prog="vgchartz-mcp", description=__doc__)
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="Transport to expose the MCP server on (default: stdio).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind for HTTP transports (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8000, help="Port to bind for HTTP transports (default: 8000).")
    parser.add_argument(
        "--mount-path",
        default=None,
        help="URL path to mount the HTTP transport on. Default: /sse for sse, /mcp for streamable-http.",
    )
    parser.add_argument(
        "--stateless",
        action="store_true",
        help="(streamable-http only) Run without per-session state — each request is independent.",
    )
    parser.add_argument(
        "--json-response",
        action="store_true",
        help="(streamable-http only) Return JSON responses instead of streaming SSE for non-streaming calls.",
    )
    args = parser.parse_args()

    if args.transport == "stdio":
        asyncio.run(_serve_stdio())
        return

    import uvicorn

    if args.transport == "sse":
        sse_path = args.mount_path or "/sse"
        starlette_app = build_sse_app(sse_path=sse_path)
    else:  # streamable-http
        mount_path = args.mount_path or "/mcp"
        starlette_app = build_streamable_http_app(
            mount_path=mount_path,
            stateless=args.stateless,
            json_response=args.json_response,
        )

    uvicorn.run(starlette_app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
