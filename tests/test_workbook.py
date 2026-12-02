# -*- coding: utf-8 -*-
import json
import os
import re

import pytest

from paw_mcp import protect
from paw_mcp.paw_workbook import PawError, Workbook, _content_html, _mi
from tests.conftest import book_files, load, needs_package

BOOKS = book_files()


@needs_package
@pytest.mark.parametrize("path", BOOKS, ids=[os.path.basename(p) for p in BOOKS])
def test_every_package_book_loads_round_trips_and_validates(path):
    doc = load(path)
    wb = Workbook(json.loads(json.dumps(doc)))
    assert json.loads(json.dumps(wb.doc)) == doc
    assert [i for i in wb.validate() if i["level"] == "error"] == []
    diff = protect.compare(wb.baseline_snapshot, wb.doc)
    assert diff["changed"] == diff["removed"] == diff["missing_tabs"] == []


@needs_package
def test_group_children_are_listed_and_found(cogs):
    rows = cogs.list_widgets()
    children = [r for r in rows if r["group"]]
    assert children, "COGS has widgets inside groups"
    assert cogs.describe_widget(children[0]["id"])["id"] == children[0]["id"]


@needs_package
def test_set_text_on_a_text_widget_keeps_markup_shape(package):
    wb = Workbook(json.loads(json.dumps(package.reference("single-table"))))
    wb.set_text("FTE Overview", "Headcount")
    w = wb._locate("Headcount")[1]
    assert isinstance(_mi(w)["content"], dict)  # still under translationTable
    assert "Headcount" in _content_html(_mi(w))
    assert "rt_fontFamilyIBMPlexSans-Regular" in _content_html(_mi(w))


@needs_package
def test_insert_widget_gives_fresh_unique_ids_in_package_format(cogs, package):
    node = package.get_reference_widget("single-table", "FTE Overview")
    r = cogs.insert_widget(0, node, x=94, y=20)
    assert re.fullmatch(r"model[0-9a-f]{16}_00000000", r["id"])
    w = cogs._locate(r["id"])[1]
    assert f'id="{r["id"]}Editable"' in _content_html(_mi(w))
    assert [i for i in cogs.validate(new_only=True) if i["level"] == "error"] == []


@needs_package
def test_changed_query_is_reported_as_protected_change(cogs):
    def holder(node):
        """The first dict, anywhere in the book, that carries a queryState."""
        if isinstance(node, dict):
            if "queryState" in node:
                return node
            children = node.values()
        elif isinstance(node, list):
            children = node
        else:
            return None
        for child in children:
            found = holder(child)
            if found is not None:
                return found
        return None

    target = holder(cogs.doc)
    assert target is not None, "COGS has queries"
    target["queryState"] = "edited"
    diff = protect.compare(cogs.baseline_snapshot, cogs.doc)
    # reported on the outermost protected key that holds it (here: a 'data' block)
    assert diff["changed"]


@needs_package
def test_moving_a_widget_is_not_a_protected_change(cogs):
    wid = cogs.list_widgets(tab=0)[0]["id"]
    cogs.move_widget(wid, dx=10)
    cogs.reorder_widget(wid, where="front")
    diff = protect.compare(cogs.baseline_snapshot, cogs.doc)
    assert diff["changed"] == diff["removed"] == []


@needs_package
def test_replace_widget_keeps_id_box_text_and_actions(package):
    wb = Workbook(json.loads(json.dumps(package.reference("buttons"))))
    btn = next(r for r in wb.list_widgets() if r["kind"] == "actionButton" and r["label"])
    old = wb._locate(btn["id"])[1]
    old_mi = json.loads(json.dumps(_mi(old)))
    title = package.get_reference_widget("single-table", "FTE Overview")
    r = wb.replace_widget(btn["id"], title)
    new = wb._locate(btn["id"])[1]
    assert r["kind"] == "text" and new["style"] == old["style"]
    assert btn["label"] in _content_html(_mi(new))
    for key in ("navigationProperty", "runProcessProperty"):
        assert _mi(new).get(key) == old_mi.get(key)
    diff = protect.compare(wb.baseline_snapshot, wb.doc)
    assert diff["changed"] == []


def test_unknown_widget_raises():
    wb = Workbook({"layout": {"items": [{"id": "t", "type": "container", "items": [
        {"id": "p", "type": "genericPage", "items": []}]}]}})
    with pytest.raises(PawError):
        wb.describe_widget("nope")
