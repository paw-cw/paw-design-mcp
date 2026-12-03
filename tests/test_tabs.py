# -*- coding: utf-8 -*-
import json
import os
import re

import pytest

from paw_mcp import design_rules, protect
from paw_mcp.paw_workbook import PawError, Workbook
from tests.conftest import DESIGN_DIR, load, needs_package

ID = re.compile(r"model[0-9a-f]{16}_00000000")


def _all_ids(doc):
    """IDs of layout nodes (tabs, pages, indicators, widgets, groups). Other
    objects (format definitions, members) reuse the key 'id' by design."""
    out = []

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("id"), str) and "type" in node:
                out.append(node["id"])
            for k, v in node.items():
                if k != "features":
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(doc["layout"])
    return out


@pytest.fixture
def salary():
    """6 tabs with selectors, grids and per-tab sync values."""
    return Workbook(load(os.path.join(DESIGN_DIR, "examples", "2. Salary Planning.txt")))


@needs_package
def test_copy_a_tab_of_the_book(salary):
    src = salary.list_tabs()[3]
    r = salary.add_tab("FTE Input 2", copy_from=src["index"])
    tabs = salary.list_tabs()
    assert tabs[src["index"] + 1]["title"] == "FTE Input 2"  # right after its source
    assert r["widgets"] == src["widgets"]  # same count as workbook_list_tabs
    assert ID.fullmatch(r["id"])
    ids = _all_ids(salary.doc)
    assert len(ids) == len(set(ids)), "every id stays unique"
    values = salary.doc["sync"]["values"]
    assert r["sync_copied"] and values[f"sheet_{r['id']}"] == values[f"sheet_{src['id']}"]
    assert [i for i in salary.validate(new_only=True) if i["level"] == "error"] == []
    diff = protect.compare(salary.baseline_snapshot, salary.doc)
    assert diff["changed"] == diff["removed"] == [] and diff["new_tabs"] == ["FTE Input 2"]


@needs_package
def test_copied_tab_queries_are_identical_to_the_source(salary):
    src = salary._tab(3)
    r = salary.add_tab("Copy", copy_from=3)
    new = salary._tab(r["id"])
    q = lambda tab: sorted(re.findall(r'"queryState":\s*"([^"]{0,64})', json.dumps(tab)))
    assert q(new) == q(src) and q(src)


@needs_package
def test_empty_tab_and_placement(salary):
    r = salary.add_tab("Notes", after=0)
    assert salary.list_tabs()[1]["title"] == "Notes"
    assert r["widgets"] == 0 and r["copied_from"] is None and not r["sync_copied"]


@needs_package
def test_copy_a_reference_tab(salary, package):
    r = salary.add_tab("Buttons", copy_from="Tertiary", source_doc=package.reference("buttons"))
    assert r["widgets"] > 0 and not r["sync_copied"]
    assert design_rules.check(salary)["errors"] == design_rules.check(
        Workbook(load(os.path.join(DESIGN_DIR, "examples", "2. Salary Planning.txt"))))["errors"]


@needs_package
def test_duplicate_title_is_refused(salary):
    with pytest.raises(PawError, match="already exists"):
        salary.add_tab("Parameters", copy_from=1)
