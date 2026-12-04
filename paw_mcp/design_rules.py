# -*- coding: utf-8 -*-
""" The PAW design package's mechanical rules as code: a check (json-guide §12,
design rules §13) and the operations whose result the rules fully decide.

Everything here works on a paw_workbook.Workbook in memory. Design calls the
rules leave open (KPI cards, charts, the launcher, the consistency check) stay
with the model, using the workbook tools and reference components.
"""
import copy
import json
import re
from typing import Dict, List, Optional

from paw_mcp import protect
from paw_mcp.paw_workbook import (
    PawError, Workbook, _content_html, _fmt_px, _mi, _px, _set_content_html, _unit, kind_of,
)

LAPTOP, DOCKED, CANVAS_H = 1440, 1920, 1440
DELTA = DOCKED - LAPTOP
MARGIN = 32
TOL = 2  # px tolerance when matching the rules' sizes


def _style_box(w: dict):
    st = w.get("style", {})
    return _px(st.get("left")), _px(st.get("top")), _px(st.get("width")), _px(st.get("height"))


def clean_book_name(name: str) -> str:
    """Design rules §4: drop the leading number and any copy suffix
    ('8. Reports - 3' -> 'Reports')."""
    name = re.sub(r"^\s*\d+\.\s*", "", name or "")
    return re.sub(r"\s*-\s*\d+\s*$", "", name).strip()


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------

def check(wb: Workbook) -> dict:
    """
    The book against the package's 'Before handing back JSON' list and
    self-check. Errors block a push; warnings and the self-check go in the
    report to the consultant.
    """
    errors: List[str] = []
    warnings: List[str] = []
    doc, lay = wb.doc, wb.doc.get("layout", {})

    try:
        json.loads(json.dumps(doc))
    except (TypeError, ValueError) as e:
        errors.append(f"book is not valid JSON: {e}")

    diff = protect.compare(wb.baseline_snapshot, doc)
    for p in diff["changed"]:
        errors.append(f"protected data changed (queries, data, IDs and links are never edited): {p}")
    for t in diff["missing_tabs"]:
        errors.append(f"tab {t} was removed (tabs are never removed)")
    for p in diff["removed"]:
        warnings.append(f"protected data removed with its widget: {p} - list why in the change list")

    for i in wb.validate(new_only=True):
        if i["level"] == "error":
            errors.append(i["msg"])
        elif "disagrees with" not in i["msg"]:  # markup-class heuristic, not a design rule
            warnings.append(i["msg"])

    # page settings (json-guide §3, §12)
    if lay.get("fitPage") is not False:
        errors.append("layout.fitPage must be false (Fit page off)")
    if lay.get("layoutPositioning") != "absolute":
        errors.append("layout.layoutPositioning must be 'absolute'")
    ps = lay.get("pageSize") or {}
    if ps.get("width") not in (LAPTOP, DOCKED) or ps.get("height") != CANVAS_H:
        errors.append(f"pageSize {ps.get('width')}x{ps.get('height')} must be 1440x1440 or 1920x1440")
    if "tabBackgroundColor" in lay:
        errors.append("layout has a tabBackgroundColor override (remove it)")
    for t in wb._tabs():
        title = (t.get("title") or {}).get("translationTable", {}).get("Default", t.get("id"))
        if "tabBackgroundColor" in t:
            errors.append(f"tab {title!r} has a tabBackgroundColor override (remove it)")
        if (t.get("properties") or {}).get("defaultZoom") == "fitPage":
            errors.append(f"tab {title!r} has defaultZoom 'fitPage' (remove it)")
        page = wb._page(t)
        if page.get("layoutPositioning") != "absolute":
            errors.append(f"tab {title!r}: page layoutPositioning must be 'absolute'")
        for w in wb._widgets(t):
            if "%" in "".join(str(v) for v in (w.get("style") or {}).values()):
                warnings.append(f"tab {title!r}: {w['id']} is positioned in % (convert to px)")
                break

    # colours (json-guide §8): every customColor listed, same letter case
    listed = {c.lstrip("#") for c in wb._palette()}
    for hex6 in sorted(set(re.findall(r"customColor([0-9A-Fa-f]{6})", json.dumps(doc)))):
        if hex6 not in listed:
            errors.append(f"customColor{hex6} is used but not in properties.customColors.colors "
                          f"in that letter case")

    # shapes (json-guide §6): viewBox matches the box, icons keep 0 0 16 16
    for t in wb._tabs():
        for w, group in wb._iter_widgets(t):
            if kind_of(w) != "shape" or group is not None:
                continue
            svg = _content_html(_mi(w))
            m = re.search(r'viewBox="\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)\s*"', svg)
            if not m:
                continue
            vw, vh = float(m.group(1)), float(m.group(2))
            if (vw, vh) == (16, 16):
                continue
            _, _, bw, bh = _style_box(w)
            if _unit(w.get("style", {}).get("width")) == "px" and (abs(vw - bw) > 1 or abs(vh - bh) > 1):
                warnings.append(f"{w['id']}: shape viewBox {vw:g}x{vh:g} does not match its "
                                f"{bw:g}x{bh:g} box (it will stretch)")

    self_check = []
    for t in diff["tabs"]:
        self_check.append({
            "tab": t["tab"],
            "widgets_before_after": t["widgets"],
            "selectors_before_after": t["selectors"],
            "order_unchanged": t["order_unchanged"],
            "removed_widgets": t["removed_ids"],
            "new_widgets": len(t["new_ids"]),
        })
        if t["selectors"][1] < t["selectors"][0]:
            errors.append(f"tab {t['tab']!r}: selectors {t['selectors'][0]} -> {t['selectors'][1]} "
                          "(selectors survive)")
        if not t["order_unchanged"]:
            warnings.append(f"tab {t['tab']!r}: widget reading order changed (keep the source's order)")
    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "self_check": {"tabs": self_check, "new_tabs": diff["new_tabs"]}}


# ---------------------------------------------------------------------------
# operations
# ---------------------------------------------------------------------------

