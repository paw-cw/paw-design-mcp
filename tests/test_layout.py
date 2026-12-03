# -*- coding: utf-8 -*-
""" design_layout reproduces the package's own layout books: scramble a reference
book's blocks, lay it out by its pattern, and compare with the original boxes. """
import json

import pytest

from paw_mcp import design_rules as R
from paw_mcp.paw_workbook import PawError, Workbook, _px
from tests.conftest import needs_package


def _boxes(wb, kinds=("live:pacubeviewer", "live:paselector", "text", "shape")):
    out = {}
    for w in wb._widgets(wb._tab(0)):
        k = R.kind_of(w)
        if k in kinds and R._style_box(w)[1] >= 110:  # below the header
            out[w["id"]] = tuple(round(v) for v in R._style_box(w))
    return out


def _reading(wb, kind):
    ws = [w for w in wb._widgets(wb._tab(0)) if R.kind_of(w) == kind and R._style_box(w)[1] >= 110]
    return [w["id"] for w in sorted(ws, key=lambda w: (round(R._style_box(w)[1]), R._style_box(w)[0]))]


def _scramble(wb, ids):
    for wid in ids:
        st = wb._locate(wid)[1]["style"]
        st.update({"left": "5px", "top": "300px"})


def _blocks_by_x_and_y(wb, ids, grids):
    """Assign widgets to the grid block above which they sit (same column, nearest grid below)."""
    gboxes = [R._style_box(wb._locate(g)[1]) for g in grids]
    out = [[] for _ in grids]
    for wid in ids:
        x, y, _, _ = R._style_box(wb._locate(wid)[1])
        cands = [(gy - y, i) for i, (gx, gy, gw, _) in enumerate(gboxes)
                 if gx - 1 <= x < gx + gw and gy > y]
        out[min(cands)[1]].append(wid)
    return out


CASES = {"single-table": "single", "stacked": "stacked", "split": "split",
         "summary-detail": "summary-detail"}


@needs_package
@pytest.mark.parametrize("reference", sorted(CASES))
def test_reference_book_is_reproduced(reference, package):
    wb = Workbook(json.loads(json.dumps(package.reference(reference))))
    before = _boxes(wb)
    grids = _reading(wb, "live:pacubeviewer")
    titles = _reading(wb, "text")
    sels = _reading(wb, "live:paselector")
    sel_blocks = _blocks_by_x_and_y(wb, sels, grids)
    title_blocks = _blocks_by_x_and_y(wb, titles, grids)
    title_per_grid = [b[0] if b else None for b in title_blocks]
    _scramble(wb, grids + titles + sels)
    out = R.layout(wb, package, 0, CASES[reference], grids=grids, titles=title_per_grid,
                   selectors=sel_blocks)
    assert _boxes(wb) == before, out
    assert not [c for c in out["changes"] if c.startswith("rule ")], "no duplicate rules"


@needs_package
def test_quad_with_buttons_and_new_titles_from_grid_names(package):
    wb = Workbook(json.loads(json.dumps(package.reference("stacked"))))
    grid = _reading(wb, "live:pacubeviewer")[0]
    for _ in range(2):
        wb.clone_widget(grid, force=True)
    grids = _reading(wb, "live:pacubeviewer")[:4] if len(_reading(wb, "live:pacubeviewer")) >= 4 else None
    if grids is None:
        wb.clone_widget(grid, force=True)
        grids = _reading(wb, "live:pacubeviewer")[:4]
    for k, g in enumerate(grids):
        wb._locate(g)[1]["features"]["Models_internal"]["name"] = f"Grid {k + 1}"
    btn = R.add_button(wb, package, 0, "Upload", x=0, y=0)["added"][0].split()[2]
    out = R.layout(wb, package, 0, "quad", grids=grids, selectors=[[], [], [], []],
                   titles=[None] * 4, buttons=[[btn], [], [], []])
    boxes = [tuple(round(v) for v in R._style_box(wb._locate(g)[1])) for g in grids]
    assert [b[:2] for b in boxes] == [(32, 176), (736, 176), (32, 776), (736, 776)]
    assert all(b[2:] == (672, 512) for b in boxes)
    b = R._style_box(wb._locate(btn)[1])
    assert (b[0], b[1]) == (32 + 672 - 160, 128)
    assert any("Grid 3" in c for c in out["changes"]) and out["notes"]


@needs_package
def test_grids_too_tall_for_the_page_shrink_equally(package):
    wb = Workbook(json.loads(json.dumps(package.reference("stacked"))))
    out = R.layout(wb, package, 0, "stacked", rows=30)  # 30 rows = 1313 px each
    heights = {R._style_box(wb._locate(g)[1])[3] for g in _reading(wb, "live:pacubeviewer")}
    assert len(heights) == 1 and R.GRID_MIN_H <= heights.pop() < R.grid_height(30)
    assert any("shrunk" in n for n in out["notes"])
    assert max(R._style_box(w)[1] + R._style_box(w)[3] for w in wb._widgets(wb._tab(0))) <= 1440


@needs_package
def test_percent_tab_is_refused(cogs, package):
    with pytest.raises(PawError, match="convert_to_px"):
        R.layout(cogs, package, 0, "single")
