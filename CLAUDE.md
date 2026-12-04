# PAW MCP server

## What this is

An MCP server for IBM Planning Analytics Workspace (PAW), private and not published. It
combines three things:

- **PAWPy** (`paw-cw/pawpy`, installed from GitHub at a tag): the PAW REST API - assets,
  users and groups, book content.
- **`paw_mcp/paw_workbook.py`**: safe, targeted edits to a book's JSON (move, resize, text,
  colour, shapes, icons, groups) that never decode or rewrite `queryState`.
- **The PAW design package** (rules, JSON guide, icons, prompts, reference books), read at
  run time from the folder in `PAW_DESIGN_DIR` (today `C:\PyProjects\hakan\PAW package`).
  The package belongs to its own authors and is written for a claude.ai Project; never
  edit it from here, and never copy it into this repo.

The goal: restyle PAW books to the design package without copy/paste. Claude pulls a book
from PAW, edits it with tools, `design_check` holds it to the package's rules, every stage
is versioned, and the consultant chooses whether to push to the original or to a copy.

## Layout

```
paw_mcp/
  server.py          # FastMCP app: tools, resources (paw-design://...), prompts.
                     # Run: python -m paw_mcp.server (stdio)
  connection.py      # PAW_BASE_URL + PAW_ACCESS_TOKEN from env / repo-root .env
  paw_workbook.py    # Workbook: read and edit book JSON; groups, text widgets,
                     # % and px, fresh ids in the package's 'model<16hex>_00000000' form
  protect.py         # snapshot/compare of what must never change (queries, data,
                     # links, ids, reading order)
  design_package.py  # the design package: docs, reference books, icons, prompts
  design_rules.py    # check() = json-guide §12 + self-check; mechanical operations:
                     # convert_to_px, fix_page_settings, fix_palette, restyle_selectors,
                     # restyle_grids, change_width, apply_header_stack (logo_ref reuses
                     # the book's own logo); Workbook.replace_widget rebuilds a widget
                     # from a reference component keeping its ID, box, text and actions
  history.py         # book versions in a local git repo; optional GitHub remote
  preview.py         # workbook_preview: a wireframe PNG of a tab (Pillow), saved to
                     # local/previews; grids, selectors, cells, charts as placeholders
tests/               # pytest; package tests skip without PAW_DESIGN_DIR
local/               # gitignored: client exports and one-off scripts, never published
book-history/        # gitignored: the version history repo (its own git repo)
```

## How a book flows through the server

1. `workbook_pull(asset_id)`: loads the book, takes the protected-data snapshot, saves
   version 1 (`book-history/<asset_id>/book.json`).
2. Edits through `workbook_*` and `design_*` tools. Each one saves a version (the
   `_versioned` wrapper in `server.py`). Claude never rewrites the whole JSON.
3. `design_check(book)`: errors block a push; warnings and the self-check go to the
   consultant.
4. `workbook_push(book, target)`: `target` is required, `'copy'` or `'original'`.
   A copy goes next to the original as '<name> - redesigned' (folder found by walking the
   asset's path; PAW gives no parent id).
5. `workbook_history` / `workbook_restore` go back to any stage;
   `workbook_publish_history` pushes the history to `PAW_BOOK_HISTORY_REMOTE`
   (auto after every commit if `PAW_BOOK_HISTORY_AUTO_PUBLISH=true`).

## Rules that are code here (don't loosen without the package changing)

- Never edit queries, data, links or ids: `protect.py` hashes every `queryState`, `cube`,
  `server`, `dimensions`, `members`, `mdx`, `data`, `slotmapping`,
  `mdvConditionalFormatDefinitions` and `navigationProperty` at pull time
  (display state `uiState.cellSizeInfo`/`scrollInfo` and `genericProperties` excluded).
  A change is a `design_check` error. New widgets copied whole from a reference book may
  bring their own query (that is allowed; changing one is not).
- `workbook_fix_nav_labels` exists in `paw_workbook.py` but is deliberately not an MCP
  tool: it edits `navigationProperty`, which the package forbids.
- Reading order is checked on final positions, excluding buttons, groups and the header
  area (the rules lay those out).

## Findings (verified against the package's books)

- Text widgets keep their HTML under `content.translationTable.Default`; buttons and
  shapes keep it as a plain string. `_content_html`/`_set_content_html` handle both.
- The example books (client-style) are 1280 x 720, positioned in %, with
  `layoutPositioning: relative`, Fit page on and tab colours. The reference books are
  1440 x 1440, px, absolute.
- No reference book contains a Home link group; `apply_header_stack` builds one from a
  reference button (navigation off, a UI pass), as json-guide §3 says.
- Verified live on PAaaS (2026-12-02, book `shared/PAW Connector/Test`): the content
  API returns a book in the same shape as a Ctrl+Q+/ export (same nesting and layout
  keys, % positions, relative positioning), plus an `@odata.context` key that
  `workbook_pull` strips, as it is response metadata, not book content. Pull → convert →
  page settings → header stack → `design_check` (4 errors → 0) → push to a copy worked:
  the copy in PAW equals the pushed book, the original was untouched, no protected data
  changed, and restoring the pulled version and pushing it gave a copy identical to the
  original. The two test copies made then were deleted afterwards.
- Sessions live in memory per server process; `workbook_restore` rebuilds a session from
  the history (meta.json + the latest pull as the baseline) after a restart.
- A tool that changes nothing adds no version; a push is always recorded.
- Grid styling (header colours, row height, `genericProperties`, `uiState`) was not in the
  book JSON of the PAaaS books or the reference grid: it lives in the encoded query, so
  `restyle_grids` only sets fill/border and lists the rest as UI passes.
- Tabs (`Workbook.add_tab`, tool `workbook_add_tab`): a copy of a tab of the book or a
  reference book, or an empty tab, with fresh ids for the tab, page, template indicator and
  every widget. Sync in the package's books is per tab (`sync.scope: "sheet"`, groups and
  mappings empty): a tab's selector state is `sync.values["sheet_<tabId>"]`, copied for a
  same-book copy. Verified live (2026-12-03): PAW stored and opened a book with a copied
  and an empty tab ('Test1 - tabs check').