def fix_page_settings(wb: Workbook) -> List[str]:
    """json-guide §3: Fit page off, positioning absolute, no tab strip colour,
    white page fill, page css 'templateBox aspectRatio_default'."""
    lay, done = wb.doc["layout"], []

    def setv(obj, key, value, label):
        if obj.get(key) != value:
            obj[key] = value
            done.append(f"{label}.{key} = {value!r}")

    def drop(obj, key, label):
        if key in obj:
            done.append(f"removed {label}.{key} ({obj.pop(key)!r})")

    setv(lay, "fitPage", False, "layout")
    setv(lay, "layoutPositioning", "absolute", "layout")
    setv(lay, "css", " fill-color1", "layout")
    setv(lay, "fillColor", "color1", "layout")
    drop(lay, "tabBackgroundColor", "layout")
    for t in wb._tabs():
        title = (t.get("title") or {}).get("translationTable", {}).get("Default", t.get("id"))
        label = f"tab {title!r}"
        drop(t, "tabBackgroundColor", label)
        setv(t, "css", " fill-color1", label)
        props = t.setdefault("properties", {})
        setv(props, "backgroundColor", "color1", label + ".properties")
        if props.get("defaultZoom") == "fitPage":
            drop(props, "defaultZoom", label + ".properties")
        page = wb._page(t)
        setv(page, "layoutPositioning", "absolute", label + " page")
        setv(page, "css", "templateBox aspectRatio_default", label + " page")
    wb._log.extend(f"page settings: {d}" for d in done)
    return done


def fix_palette(wb: Workbook) -> List[str]:
    """json-guide §8: every customColorRRGGBB used anywhere is listed in
    properties.customColors.colors in exactly that letter case."""
    listed = {c.lstrip("#") for c in wb._palette()}
    done = []
    for hex6 in sorted(set(re.findall(r"customColor([0-9A-Fa-f]{6})", json.dumps(wb.doc)))):
        if hex6 not in listed:
            wb._palette().append("#" + hex6)
            listed.add(hex6)
            done.append(f"palette += #{hex6}")
    wb._log.extend(done)
    return done


def convert_to_px(wb: Workbook) -> List[str]:
    """
    json-guide §3 / design rules §1: px = % x the source canvas (its width for
    left and width, its height for top and height). Group children stay in %
    of their group; the group's own box becomes px. Then the canvas becomes
    Laptop 1440 x 1440, unless the book is already 1920 wide.
    """
    src_w, src_h = wb.page_size()
    done = []
    for t in wb._tabs():
        for w in wb._widgets(t):
            st = w.get("style") or {}
            changed = False
            for key, dim in (("left", src_w), ("width", src_w), ("top", src_h), ("height", src_h)):
                if _unit(st.get(key)) == "%":
                    st[key] = _fmt_px(_px(st[key]) / 100.0 * dim)
                    changed = True
            if changed:
                done.append(f"{w['id']}: % -> px")
    width = DOCKED if src_w == DOCKED else LAPTOP
    wb.doc["layout"]["pageSize"] = {"width": width, "height": CANVAS_H}
    done.append(f"pageSize {src_w:g}x{src_h:g} -> {width}x{CANVAS_H}")
    wb.doc["layout"]["layoutPositioning"] = "absolute"
    for t in wb._tabs():
        wb._page(t)["layoutPositioning"] = "absolute"
    wb._log.append(f"converted to px ({len(done) - 1} widgets), canvas {width}x{CANVAS_H}")
    return done


def _rewrite_svg_width(svg: str, old_w: float, new_w: float) -> str:
    """For full-width shapes: viewBox width and horizontal lines follow the box."""
    old = f"{old_w:g}"
    svg = re.sub(rf'(viewBox="\s*[-\d.]+\s+[-\d.]+\s+){re.escape(old)}(\s)', rf"\g<1>{new_w:g}\2", svg)
    svg = re.sub(rf"([hH]){re.escape(old)}(?![\d.])", rf"\g<1>{new_w:g}", svg)
    return svg


def change_width(wb: Workbook, target: str) -> Dict[str, list]:
    """
    json-guide §4 and the DOCKED section of PAW-prompts.md: Laptop 1440 <->
    Docked 1920, horizontal only, delta 480. Widgets are classified by the
    rules' own sizes; one that fits no rule stays as it is and is reported.
    """
    target = target.lower()
    if target not in ("laptop", "docked"):
        raise PawError("target must be 'laptop' or 'docked'")
    cur_w, _ = wb.page_size()
    new_canvas = DOCKED if target == "docked" else LAPTOP
    if cur_w not in (LAPTOP, DOCKED):
        raise PawError(f"canvas is {cur_w:g} wide; run design_convert_to_px first")
    if cur_w == new_canvas:
        return {"changed": [], "unclassified": [], "note": [f"already {target} ({new_canvas})"]}
    sign = 1 if new_canvas > cur_w else -1
    d = sign * DELTA
    cw = cur_w - 2 * MARGIN
    tile_w, new_tile_w = (320, 440) if sign > 0 else (440, 320)
    pitch, new_pitch = (352, 472) if sign > 0 else (472, 352)
    half, new_half = ((cw - 32) / 2, (cw + d - 32) / 2)
    split_w, new_split_w = (872, 1352) if sign > 0 else (1352, 872)

    def near(a, b):
        return abs(a - b) <= TOL

    changed, unclassified = [], []
    for t in wb._tabs():
        title = (t.get("title") or {}).get("translationTable", {}).get("Default", "")
        for w in wb._widgets(t):
            st = w.get("style") or {}
            if any(_unit(st.get(k)) == "%" for k in ("left", "width")):
                raise PawError(f"{w['id']} is in %; run design_convert_to_px first")
            x, _, width, _ = _style_box(w)
            label = f"{title}: {w['id']} ({kind_of(w)})"
            rule = None
            if (near(x, 0) and near(width, cur_w)) or (near(x, MARGIN) and near(width, cw)):
                st["width"] = _fmt_px(width + d)
                rule = "full-width: width +-480"
                if kind_of(w) == "shape":
                    mi = _mi(w)
                    _set_content_html(mi, _rewrite_svg_width(_content_html(mi), width, width + d))
            elif near(width, tile_w) and near((x - MARGIN) % pitch, 0):
                st["width"] = _fmt_px(new_tile_w)
                st["left"] = _fmt_px(MARGIN + round((x - MARGIN) / pitch) * new_pitch)
                rule = f"tile: width {tile_w} -> {new_tile_w}, pitch {pitch} -> {new_pitch}"
            elif near(width, half):
                st["width"] = _fmt_px(new_half)
                if x > cur_w / 2:
                    st["left"] = _fmt_px(MARGIN + new_half + 32)
                rule = f"compact chart / text column: width {half:g} -> {new_half:g}"
            elif near(width, split_w):
                st["width"] = _fmt_px(new_split_w)
                rule = f"split grid right: width {split_w} -> {new_split_w}"
            elif near(x + width, cur_w - MARGIN) and x > cur_w / 2:
                st["left"] = _fmt_px(x + d)
                rule = "right-anchored: left +-480"
            elif x + width <= cur_w / 2 + TOL or x < cur_w / 2:
                continue  # left-anchored: unchanged
            else:
                unclassified.append(f"{label} at x{x:g} w{width:g}")
                continue
            nx, _, nwid, _ = _style_box(w)
            changed.append(f"{label}: {x:g} x {width:g} -> {nx:g} x {nwid:g} ({rule})")
    wb.doc["layout"]["pageSize"]["width"] = new_canvas
    wb._log.append(f"width {cur_w:g} -> {new_canvas} ({len(changed)} widgets)")
    return {"changed": changed, "unclassified": unclassified,
            "note": [f"canvas {cur_w:g} -> {new_canvas}"]}


