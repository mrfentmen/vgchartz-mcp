# vgchartz-mcp

MCP server that exposes [VGChartz](https://www.vgchartz.com) — weekly sales charts, lifetime game/platform sales, yearly best sellers and the USA pre-order chart — to any MCP client (Claude Desktop, Claude Code, Cursor, etc.).

No API key required. VGChartz publishes its charts as public HTML pages; this server parses them politely (browser UA, one request per tool call).

## Tools (15)

| Tool | What it gives you |
|---|---|
| `search_games` | Search the 75k+ game database: keyword, platform, genre, publisher, developer, region, sort, pagination |
| `get_top_selling_games` | All-time best sellers ranked by lifetime sales |
| `get_games_by_publisher` | Every game from one publisher, sorted by sales |
| `get_games_by_platform` | Best sellers on one console |
| `get_game_sales` | One game's breakdown: total, NA, PAL, Japan, rest of world |
| `get_game_details` | Full profile: developer, genre, publisher, release date, ratings, summary, sales |
| `compare_games` | Sales side-by-side for 2+ games (markdown table) |
| `get_weekly_chart` | Top sellers for a week (latest by default, or by week id) in 7 regions |
| `list_weekly_charts` | Index of weekly charts with dates, ids and regions |
| `get_yearly_chart` | Best sellers for one calendar year |
| `get_hardware_totals` | Lifetime console unit sales per platform and region |
| `get_software_totals` | Lifetime game unit sales per platform |
| `get_preorders` | Current USA pre-order chart |
| `get_platform_list` | Platform names usable as the `platform` filter |
| `get_genre_list` | Genre names usable as the `genre` filter |

## Requirements

- Python 3.11+
- Internet access to www.vgchartz.com

## Install

```bash
git clone https://github.com/petrarka/vgchartz-mcp
cd vgchartz-mcp
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

## Transports

stdio (default, what MCP clients launch):

```bash
vgchartz-mcp                      # or: .venv/bin/python server.py
```

SSE and Streamable HTTP for remote/browser use:

```bash
vgchartz-mcp --transport sse --port 8000
vgchartz-mcp --transport streamable-http --port 8000 --stateless --json-response
```

## Configure your MCP client (stdio)

Claude Desktop / Claude Code `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "vgchartz": {
      "command": "/path/to/vgchartz-mcp/.venv/bin/python",
      "args": ["/path/to/vgchartz-mcp/server.py"]
    }
  }
}
```

Cursor / any stdio client — same shape, `command` + `args`.

## Example prompts

- "What are the best-selling games of all time?"
- "Compare Mario Kart 8 Deluxe and GTA V sales"
- "Show me last week's Japanese top 10"
- "How many Switch units has Nintendo shipped?"
- "Find racing games published by Polyphony Digital"

## Development

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
```

Parsers are tested against small snapshots of real VGChartz pages in `tests/fixtures/`.

## Notes & limitations

- VGChartz has no public API; this server parses public chart pages. If the markup changes, parsers may need updates (tests use real-page snapshots to catch that).
- Sales figures are VGChartz's estimates ("units shipped/sold"), not publisher-confirmed data.
- One HTTP request per tool call; be polite if you script bulk queries.

## License

MIT