- Buttons (`design_add_button`, `design_layout_title_row`): primary/tertiary/danger
  from the Buttons book's Danger tab, laid out by §8 on the title row (danger with its
  trash-can icon drawn under it and the 2 x 32 divider). Links in the shape PAW 3210
  writes: `tabThisbook` (`thisBookTab` label/value) and `tabOtherBook` (bookId, tabId,
  tabName, bookName, path, passContext, refreshTarget; read from PAW by asset id), plus
  onSuccess/onFailure/loading/info. A PAW export after picking a target also carried
  `errorMessage` and `info[].assetError` left from before the pick; new links leave them
  out. Verified live (2026-12-03): both link kinds open correctly ('Test1 - button
  check').
- Layout patterns (`design_layout`): single, stacked, split, summary-detail (§12) and quad
  (2 x 2 half-width, a closest call). Per block: grid, table title (rebuilt from the
  reference, ID kept; or new from the grid's own name, never invented), selectors, buttons;
  §3 spacing (title, +56 selectors, +56 grid, rule +7, next title +25); grids 512 or
  `rows`, shrunk equally to 313 to fit. Tests scramble each layout reference book and
  check it is rebuilt exactly. Live (2026-12-03): the Test1 redesign in 12 tool calls
  instead of ~45, same boxes as the hand-built one ('Test1 - layout check').
- New books (2026-12-04, 'Headcount Planning' in shared/PAW Connector): `workbook_new_book`
  (empty book from a reference's page settings, local file session), `workbook_rename_tab`,
  `workbook_set_name` ('Connect data: ...'), `design_add_kpi_card` (5 widgets from the
  Charts book KPI tab), `design_add_intro_band` (instructions), `design_add_status`,
  `design_add_nav_row` (a deliberate exception the user asked for: the package navigates
  from the PAW application panel), `design_set_launcher_tile` (title, description, icon
  in the tile shape's SVG, link), `workbook_set_link` (only for widgets added in the
  session: existing links stay protected), `workbook_add_tab(first=True)`, and
  `workbook_push(target='original', original_id=...)` for a local book pushed before.
  Some icon entries in PAW-icons.md carry a usage line before the SVG.
- Preview (`workbook_preview`, 2026-12-04): draws a tab from the session JSON, so a design
  can be agreed before a push. Icons in the books use `viewBox="0 0 32 32"` (Carbon) and
  boxes of 16-20 px; the preview draws any shape of 40 px or less with a path as an icon
  ring. Checked on every reference tab, Headcount Planning and a pulled % book. The tool
  needs `structured_output=False`, or FastMCP v1 fails to serialize the image.
- Process buttons: deferred by the user (2026-12-03). Known shape from a PAW 3210 export:
  `runProcessProperty` = `isRunProcessToggled`, `selectedDatabase` (TM1 db),
  `selectedProcess`, `savedRowsStates` (one entry per parameter: Name, Prompt, Type,
  Value, defaultValue, PromptUser, `controlType` {id, label} - seen: List
  (`ControlDetailListInput`), Boolean, Calendar, Member list (`ML_*` fields), Set list
  (`SL_*` fields, set in `selectedMember`)), `refreshChecked`, upload settings
  (`uploadType`/`uploadRoot`/`uploadPath`), `secondClickSelected`, and toast messages
  `onSuccess`/`onWarning`/`onFailure`/`onQuitProcess`/`onShowProcessRunning`.
  Plan when resumed: read parameters from TM1 through PAW's TM1 route; first fixed values,
  text, List, Boolean, Calendar. Open question: the default `controlType` id of an
  unchanged (text) parameter.
- Some widgets nest inner nodes under their own `items` (a selector's `tm1mdvSyncTile`),
  not only groups. `_descendants` walks all of them, so copies get fresh inner ids too.
- First real restyle (Test1, 2026-12-02): 4 grids in 2 rows of 2 (no package pattern
  fits; closest call: half-width 672 grids, table titles, per-grid tertiary buttons on the
  title row). Pushed to the copy 'Test1 - redesigned'; the original is unchanged.

## Working conventions

- Keep the design package the source of truth: prompts and instructions are read from it
  at run time (`design_package.py`), with only `TOOL_FLOW` added on top.
- Destructive tools carry a `DESTRUCTIVE:` prefix in their docstring (the tool
  description a client sees). Keep that for any new one.
- `mcp` is pinned `<2` (v1 FastMCP API). PAWPy is pinned to a tag in `requirements.txt`;
  bump the tag deliberately.
- Run tests: `.venv\Scripts\python -m pytest tests -q`.
