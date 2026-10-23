import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import server  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text()


# ----- pure parser tests (no network) ------------------------------------------


def test_parse_number_millions():
    assert server.parse_number_millions("5.26m") == 5.26
    assert server.parse_number_millions("520.00m") == 520.0
    assert server.parse_number_millions("1,561.95") == 1561.95
    assert server.parse_number_millions("N/A") is None
    assert server.parse_number_millions("") is None


def test_normalize_game_ref():
    assert server.normalize_game_ref("https://www.vgchartz.com/game/140683/red-dead-redemption-2/") == "/game/140683/red-dead-redemption-2/"
    assert server.normalize_game_ref("140683") == "/game/140683/"
    assert server.normalize_game_ref(" https://www.vgchartz.com/game/123 ") == "/game/123/"
    with pytest.raises(ValueError):
        server.normalize_game_ref("not-a-game")


def test_parse_weekly_chart_fixture():
    entries = server.parse_chart_entries(load("weekly_chart.html"))
    assert len(entries) >= 3
    first = entries[0]
    assert first["rank"] == 1
    assert first["title"]
    assert first["game_id"] > 0
    assert first["url"].startswith("http")
    assert first["platform"]
    assert first["weekly_sales"]
    assert first["weekly_sales_millions"] is not None
    assert first["total_sales_millions"] is not None


def test_parse_weekly_index_fixture():
    rows = server.parse_chart_index(load("weekly_index.html"), r"/weekly/(\d+)/([A-Za-z]+)/")
    assert len(rows) >= 2
    row = rows[0]
    assert row["date"]
    assert "Global" in row["regions"]
    assert row["regions"]["Global"].isdigit()


def test_parse_gamedb_fixture():
    data = server.parse_gamedb(load("gamedb.html"))
    assert data["total_results"] == 67294
    assert len(data["games"]) >= 5
    g = data["games"][0]
    assert g["title"]
    assert g["game_id"] > 0
    assert g["url"].startswith("http")
    assert "total_sales" in g
    if g.get("publisher"):
        assert isinstance(g["publisher"], str)


def test_parse_totals_fixture():
    hw = server.parse_totals_table(load("totals_hw.html"), "hardware")
    assert hw["rows"], "hardware totals should parse rows"
    top = hw["rows"][0]
    assert top["pos"] == 1
    assert top["platform"]
    assert "global" in top
    sw = server.parse_totals_table(load("totals_sw.html"), "software")
    assert sw["rows"]


def test_parse_yearly_fixture():
    data = server.parse_yearly_chart(load("yearly.html"))
    assert len(data["rows"]) >= 3
    r = data["rows"][0]
    assert r["rank"] == 1
    assert r["title"]
    assert r["platform"]
    assert r["sales"]


def test_parse_preorders_fixture():
    rows = server.parse_preorders(load("preorders.html"))
    assert len(rows) >= 3
    r = rows[0]
    assert r["rank"] == 1
    assert r["title"]
    assert r["url"]


def test_parse_select_options_fixture():
    html = load("options.html")
    platforms = server.parse_select_options(html, "console")
    genres = server.parse_select_options(html, "genre")
    assert "Nintendo Switch" in platforms
    assert "Racing" in genres


def test_parse_game_page_fixture():
    info = server.parse_game_page(load("game_page.html"), "https://www.vgchartz.com/game/140683/red-dead-redemption-2/")
    assert info["title"]
    assert "Red Dead" in info["title"] or info["title"]
    assert "sales" in info
    sales = info["sales"]
    assert sales.get("NA")
    assert sales.get("total")
    assert info.get("developer")
    assert info.get("genre")
    assert info.get("release_date")


def test_format_helpers():
    info = server.parse_game_page(load("game_page.html"), "https://www.vgchartz.com/game/140683/red-dead-redemption-2/")
    text = server.format_game_sales(info)
    assert info["title"] in text
    text2 = server.format_game_details(info)
    assert "Developer" in text2 or "developer" in text2


# ----- tool schema sanity -------------------------------------------------------


@pytest.mark.asyncio
async def test_list_tools_exposes_all_tools():
    tools = await server.list_tools()
    names = {t.name for t in tools}
    assert names == {
        "search_games",
        "get_top_selling_games",
        "get_games_by_publisher",
        "get_games_by_platform",
        "get_game_sales",
        "get_game_details",
        "compare_games",
        "get_weekly_chart",
        "list_weekly_charts",
        "get_yearly_chart",
        "get_hardware_totals",
        "get_software_totals",
        "get_preorders",
        "get_platform_list",
        "get_genre_list",
    }
    for t in tools:
        assert t.inputSchema.get("type") == "object"


# ----- HTTP transports (smoke tests) ------------------------------------------


def test_build_sse_app_routes():
    app_ = server.build_sse_app(sse_path="/sse", message_path="/messages/")
    paths = {getattr(r, "path", None) for r in app_.routes}
    assert "/sse" in paths
    assert any(getattr(r, "path", "").startswith("/messages") for r in app_.routes)


def test_build_streamable_http_app_routes():
    app_ = server.build_streamable_http_app(mount_path="/mcp")
    paths = [getattr(r, "path", None) for r in app_.routes]
    assert any(p == "/mcp" for p in paths)


def test_main_dispatches_stdio_by_default(monkeypatch):
    called = {}

    def fake_run(coro):
        called["ran"] = True
        coro.close()

    monkeypatch.setattr(server.asyncio, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["vgchartz-mcp"])
    server.main()
    assert called["ran"]