def fit_rules(wb: Workbook) -> List[str]:
    """
    Every full-width rule (a shape at x0, 25 high, wider than half the canvas)
    spans the canvas, with its SVG viewBox and line rewritten to the box
    (json-guide §6: the viewBox matches the box), so it never stretches.
    """
    canvas_w, _ = wb.page_size()
    done = []
    for t in wb._tabs():
        for w in wb._widgets(t):
            x, y, width, h = _style_box(w)
            if kind_of(w) != "shape" or abs(x) > TOL or abs(h - 25) > TOL or width < canvas_w / 2:
                continue
            mi = _mi(w)
            svg = _content_html(mi)
            m = re.search(r'viewBox="\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s', svg)
            vb_w = float(m.group(1)) if m else width
            if abs(width - canvas_w) <= TOL and abs(vb_w - canvas_w) <= TOL:
                continue
            w["style"]["width"] = _fmt_px(canvas_w)
            _set_content_html(mi, _rewrite_svg_width(svg, vb_w, canvas_w))
            done.append(f"{w['id']}: rule at y{y:g} {width:g} (viewBox {vb_w:g}) -> {canvas_w:g}")
    wb._log.extend(f"rules: {d}" for d in done)
    return done


def restyle_selectors(wb: Workbook, tab=None) -> List[str]:
    """
    Design rules §4: selectors use the default style - remove any custom fill
    or border from the outer selector, 40 high (with min/max height when the
    book carries them), shown as a dropdown, not a list. Positions are left
    to the layout, since a selector that filters one grid sits above it.
    """
    tabs = wb._tabs() if tab is None else [wb._tab(tab)]
    done = []
    for t in tabs:
        for w, group in wb._iter_widgets(t):
            if kind_of(w) != "live:paselector":
                continue
            mi = _mi(w)
            for key in ("fillColor", "borderColor"):
                if key in mi:
                    done.append(f"{w['id']}: removed {key} {mi.pop(key)!r}")
            st = w.get("style") or {}
            if "opacity" in st:
                done.append(f"{w['id']}: removed opacity {st.pop('opacity')!r}")
            if group is None and _unit(st.get("height")) == "px":
                for key in ("height", "min-height", "max-height"):
                    if key in st and st[key] != "40px":
                        done.append(f"{w['id']}: {key} {st[key]} -> 40px")
                        st[key] = "40px"

            def no_list(node):
                if isinstance(node, dict):
                    for k, v in node.items():
                        if k == "showAsList" and v is True:
                            node[k] = False
                            done.append(f"{w['id']}: showAsList -> false")
                        else:
                            no_list(v)
            no_list(mi.get("properties") or {})
    wb._log.extend(f"selectors: {d}" for d in done)
    return done


GRID_STYLE_KEYS = ("RowHeader", "ColumnHeader", "DataCell", "boldConsolidation",
                   "drawBorderLines", "ColumnWrap", "ruleDerivedState", "securedState")


def restyle_grids(wb: Workbook, package, tab=None, reference: str = "single-table") -> Dict[str, list]:
    """
    Grids (cube viewers) to the reference grid's look: white fill, no custom
    border (design rules §6), and, where both books carry it, the styling keys
    of genericProperties (json-guide §3). Header colours, row height and
    zero suppression often live inside the query or the server; those are
    listed as UI passes, never edited.
    """
    ref_grid = next((package.get_reference_widget(reference, r["id"])
                     for r in Workbook(copy.deepcopy(package.reference(reference))).list_widgets()
                     if r["kind"] == "live:pacubeviewer"), None)
    ref_mi = _mi(ref_grid) if ref_grid else {}
    ref_generic = _find_key(ref_mi, "genericProperties")
    tabs = wb._tabs() if tab is None else [wb._tab(tab)]
    done, ui = [], []
    for t in tabs:
        title = (t.get("title") or {}).get("translationTable", {}).get("Default", "")
        for w, _group in wb._iter_widgets(t):
            if kind_of(w) != "live:pacubeviewer":
                continue
            mi = _mi(w)
            if "opacity" in (w.get("style") or {}):
                done.append(f"{w['id']}: removed opacity {w['style'].pop('opacity')!r}")
            if "borderColor" in mi:
                done.append(f"{w['id']}: removed border {mi.pop('borderColor')!r}")
            if mi.get("fillColor") != ref_mi.get("fillColor", "color1"):
                mi["fillColor"] = ref_mi.get("fillColor", "color1")
                done.append(f"{w['id']}: fill {mi['fillColor']!r}")
            generic = _find_key(mi, "genericProperties")
            if isinstance(generic, dict) and isinstance(ref_generic, dict):
                for key in GRID_STYLE_KEYS:
                    if key in ref_generic and generic.get(key) != ref_generic[key]:
                        generic[key] = copy.deepcopy(ref_generic[key])
                        done.append(f"{w['id']}: genericProperties.{key} from the reference grid")
            ui.append(f"tab {title!r}: check grid {w['id']} header colours, row height 40 "
                      "and zero suppression off (they live in the query/server)")
    wb._log.extend(f"grids: {d}" for d in done)
    return {"changes": done, "ui_passes": ui}


def _find_key(node, key):
    """First value under 'key' anywhere in node, skipping encoded queries."""
    if isinstance(node, dict):
        if key in node:
            return node[key]
        for k, v in node.items():
            if k != "queryState":
                found = _find_key(v, key)
                if found is not None:
                    return found
    elif isinstance(node, list):
        for v in node:
            found = _find_key(v, key)
            if found is not None:
                return found
    return None


