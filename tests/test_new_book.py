# -*- coding: utf-8 -*-
import pytest

from paw_mcp import design_rules as R
from paw_mcp.paw_workbook import PawError, Workbook, _mi, _px
from tests.conftest import needs_package

TABS = ["Summary", "Input A", "Input B"]


@pytest.fixture
def book(package):
    return Workbook.new_book(package.reference("single-table"), "Test book", TABS)


@needs_package
def test_new_book_is_empty_with_fresh_ids(book, package):
    assert [t["title"] for t in book.list_tabs()] == TABS
    assert all(t["widgets"] == 0 for t in book.list_tabs())
    ref = package.reference("single-table")
    assert book.doc["layout"]["id"] != ref["layout"]["id"]
    assert book.doc["layout"]["selectedTabId"] == book._tabs()[0]["id"]
    assert book.doc["sync"]["values"] == {} and book.doc["name"] == "Test book"
    assert R.check(book)["ok"]


@needs_package
def test_rename_tab_and_set_name(book):
    book.rename_tab("Input B", "Input C")
    assert book.list_tabs()[2]["title"] == "Input C"
    with pytest.raises(PawError, match="already exists"):
        book.rename_tab(1, "Summary")


@needs_package
def test_every_icon_in_the_package_is_readable(package):
    names = package.icon_names()
    assert "tool-box" in names  # its entry has a usage line before the SVG
    for n in names:
        assert 'viewBox="0 0 16 16"' in package.icon_svg(n)


@needs_package
def test_welcome_tab_tiles_and_links(book, package):
    book.add_tab("Welcome", copy_from=0, source_doc=package.reference("launcher"), first=True)
    assert book.list_tabs()[0]["title"] == "Welcome"
    tile = next(r for r in book.list_widgets(tab=0)
                if r["kind"] == "actionButton" and (r["x"], r["y"]) == (32, 296))
    from paw_mcp.paw_workbook import navigation_to_tab
    target = book._tab("Input A")
    R.set_launcher_tile(book, package, 0, tile["id"], "Input A", "Enter data.", icon="edit",
                        navigation=navigation_to_tab(target["id"], "Input A"))
    w = book._locate(tile["id"])[1]
    from paw_mcp.paw_workbook import _content_html
    assert "Input A" in _content_html(_mi(w)) and "Enter data." in _content_html(_mi(w))
    assert _mi(w)["navigationProperty"]["immediately"]["content"]["thisBookTab"]["value"] == target["id"]
    assert R.check(book)["ok"]


@needs_package
def test_set_link_refuses_widgets_that_were_in_the_book(package):
    import json
    wb = Workbook(json.loads(json.dumps(package.reference("buttons"))))
    existing = next(r["id"] for r in wb.list_widgets() if r["kind"] == "actionButton")
    with pytest.raises(PawError, match="existing link"):
        wb.set_link(existing, False)
    new = R.add_button(wb, package, 0, "New", x=32, y=600)["added"][0].split()[2]
    assert wb.set_link(new, False)["id"] == new


@needs_package
def test_kpi_card_band_status_and_nav_row(book, package):
    out = R.add_kpi_card(book, package, 1, 32, 368, "Measure 1")
    tile = book._locate(out["ids"]["tile"])[1]
    value = book._locate(out["ids"]["value"])[1]
    assert R._style_box(tile)[:2] == (32, 368) and R._style_box(value)[:2] == (52, 398)
    name = _mi(value)["name"]
    name = name["translationTable"]["Default"] if isinstance(name, dict) else name
    assert name == "Connect data: Measure 1"
    R.add_intro_band(book, package, 1, 184, "Instructions")
    R.add_status(book, package, 1, 1008, 22, "Status", "Status")
    R.add_nav_row(book, package, 1, 136)
    row = sorted((w for w in book._widgets(book._tab(1)) if R._style_box(w)[1] == 136),
                 key=lambda w: R._style_box(w)[0])
    assert [book._label_of(w) for w in row] == TABS
    assert [R._button_role(w) for w in row] == ["tertiary", "primary", "tertiary"]
    links = [_mi(w)["navigationProperty"] for w in row]
    assert links[1] is False and links[0]["immediately"]["content"]["thisBookTab"]["label"] == "Summary"
    check = R.check(book)
    assert check["ok"] and check["warnings"] == []
