# -*- coding: utf-8 -*-
import glob
import json
import os

import pytest

from paw_mcp import design_rules as R
from paw_mcp.paw_workbook import Workbook, _px
from tests.conftest import DESIGN_DIR, load, needs_package

EXAMPLES = sorted(glob.glob(os.path.join(DESIGN_DIR, "examples", "*.txt"))) if os.path.isdir(DESIGN_DIR) else []


def test_clean_book_name():
    assert R.clean_book_name("8. Reports - 3") == "Reports"
    assert R.clean_book_name("COGS") == "COGS"


@needs_package
def test_unrestyled_book_fails_the_check(cogs):
    errors = R.check(cogs)["errors"]
    assert any("fitPage" in e for e in errors)
    assert any("pageSize" in e for e in errors)


@needs_package
@pytest.mark.parametrize("path", EXAMPLES, ids=[os.path.basename(p) for p in EXAMPLES])
def test_restyle_sequence_passes_the_check(path, package):
    wb = Workbook(load(path))
    R.convert_to_px(wb)
    R.fix_page_settings(wb)
    R.fix_palette(wb)
    R.restyle_selectors(wb)
    home = os.path.basename(path).startswith("1.")
    for i, _ in enumerate(wb.list_tabs()):
        R.apply_header_stack(wb, package, i, os.path.basename(path)[:-4], home_page=home)
    report = R.check(wb)
    assert report["ok"], report["errors"]
    for tab in report["self_check"]["tabs"]:
        assert tab["order_unchanged"]
        assert tab["selectors_before_after"][0] == tab["selectors_before_after"][1]
        assert tab["removed_widgets"] == []


@needs_package
def test_width_change_round_trips(package):
    wb = Workbook(json.loads(json.dumps(package.reference("split"))))
    before = {r["id"]: (r["x"], r["w"]) for r in wb.list_widgets() if not r["group"]}
    docked = R.change_width(wb, "docked")
    assert wb.page_size()[0] == 1920 and docked["changed"]
    R.change_width(wb, "laptop")
    after = {r["id"]: (r["x"], r["w"]) for r in wb.list_widgets() if not r["group"]}
    assert after == before
    assert R.check(wb)["ok"]


@needs_package
def test_full_width_rule_follows_the_canvas(package):
    wb = Workbook(json.loads(json.dumps(package.reference("single-table"))))
    R.change_width(wb, "docked")
    rules = [w for w in wb._widgets(wb._tab(0))
             if _px(w["style"]["top"]) == 100 and _px(w["style"]["left"]) == 0]
    assert rules and _px(rules[0]["style"]["width"]) == 1920
    assert 'viewBox="0 0 1920 25"' in rules[0]["features"]["Models_internal"]["content"]


@needs_package
def test_fit_rules_rewrites_a_stretched_rule(package):
    wb = Workbook(json.loads(json.dumps(package.reference("single-table"))))
    wb.doc["layout"]["pageSize"]["width"] = 1920
    rule = next(w for w in wb._widgets(wb._tab(0)) if _px(w["style"]["top"]) == 751)
    rule["style"]["width"] = "1920px"  # stretched by hand, viewBox still 1440
    assert any("viewBox" in w for w in R.check(wb)["warnings"])
    assert R.fit_rules(wb)
    assert 'viewBox="0 0 1920 25"' in rule["features"]["Models_internal"]["content"]
    assert not [w for w in R.check(wb)["warnings"] if "viewBox" in w and rule["id"] in w]
    assert R.fit_rules(wb) == [] or all(rule["id"] not in c for c in R.fit_rules(wb))


@needs_package
def test_change_width_refuses_percent_books(cogs):
    with pytest.raises(Exception, match="convert_to_px"):
        R.change_width(cogs, "docked")
