# -*- coding: utf-8 -*-
""" The wireframe preview: every reference book draws, the canvas size and the
main boxes come out where the JSON puts them, and the MCP tool returns a PNG. """
import asyncio
import copy
import io
import os
import shutil

from PIL import Image

from paw_mcp.paw_workbook import Workbook
from paw_mcp.preview import _color, render_png, render_tab
from tests.conftest import DESIGN_DIR, needs_package


def test_colour_tokens():
    assert _color("color9") == "#0f62fe"
    assert _color("fill-customColorD0E2FF") == "#D0E2FF"
    assert _color("#fff") == "#ffffff"
    assert _color("rgb(22, 22, 22)") == "#161616"
    assert _color("transparent") is None and _color(None) is None


@needs_package
def test_every_reference_tab_renders(package):
    for name in package.reference_names():
        wb = Workbook(copy.deepcopy(package.reference(name)))
        w, h = wb.page_size()
        for tab in wb.list_tabs():
            img = render_tab(wb, tab["index"], 0.25)
            assert img.size == (round(w * 0.25), round(h * 0.25))
            drawn = img.getextrema() != ((255, 255),) * 3
            assert drawn == (tab["widgets"] > 0)  # 'charts' tab 0 is empty in the package


@needs_package
def test_primary_button_is_drawn_in_blue_where_the_json_puts_it(package):
    from paw_mcp import design_rules as R
    wb = Workbook.new_book(package.reference("single-table"), "Preview test", ["Tab"])
    R.add_button(wb, package, 0, "Commit", x=1000, y=600, role="primary")
    img = Image.open(io.BytesIO(render_png(wb, 0, 1.0))).convert("RGB")
    assert img.getpixel((1004, 604)) == (15, 98, 254)  # Blue 60 fill inside the box
    assert img.getpixel((996, 596)) == (255, 255, 255)  # outside it: empty page


@needs_package
def test_preview_tool_returns_an_image_and_saves_it(tmp_path, monkeypatch):
    from paw_mcp import server as srv
    from paw_mcp.history import BookHistory
    monkeypatch.setattr(srv, "_history", BookHistory(folder=str(tmp_path / "hist"), remote="",
                                                     auto_publish=False))
    monkeypatch.setattr(srv, "_sessions", {})
    book = str(tmp_path / "cogs.json")
    shutil.copy(os.path.join(DESIGN_DIR, "examples", "4. COGS.txt"), book)
    asyncio.run(srv.mcp.call_tool("workbook_open_workbook", {"path": book}))
    out = str(tmp_path / "p.png")
    result = asyncio.run(srv.mcp.call_tool("workbook_preview", {"book": book, "save_to": out}))
    content = result[0] if isinstance(result, tuple) else result
    assert content[0].type == "image" and content[0].mimeType == "image/png"
    assert os.path.exists(out) and out in content[1].text