def apply_header_stack(wb: Workbook, package, tab, book_name: str,
                       page_title: Optional[str] = None, logo_data_uri: Optional[str] = None,
                       home_page: bool = False, logo_ref: Optional[str] = None) -> Dict[str, list]:
    """
    Design rules §4 header stack on one tab, built from the 'single-table'
    reference book: logo tile (supplied logo or the placeholder), breadcrumb
    'Home / <book>', page title (default: the tab name), header rule, and the
    Home link group (reused if the tab has one, else built unlinked: a UI pass).
    Existing widgets in the header area are reported, not removed.
    """
    t = wb._tab(tab)
    tab_title = (t.get("title") or {}).get("translationTable", {}).get("Default", "")
    canvas_w, _ = wb.page_size()
    if canvas_w not in (LAPTOP, DOCKED):
        raise PawError(f"canvas is {canvas_w:g} wide; run design_convert_to_px first")
    added, ui_passes, notes = [], [], []

    logo_existing = wb._locate(logo_ref, tab)[1] if logo_ref else None
    existing = [w for w in wb._widgets(t) if _style_box(w)[1] < 100 and w is not logo_existing]
    home_groups = [w for w in wb._widgets(t) if w.get("type") == "group"
                   and any(isinstance(_mi(k).get("navigationProperty"), dict)
                           for k in w.get("items", []))]
    for w in existing:
        if w not in home_groups:
            notes.append(f"existing widget in the header area: {w['id']} ({kind_of(w)}, "
                         f"'{wb._label_of(w)[:40]}') - remove it if the new header replaces it")

    ref = "single-table"
    pieces = {
        "logo": "model0000019f606762fc_00000000",
        "breadcrumb": "model0000019f60aca141_00000000",
        "title": "model0000019f60665fc7_00000000",
    }
    if logo_existing is not None:
        # the book's own logo image, used as supplied: moved into the tile, ID kept
        logo_existing.setdefault("style", {}).update(
            {"left": "32px", "top": "20px", "width": "48px", "height": "48px"})
        added.append(f"logo tile: the book's own logo {logo_existing['id']} moved to 32, 20 · 48 x 48")
    else:
        if logo_data_uri:
            node = {"id": "x", "style": {}, "type": "widget", "relatedLayouts": "",
                    "features": {"Models_internal": {
                        "type": "image", "imageLink": logo_data_uri, "visTypeLocked": True,
                        "altText": {"translationTable": {"Default": "Logo"}},
                        "name": {"translationTable": {"Default": "Logo"}}}}}
        else:
            node = package.get_reference_widget(ref, pieces["logo"])
        r = wb.insert_widget(tab, node, x=32, y=20)
        st = wb._locate(r["id"], tab)[1]["style"]
        st["width"], st["height"] = "48px", "48px"
        added.append(f"logo tile {r['id']} ({'supplied logo' if logo_data_uri else 'placeholder'})")

    crumb = clean_book_name(book_name)
    r = wb.insert_widget(tab, package.get_reference_widget(ref, pieces["breadcrumb"]), x=94, y=2)
    w = wb._locate(r["id"], tab)[1]
    mi = _mi(w)
    markup = _content_html(mi)
    if home_page:
        markup = re.sub(r"(<span[^>]*>)( / [^<]*)(</span>)", r"\1\3", markup, count=1)
    else:
        markup = re.sub(r"(<span[^>]*>) / [^<]*(</span>)", rf"\g<1> / {crumb}\g<2>", markup, count=1)
    _set_content_html(mi, markup)
    added.append(f"breadcrumb {r['id']}: 'Home{'' if home_page else ' / ' + crumb}'")

    title = "Welcome" if home_page else (page_title or tab_title)
    r = wb.insert_widget(tab, package.get_reference_widget(ref, pieces["title"]), x=94, y=20)
    wb.set_text(r["id"], title, tab=tab)
    added.append(f"page title {r['id']}: {title!r}")

    rule_ref = [x for x in package.reference_summary(ref).splitlines() if "shape" in x and "x0 y100" in x]
    rule_id = rule_ref[0].split()[0]
    r = wb.insert_widget(tab, package.get_reference_widget(ref, rule_id), x=0, y=100)
    rw = wb._locate(r["id"], tab)[1]
    if canvas_w != LAPTOP:
        rw["style"]["width"] = _fmt_px(canvas_w)
        rmi = _mi(rw)
        _set_content_html(rmi, _rewrite_svg_width(_content_html(rmi), LAPTOP, canvas_w))
    added.append(f"header rule {r['id']} at y100")

    if not home_page:
        if home_groups:
            g = home_groups[0]
            g["style"].update({"left": "102px", "top": "8px", "width": "44px", "height": "24px"})
            items = wb._parent_items(t, g)
            items.remove(g)
            items.append(g)  # after breadcrumb and title, so it stacks on top
            added.append(f"Home link: reused group {g['id']} (link kept as it is)")
        else:
            btn = copy.deepcopy(package.get_reference_widget("buttons", _first_button_id(package)))
            bmi = _mi(btn)
            bmi["navigationProperty"] = False
            bmi["runProcessProperty"] = False
            bmi["fillColor"], bmi["borderColor"] = "transparent", "transparent"
            markup = re.sub(r"(?<![\w-])fill-[A-Za-z0-9]+", "fill-transparent", _content_html(bmi))
            markup = re.sub(r"(?<![\w-])border-[A-Za-z0-9]+", "border-transparent", markup)
            markup = re.sub(r"(<p[^>]*>)(.*?)(</p>)", r"\1\3", markup, count=1, flags=re.S)
            _set_content_html(bmi, markup)
            bmi["name"] = ""
            btn["style"] = {"top": "0%", "left": "0%", "width": "100%", "height": "100%"}
            group = {"id": "x", "style": {"top": "8px", "left": "102px", "width": "44px",
                                          "height": "24px"},
                     "type": "group", "relatedLayouts": "", "items": [btn]}
            r = wb.insert_widget(tab, group)
            added.append(f"Home link group {r['id']} (unlinked)")
            ui_passes.append(f"tab {tab_title!r}: set the Home link to the home book")
    wb._log.append(f"header stack on tab {tab_title!r}")
    return {"added": added, "ui_passes": ui_passes, "notes": notes}


# ---------------------------------------------------------------------------
# layout patterns (design rules §2, §3, §4, §12)
# ---------------------------------------------------------------------------

