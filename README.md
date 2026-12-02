# PAW MCP server

An MCP server for IBM Planning Analytics Workspace: PAW content and security through
[PAWPy](https://github.com/paw-cw/pawpy), and restyling PAW books to the PAW design package
with versioned, rule-checked edits.

## Install

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
```

Copy `.env.example` to `.env` and fill it in: `PAW_BASE_URL`, `PAW_ACCESS_TOKEN` (an OAuth
access token, valid about an hour; restart the server with a new one), `PAW_DESIGN_DIR`
(the design package folder), and optionally `PAW_BOOK_HISTORY_REMOTE` (a private GitHub repo
for the book history).

## Connect an MCP client

```json
{
  "mcpServers": {
    "paw": {
      "command": "path/to/paw/.venv/Scripts/python.exe",
      "args": ["-m", "paw_mcp.server"],
      "env": {
        "PYTHONPATH": "path/to/paw",
        "PAW_BASE_URL": "https://<PawHost>",
        "PAW_ACCESS_TOKEN": "<access token>",
        "PAW_DESIGN_DIR": "path/to/PAW package"
      }
    }
  }
}
```

Then use the `restyle_book` prompt, or read `paw-design://instructions`.

## Safety

- Books are only changed in memory until `workbook_push(book, target)`, and `target` must be
  `copy` or `original`.
- `design_check` blocks a push if queries, data, links or ids changed, or if the book breaks
  the design package's page rules.
- Every edit is a version in `book-history/` (a git repo). It holds book JSON, including
  query details: keep any remote private.
- Tools marked `DESTRUCTIVE` change real PAW content with no dry-run.

## Tests

```bash
.venv\Scripts\python -m pytest tests -q
```

Tests that need the design package skip unless `PAW_DESIGN_DIR` is set.
