# -*- coding: utf-8 -*-
""" The MCP server in-process, through FastMCP's real list/call paths. No PAW
connection: only local-file sessions, so nothing reaches PAW. """
import asyncio
import json
import os
import shutil

import pytest

from tests.conftest import DESIGN_DIR, needs_package


@pytest.fixture
def server(tmp_path, monkeypatch):
    from paw_mcp import server as srv
    from paw_mcp.history import BookHistory
    monkeypatch.setattr(srv, "_history", BookHistory(folder=str(tmp_path / "hist"), remote="",
                                                     auto_publish=False))
    monkeypatch.setattr(srv, "_sessions", {})
    return srv


def call(srv, name, **kwargs):
    result = asyncio.run(srv.mcp.call_tool(name, kwargs))
    content = result[0] if isinstance(result, tuple) else result
    texts = [c.text for c in content]
    try:
        return json.loads(texts[0]) if len(texts) == 1 else [json.loads(t) for t in texts]
    except ValueError:
        return texts[0]


def test_tools_resources_and_prompts_are_registered(server):
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    for name in ("workbook_pull", "workbook_push", "design_check", "workbook_history",
                 "workbook_restore", "design_apply_header_stack", "workbook_insert_reference_widget"):
        assert name in names
    assert "workbook_fix_nav_labels" not in names  # editing links is forbidden by the package
    prompts = {p.name for p in asyncio.run(server.mcp.list_prompts())}
    assert prompts == {"restyle_book", "new_page"}


@needs_package
def test_edits_are_versioned_and_restorable(server, tmp_path):
    book = str(tmp_path / "cogs.json")
    shutil.copy(os.path.join(DESIGN_DIR, "examples", "4. COGS.txt"), book)
    call(server, "workbook_open_workbook", path=book)
    r = call(server, "design_convert_to_px", book=book)
    assert r["version"]
    call(server, "design_fix_page_settings", book=book)
    history = call(server, "workbook_history", book=book)
    assert [h["message"].split("(")[0] for h in history][:2] == [
        "design_fix_page_settings", "design_convert_to_px"]
    first = history[-1]["version"]
    restored = call(server, "workbook_restore", book=book, version=first)
    assert restored["restored"] == first
    assert call(server, "workbook_list_tabs", book=book)  # session still works
    check = call(server, "design_check", book=book)
    assert not check["ok"]  # back to the original: Fit page on again


@needs_package
def test_restore_rebuilds_the_session_after_a_restart(server, tmp_path, monkeypatch):
    book = str(tmp_path / "cogs.json")
    shutil.copy(os.path.join(DESIGN_DIR, "examples", "4. COGS.txt"), book)
    call(server, "workbook_open_workbook", path=book)
    call(server, "design_convert_to_px", book=book)
    first = call(server, "workbook_history", book=book)[-1]["version"]
    monkeypatch.setattr(server, "_sessions", {})  # a new server process
    restored = call(server, "workbook_restore", book=book, version=first)
    assert restored["restored"] == first
    assert call(server, "design_check", book=book)["errors"]  # the original styling again


@needs_package
def test_push_needs_an_explicit_target(server, tmp_path):
    book = str(tmp_path / "cogs.json")
    shutil.copy(os.path.join(DESIGN_DIR, "examples", "4. COGS.txt"), book)
    call(server, "workbook_open_workbook", path=book)
    with pytest.raises(Exception):
        asyncio.run(server.mcp.call_tool("workbook_push", {"book": book}))
    with pytest.raises(Exception, match="local file"):
        asyncio.run(server.mcp.call_tool("workbook_push", {"book": book, "target": "original"}))


@needs_package
def test_restyle_prompt_carries_the_package_prompt(server):
    msg = asyncio.run(server.mcp.get_prompt("restyle_book", {"asset_id": "X1"}))
    text = msg.messages[0].content.text
    assert "workbook_pull" in text and "Apply the design system" in text and "X1" in text