TABLE_TITLE_REF = ("single-table", "model0000019fb1a2c301_00000000")
CLOSING_RULE_REF = ("single-table", "model0000019f64d07741_00000000")
PATTERNS = {"single": 1, "stacked": 2, "split": 2, "summary-detail": 2, "quad": 4}
GRID_H, GRID_MIN_H = 512, 313
SUMMARY_ROWS, DETAIL_ROWS = 3, 12


def grid_height(rows: int) -> int:
    """Design rules §2: 93 + rows x 40 + 20."""
    return 93 + rows * 40 + 20


def layout(wb: Workbook, package, tab, pattern: str, grids: Optional[List] = None,
           titles: Optional[List] = None, selectors: Optional[List[List]] = None,
           buttons: Optional[List[List]] = None, rows: Optional[int] = None,
           rebuild_titles: bool = True) -> Dict[str, list]:
    """
    Lay out a tab's grids by a design rules §12 table pattern:
    - single: one full-width grid;  - stacked: two full-width grids, one above the other;
    - split: left 472 · gutter 32 · right 872 (Docked 1352);
    - summary-detail: summary grid 3 rows, detail grid 12 rows, one selector strip;
    - quad: four half-width grids in two rows (not a package pattern: a closest call).
    Per block (in order): its grid, an optional table title widget (moved to the
    block, rebuilt from the reference table title keeping its ID; or, when none is
    given, a new one from the grid's own name - never invented), its selectors
    (default: all selectors of the tab, on the first block) and its buttons
    (right-aligned on the title row). Spacing follows §3: title, +56 selectors,
    +56 grid, rule 7 under, next title 25 under the rule. Grids are 512 high
    (or 'rows' rows) and shrink equally, down to 313, to fit the page; if they
    still don't fit, the tab needs an overflow tab (§1) and nothing is moved.
    """
    pattern = pattern.lower()
    if pattern not in PATTERNS:
        raise PawError(f"pattern must be one of {sorted(PATTERNS)}")
    t = wb._tab(tab)
    canvas_w, _ = wb.page_size()
    if canvas_w not in (LAPTOP, DOCKED):
        raise PawError(f"canvas is {canvas_w:g} wide; run design_convert_to_px first")
    cw = canvas_w - 2 * MARGIN
    tops = wb._widgets(t)
    if any(_unit((w.get("style") or {}).get("left")) == "%" for w in tops):
        raise PawError("the tab is positioned in %; run design_convert_to_px first")

    def resolve(ref):
        return wb._locate(ref, tab)[1] if ref is not None else None

    def reading(ws):
        return sorted(ws, key=lambda w: (round(_style_box(w)[1]), _style_box(w)[0]))

    n = PATTERNS[pattern]
    grid_nodes = [resolve(g) for g in grids] if grids else \
        reading([w for w in tops if kind_of(w) == "live:pacubeviewer"])
    if len(grid_nodes) != n:
        raise PawError(f"pattern {pattern!r} needs {n} grid(s); the tab has "
                       f"{len(grid_nodes)} - pass 'grids' to choose")
    title_nodes = [resolve(x) for x in (titles or [None] * n)]
    if selectors is None:
        sel_default = reading([w for w in tops if kind_of(w) == "live:paselector"])
        selectors = [sel_default] + [[] for _ in range(n - 1)]
    else:
        selectors = [[resolve(s) for s in block] for block in selectors]
    button_nodes = [[resolve(b) for b in block] for block in (buttons or [[] for _ in range(n)])]
    for name, value in (("titles", title_nodes), ("selectors", selectors), ("buttons", button_nodes)):
        if len(value) != n:
            raise PawError(f"'{name}' needs one entry per grid ({n})")

    # rows of blocks: (column x, column width) per block
    half = (cw - 32) / 2
    if pattern == "split":
        rows_of = [[(MARGIN, 472.0), (MARGIN + 472 + 32, cw - 472 - 32)]]
    elif pattern == "quad":
        rows_of = [[(MARGIN, half), (MARGIN + half + 32, half)]] * 2
    else:
        rows_of = [[(MARGIN, float(cw))]] * n
    fixed = {"summary-detail": [grid_height(SUMMARY_ROWS), grid_height(DETAIL_ROWS)]}.get(pattern)
    want = grid_height(rows) if rows else GRID_H

    # names for new table titles come only from the grid's own name (§4)
    def grid_name(w):
        nm = _mi(w).get("name")
        nm = nm.get("translationTable", {}).get("Default") if isinstance(nm, dict) else nm
        return (nm or "").strip()

    blocks, i = [], 0
    for r, cols in enumerate(rows_of):
        row = []
        for x, width in cols:
            row.append({"i": i, "x": x, "w": width})
            i += 1
        blocks.append(row)

    def plan(height_free: float):
        """y positions per row; returns (rows, bottom of the last rule)."""
        y, out = 120.0, []
        for r, row in enumerate(blocks):
            has_title = any(title_nodes[b["i"]] is not None or grid_name(grid_nodes[b["i"]])
                            for b in row)
            has_sel = any(selectors[b["i"]] for b in row)
            title_y = y
            sel_y = title_y + 56 if has_title else title_y
            grid_y = (sel_y + 56) if has_sel else (title_y + 56 if has_title else y + 16)
            h = fixed[r] if fixed else height_free
            rule_y = grid_y + h + 7
            out.append({"title_y": title_y, "sel_y": sel_y, "grid_y": grid_y, "h": h,
                        "rule_y": rule_y})
            y = rule_y + 25
        return out, out[-1]["rule_y"] + 25

    h = float(want)
    geometry, bottom = plan(h)
    while bottom > CANVAS_H and not fixed and h > GRID_MIN_H:
        h = max(GRID_MIN_H, h - (bottom - CANVAS_H) / len(blocks))
        geometry, bottom = plan(h)
    if bottom > CANVAS_H:
        raise PawError(f"the blocks need {bottom:g}px but the page is {CANVAS_H}; grids are "
                       f"already at the {GRID_MIN_H} minimum: move a block to an overflow tab (§1)")

    done, notes = [], []
    if pattern == "quad":
        notes.append("quad (2 x 2 half-width grids) is not a design package pattern: closest call "
                     "from §2/§3 spacing and the half-width column rule")
    if h < want and not fixed:
        notes.append(f"grids shrunk from {want} to {h:g} to fit the page")

    def put(w, x, y, width=None, height=None):
        st = w.setdefault("style", {})
        st["left"], st["top"] = _fmt_px(x), _fmt_px(y)
        if width is not None:
            st["width"] = _fmt_px(width)
        if height is not None:
            st["height"] = _fmt_px(height)

    for row, geo in zip(blocks, geometry):
        for b in row:
            k, x, width = b["i"], b["x"], b["w"]
            put(grid_nodes[k], x, geo["grid_y"], width, geo["h"])
            done.append(f"grid {grid_nodes[k]['id']} at {x:g}, {geo['grid_y']:g} · "
                        f"{width:g} x {geo['h']:g}")
            title = title_nodes[k]
            if title is not None:
                if rebuild_titles and kind_of(title) != "text":
                    wb.replace_widget(title["id"], package.get_reference_widget(
                        *TABLE_TITLE_REF, whole_group=False), tab=tab)
                    title = wb._locate(title["id"], tab)[1]
                    done.append(f"title {title['id']} rebuilt from the reference table title")
                put(title, x, geo["title_y"], 400, 48)
                done.append(f"title {title['id']} at {x:g}, {geo['title_y']:g}")
            elif grid_name(grid_nodes[k]):
                r = wb.insert_widget(tab, package.get_reference_widget(
                    *TABLE_TITLE_REF, whole_group=False), x=x, y=geo["title_y"])
                wb.set_text(r["id"], grid_name(grid_nodes[k]))
                done.append(f"new table title {r['id']} {grid_name(grid_nodes[k])!r} (the grid's name)")
            sx = x
            for s in selectors[k]:
                width_s = _style_box(s)[2] if _unit((s.get("style") or {}).get("width")) == "px" \
                    and _style_box(s)[2] >= 176 else 176
                put(s, sx, geo["sel_y"], width_s, 40)
                done.append(f"selector {s['id']} at {sx:g}, {geo['sel_y']:g}")
                sx += width_s + 16
            bx = x + width
            for btn in reversed(button_nodes[k]):
                bx -= BUTTON_W
                put(btn, bx, geo["title_y"] + 8, BUTTON_W, BUTTON_H)
                done.append(f"button {btn['id']} at {bx:g}, {geo['title_y'] + 8:g}")
                bx -= BUTTON_GAP
        rule_y = geo["rule_y"]
        rules = [w for w in wb._widgets(t) if kind_of(w) == "shape"
                 and abs(_style_box(w)[0]) <= TOL and abs(_style_box(w)[2] - canvas_w) <= TOL
                 and abs(_style_box(w)[3] - 25) <= TOL]
        if not any(abs(_style_box(w)[1] - rule_y) <= TOL for w in rules):
            r = wb.insert_widget(tab, package.get_reference_widget(*CLOSING_RULE_REF,
                                                                   whole_group=False),
                                 x=0, y=rule_y)
            if canvas_w != LAPTOP:
                rw = wb._locate(r["id"], tab)[1]
                rw["style"]["width"] = _fmt_px(canvas_w)
                rmi = _mi(rw)
                _set_content_html(rmi, _rewrite_svg_width(_content_html(rmi), LAPTOP, canvas_w))
            done.append(f"rule {r['id']} at y{rule_y:g}")
    used = {geo["rule_y"] for geo in geometry} | {100.0}
    for w in wb._widgets(t):
        _, y, width, hgt = _style_box(w)
        if kind_of(w) == "shape" and abs(width - canvas_w) <= TOL and abs(hgt - 25) <= TOL \
                and not any(abs(y - u) <= TOL for u in used):
            notes.append(f"full-width rule {w['id']} at y{y:g} is not part of the layout: "
                         "remove it if it is obsolete")
    wb._log.append(f"layout {pattern} on tab {wb._tab_title(t)!r}")
    return {"changes": done, "notes": notes}


