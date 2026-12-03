# -*- coding: utf-8 -*-
import json

import pytest

from paw_mcp import design_rules as R
from paw_mcp.paw_workbook import (
    Workbook, _content_html, _mi, _px, navigation_to_book, navigation_to_tab,
)
from tests.conftest import needs_package


@pytest.fixture
def single(package):
    """single-table reference: one tab, a primary button on the title row."""
    return Workbook(json.loads(json.dumps(package.reference("single-table"))))


def _row(wb):
    return sorted(((_px(w["style"]["left"]), R._button_role(w), wb._label_of(w))
                   for w in wb._widgets(wb._tab(0))
                   if R._on_title_row(w) and w["features"]["Models_internal"].get("type") == "actionButton"))


@needs_package
def test_title_row_order_and_spacing(single, package):
    R.add_button(single, package, 0, "Refresh", role="tertiary")
    R.add_button(single, package, 0, "Export", role="tertiary")
    row = _row(single)
    assert [r[1] for r in row] == ["tertiary", "tertiary", "primary"]  # primary last
    assert [r[0] for r in row] == [896, 1072, 1248]  # 160 wide, 16 apart, right edge 1408
    assert [r[2] for r in row][:2] == ["Refresh", "Export"]  # order within a role kept
    assert R.check(single)["ok"]


@needs_package
def test_danger_goes_first_with_icon_and_divider(single, package):
    out = R.add_button(single, package, 0, "Clear scenario", role="danger")
    assert len(out["added"]) == 3
    t = single._tab(0)
    danger = next(w for w in single._widgets(t) if R._button_role(w) == "danger")
    assert _px(danger["style"]["left"]) == 1248 - 32 - 160
    icon = next(w for w in single._widgets(t)
                if (_px(w["style"]["width"]), _px(w["style"]["height"])) == (16, 16)
                and _px(w["style"]["top"]) == 36)
    assert _px(icon["style"]["left"]) == 1056 + 160 - 32
    items = single._page(t)["items"]
    assert items.index(icon) < items.index(danger)  # icon drawn under the button
    divider = next(w for w in single._widgets(t)
                   if (_px(w["style"]["width"]), _px(w["style"]["height"])) == (2, 32))
    assert _px(divider["style"]["left"]) == 1248 - 16 - 1


@needs_package
def test_more_than_three_buttons_is_noted(single, package):
    for label in ("A", "B", "C"):
        out = R.add_button(single, package, 0, label)
    assert out["notes"] and "3" in out["notes"][0]


@needs_package
def test_placed_button_keeps_its_spot_and_link(single, package):
    link = navigation_to_book("abc", "Sales", "/shared/Sales", "tab1", "Input")
    out = R.add_button(single, package, 0, "Open sales", navigation=link, x=544, y=128)
    w = single._locate(out["added"][0].split()[2])[1]
    assert (_px(w["style"]["left"]), _px(w["style"]["top"])) == (544, 128)
    nav = _mi(w)["navigationProperty"]
    assert nav["immediately"]["type"] == "tabOtherBook"
    assert nav["immediately"]["content"]["bookId"] == "abc" and nav["info"] == []
    assert "Open sales" in _content_html(_mi(w))


def test_link_shapes():
    tab = navigation_to_tab("t1", "Input")
    assert tab["immediately"] == {"type": "tabThisbook",
                                  "content": {"thisBookTab": {"label": "Input", "value": "t1"}}}
    book = navigation_to_book("b", "Book", "/shared/Book", "t", "Tab", pass_context=False)
    c = book["immediately"]["content"]
    assert set(c) == {"bookId", "tabId", "tabName", "bookName", "path", "passContext",
                      "refreshTarget"} and c["passContext"] is False
    assert {"onSuccess", "onFailure", "loading", "info"} <= set(book)