# Design rules §8, from the 'buttons' reference book (Danger tab: the full pattern)
BUTTON_REFS = {
    "primary": "model000001a0f0110411_0000000",
    "tertiary": "model000001a0f0110409_0000000",
    "danger": "model000001a0f0110406_0000000",
}
DANGER_ICON_REF = "model000001a0f0110407_0000000"   # trash-can 16, under the button
DANGER_DIVIDER_REF = "model000001a0f0110408_0000000"  # 2 x 32, centred in the gap
TITLE_ROW_TOP, BUTTON_W, BUTTON_H, BUTTON_GAP, DANGER_GAP = 28, 160, 32, 16, 32


def _button_role(w: dict) -> Optional[str]:
    mi = _mi(w)
    if kind_of(w) != "actionButton":
        return None
    if mi.get("fillColor") == "color9":
        return "primary"
    if mi.get("fillColor") == "color1" and mi.get("borderColor") == "color9":
        return "tertiary"
    markup = _content_html(mi).lower()
    if mi.get("fillColor") == "transparent" and ("#da1e28" in markup or "rgb(218, 30, 40)" in markup):
        return "danger"  # Red 60 label
    return "other"


def _on_title_row(w: dict) -> bool:
    _, y, _, h = _style_box(w)
    return abs(y - TITLE_ROW_TOP) <= TOL and abs(h - BUTTON_H) <= TOL


def layout_title_row(wb: Workbook, tab) -> Dict[str, list]:
    """
    Design rules §8 placement of the buttons on a tab's title row (top 28):
    160 x 32, 16 apart, tertiaries first, primary last, right edge at 1408
    (Docked 1888); danger first, 32 before the group, its trash-can icon at
    button right - 32 and a 2 x 32 divider centred in the gap. Existing
    order within each role is kept.
    """
    t = wb._tab(tab)
    canvas_w, _ = wb.page_size()
    row = [w for w in wb._widgets(t) if _on_title_row(w) and kind_of(w) == "actionButton"]
    icons = [w for w in wb._widgets(t) if kind_of(w) == "shape" and _style_box(w)[2:] == (16, 16)
             and abs(_style_box(w)[1] - (TITLE_ROW_TOP + 8)) <= TOL]
    dividers = [w for w in wb._widgets(t) if kind_of(w) == "shape" and _style_box(w)[2:] == (2, 32)
                and abs(_style_box(w)[1] - TITLE_ROW_TOP) <= TOL]
    row.sort(key=lambda w: _style_box(w)[0])
    order = {"other": 0, "tertiary": 1, "primary": 2}
    group = sorted((w for w in row if _button_role(w) != "danger"),
                   key=lambda w: order.get(_button_role(w), 0))
    danger = [w for w in row if _button_role(w) == "danger"]
    notes, placed = [], []
    if len(group) > 3:
        notes.append(f"{len(group)} buttons in the group; §8 allows 3 - use a scope selector "
                     "plus one action")
    if len(danger) > 1:
        notes.append("more than one danger button on the title row")
    x = canvas_w - MARGIN
    for w in reversed(group):
        x -= BUTTON_W
        w["style"].update({"left": _fmt_px(x), "top": _fmt_px(TITLE_ROW_TOP),
                           "width": _fmt_px(BUTTON_W), "height": _fmt_px(BUTTON_H)})
        placed.append(f"{_button_role(w)} {w['id']} at x{x:g}")
        x -= BUTTON_GAP
    group_left = x + BUTTON_GAP
    for w in danger[:1]:
        dx = group_left - DANGER_GAP - BUTTON_W
        w["style"].update({"left": _fmt_px(dx), "top": _fmt_px(TITLE_ROW_TOP),
                           "width": _fmt_px(BUTTON_W), "height": _fmt_px(BUTTON_H)})
        placed.append(f"danger {w['id']} at x{dx:g}")
        if icons:
            icons[0]["style"].update({"left": _fmt_px(dx + BUTTON_W - 32),
                                      "top": _fmt_px(TITLE_ROW_TOP + 8)})
        if dividers:
            dividers[0]["style"].update({"left": _fmt_px(group_left - DANGER_GAP / 2 - 1),
                                         "top": _fmt_px(TITLE_ROW_TOP)})
    wb._log.append(f"title row laid out ({len(placed)} buttons)")
    return {"placed": placed, "notes": notes}


def add_button(wb: Workbook, package, tab, label: str, role: str = "tertiary",
               navigation: Optional[dict] = None, x: Optional[float] = None,
               y: Optional[float] = None) -> Dict[str, list]:
    """
    A design rules §8 button built from the 'buttons' reference book, with
    an optional link (paw_workbook.navigation_to_tab / navigation_to_book).
    Without x/y it goes on the title row and the row is laid out again;
    with x/y it is placed there (e.g. a per-grid button). A danger button
    brings its trash-can icon, and its divider on the title row.
    """
    role = role.lower()
    if role not in BUTTON_REFS:
        raise PawError(f"role must be one of {sorted(BUTTON_REFS)}")
    on_row = x is None and y is None
    # on the title row a new button starts at the far right, so the layout puts it
    # last within its role (existing buttons keep their order)
    canvas_w, _ = wb.page_size()
    bx, by = (canvas_w, float(TITLE_ROW_TOP)) if on_row else (float(x or 0), float(y or 0))
    r = wb.insert_widget(tab, package.get_reference_widget("buttons", BUTTON_REFS[role],
                                                           whole_group=False), x=bx, y=by)
    w = wb._locate(r["id"], tab)[1]
    w["style"].update({"width": _fmt_px(BUTTON_W), "height": _fmt_px(BUTTON_H)})
    wb.set_text(r["id"], label)
    mi = _mi(w)
    mi["navigationProperty"] = navigation or False
    mi["runProcessProperty"] = False
    added = [f"{role} button {r['id']} {label!r}"]
    if role == "danger":
        icon = wb.insert_widget(tab, package.get_reference_widget("buttons", DANGER_ICON_REF,
                                                                  whole_group=False),
                                x=bx + BUTTON_W - 32, y=by + 8)
        added.append(f"trash-can icon {icon['id']}")
        # the icon sits under the transparent button (json-guide §5): draw it first
        items = wb._parent_items(wb._tab(tab), w)
        icon_node = wb._locate(icon["id"], tab)[1]
        items.remove(icon_node)
        items.insert(items.index(w), icon_node)
        if on_row:
            div = wb.insert_widget(tab, package.get_reference_widget(
                "buttons", DANGER_DIVIDER_REF, whole_group=False), x=0, y=TITLE_ROW_TOP)
            added.append(f"divider {div['id']}")
    layout = layout_title_row(wb, tab) if on_row else {"placed": [], "notes": []}
    return {"added": added, "placed": layout["placed"], "notes": layout["notes"]}


# ---------------------------------------------------------------------------
# components for new pages (design rules §5, §9, §11, §12 From scratch)
# ---------------------------------------------------------------------------

# KPI card in the Charts book, tab 'KPI': tile at 32, 280; pieces at their offsets
KPI_REF = {
    "tile": ("model000001a0f00d0001_00000000", 0, 0),
    "value": ("model000001a0c4489ec6_00000000", 20, 30),
    "arrow": ("model000001a0f00d03011_000000", 20, 70),
    "delta": ("model000001a0f00d03012_000000", 72, 68),
    "label": ("model000001a0c45b5883_00000000", 15, 2),
}
KPI_W, KPI_H, KPI_PITCH = 232, 120, 264
BAND_SHAPE_REF = ("single-table", "model0000019f606762fc_00000000")  # Gray 10 tile
BAND_TEXT_REF = ("admin-console", "trickadmin0009")                   # 16px Gray 100 text
STATUS_ICON_REF = ("admin-console", "trickadmin0015")
STATUS_TEXT_REF = ("admin-console", "trickadmin0016")


def add_kpi_card(wb: Workbook, package, tab, x: float, y: float, label: str) -> Dict[str, list]:
    """
    A KPI card copied from the Charts book (design rules §11): Gray 10 tile,
    label (12px, UPPERCASE), value, arrow and delta cells at their fixed spots.
    The cells keep the reference query as a placeholder: the value cell is named
    'Connect data: <label>' (a UI pass).
    """
    added, ids = [], {}
    for part, (ref, dx, dy) in KPI_REF.items():
        r = wb.insert_widget(tab, package.get_reference_widget("charts", ref, whole_group=False),
                             x=x + dx, y=y + dy)
        ids[part] = r["id"]
    wb.set_text(ids["label"], label.upper())
    wb.set_name(ids["value"], f"Connect data: {label}")
    wb.set_name(ids["arrow"], f"Connect data: {label} trend icon")
    wb.set_name(ids["delta"], f"Connect data: {label} trend")
    added.append(f"KPI card {label!r} at {x:g}, {y:g}: tile {ids['tile']}, value {ids['value']}")
    return {"added": added, "ids": ids,
            "ui_passes": [f"KPI card {label!r}: connect the value, arrow and delta cells"]}


def add_intro_band(wb: Workbook, package, tab, y: float, text: str, lines: int = 2) -> Dict[str, list]:
    """
    Design rules §12 Text page intro band, used for user instructions: CW wide,
    Gray 10, an 'information' icon 20 Blue 60, 16px text. Height = lines x 24 + 24
    (§5), at least 96.
    """
    canvas_w, _ = wb.page_size()
    cw = canvas_w - 2 * MARGIN
    text_h = lines * 24 + 24
    band_h = max(96, text_h + 24)
    r = wb.insert_widget(tab, package.get_reference_widget(*BAND_SHAPE_REF, whole_group=False),
                         x=MARGIN, y=y)
    band = wb._locate(r["id"], tab)[1]
    band["style"].update({"width": _fmt_px(cw), "height": _fmt_px(band_h)})
    mi = _mi(band)
    svg = _content_html(mi)
    svg = re.sub(r'viewBox="[^"]*"', f'viewBox="0 0 {cw:g} {band_h:g}"', svg)
    svg = re.sub(r'd="M[^"]*"', f'd="M0.5 0.5h{cw - 1:g}v{band_h - 1:g}H0.5z"', svg, count=1)
    _set_content_html(mi, svg)
    wb.set_name(r["id"], "Instructions band")
    text_y = y + (band_h - text_h) / 2
    icon = wb.add_shape(tab, "icon", MARGIN + 16, text_y + 14, 20, 20,
                        svg=package.icon_svg("information", ink="#0f62fe"))
    t = wb.insert_widget(tab, package.get_reference_widget(*BAND_TEXT_REF, whole_group=False),
                         x=MARGIN + 16 + 20 + 8 - 12, y=text_y)
    tw = wb._locate(t["id"], tab)[1]
    tw["style"].update({"width": _fmt_px(cw - 48), "height": _fmt_px(text_h)})
    wb.set_text(t["id"], text)
    wb.set_name(t["id"], "Instructions")
    return {"added": [f"instructions band {r['id']} at y{y:g} ({band_h:g} high)",
                      f"information icon {icon['id']}", f"instructions text {t['id']}"],
            "bottom": y + band_h, "text_id": t["id"]}


def add_status(wb: Workbook, package, tab, x: float, y: float, text: str, name: str) -> Dict[str, list]:
    """A status pair (icon + word, design rules §9) from the admin console book:
    a 16 icon and a 14px text in a 44 box, the icon 18 below the box top (§5)."""
    icon = wb.insert_widget(tab, package.get_reference_widget(*STATUS_ICON_REF, whole_group=False),
                            x=x, y=y + 18)
    t = wb.insert_widget(tab, package.get_reference_widget(*STATUS_TEXT_REF, whole_group=False),
                         x=x + 16 + 8 - 12, y=y)
    tw = wb._locate(t["id"], tab)[1]
    tw["style"].update({"width": _fmt_px(220), "height": _fmt_px(44)})
    wb.set_text(t["id"], text)
    wb.set_name(t["id"], name)
    return {"added": [f"status icon {icon['id']}", f"status text {t['id']} {text!r}"],
            "ids": [icon["id"], t["id"]]}


def set_launcher_tile(wb: Workbook, package, tab, button_ref: str, title: str,
                      description: str, icon: Optional[str] = None,
                      navigation: Optional[dict] = None) -> Dict[str, list]:
    """
    Fill a launcher tile copied from the Launcher book (§12): the tile button's
    title (20px) and description (14px Gray 70) spans, its link, and the icon
    drawn in the Gray 10 tile shape under it (same box). The icon comes from
    PAW-icons.md, Blue 60, 20 px at 16, 16.
    """
    t = wb._tab(tab)
    btn = wb._locate(button_ref, tab)[1]
    mi = _mi(btn)
    markup = _content_html(mi)
    spans = list(re.finditer(r'(<span style="display: block;[^"]*">)([^<]*)(</span>)', markup))
    if len(spans) < 2:
        raise PawError(f"{btn['id']} is not a launcher tile button (title and description spans)")
    for m, text in reversed(list(zip(spans[:2], (title, description)))):
        markup = markup[:m.start(2)] + html_escape(text) + markup[m.end(2):]
    markup = re.sub(r'aria-label="[^"]*"', f'aria-label="{html_escape(title)}"', markup)
    _set_content_html(mi, markup)
    mi["name"] = title
    mi["navigationProperty"] = navigation or False
    done = [f"tile {btn['id']}: {title!r}"]
    if icon:
        box = _style_box(btn)
        shape = next((w for w in wb._widgets(t) if kind_of(w) == "shape"
                      and _style_box(w) == box), None)
        if shape is None:
            raise PawError(f"no tile shape under {btn['id']}")
        body = re.sub(r"^<svg[^>]*>|</svg>$", "", package.icon_svg(icon, ink="#0f62fe")).strip()
        smi = _mi(shape)
        svg, n = re.subn(r'(<g transform="translate\(16 16\) scale\(1\.25\)">).*?(</g>)',
                         lambda m: m.group(1) + body + m.group(2), _content_html(smi), count=1,
                         flags=re.S)
        if not n:
            raise PawError(f"tile shape {shape['id']} has no icon group to replace")
        _set_content_html(smi, svg)
        done.append(f"tile icon {icon!r} in {shape['id']}")
    wb._log.extend(done)
    return {"changes": done}


def html_escape(text: str) -> str:
    import html
    return html.escape(text, quote=True)


def add_nav_row(wb: Workbook, package, tab, y: float) -> Dict[str, list]:
    """
    One button per tab, left to right in tab order, 160 x 32, 16 apart: the
    current tab primary (no link), the others tertiary with a link to their tab.
    Not in the design package, which navigates from the PAW application panel:
    a deliberate exception the consultant asked for.
    """
    from paw_mcp.paw_workbook import navigation_to_tab
    current = wb._tab(tab)
    added = []
    for i, t in enumerate(wb._tabs()):
        x = MARGIN + i * (BUTTON_W + BUTTON_GAP)
        if t is current:
            out = add_button(wb, package, tab, wb._tab_title(t), role="primary", x=x, y=y)
        else:
            out = add_button(wb, package, tab, wb._tab_title(t), role="tertiary",
                             navigation=navigation_to_tab(t["id"], wb._tab_title(t)), x=x, y=y)
        added += out["added"]
    if MARGIN + len(wb._tabs()) * (BUTTON_W + BUTTON_GAP) - BUTTON_GAP > wb.page_size()[0] - MARGIN:
        raise PawError("too many tabs for one navigation row")
    return {"added": added}


def _first_button_id(package) -> str:
    for line in package.reference_summary("buttons").splitlines():
        parts = line.split()
        if len(parts) > 1 and parts[1] == "actionButton":
            return parts[0]
    raise PawError("no actionButton in the 'buttons' reference book")
