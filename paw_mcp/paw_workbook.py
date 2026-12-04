"""
paw_workbook.py — safe, cosmetic editing of IBM Planning Analytics Workspace
workbook JSON exports.

Design rules baked in:
  * `queryState` (base64 zip) is NEVER parsed or rewritten. It rides along as an
    opaque string. This is what keeps the whole module low-risk.
  * Live widgets (cube views, selectors, data players) are read-only by default,
    because they are entangled with `sync.values` and `pageContext`.
  * There is no text widget in this format. Every label is an inert
    `actionButton`, so add_text() and add_button() share one emitter.

Typical use:
    wb = Workbook.open("export.json")
    wb.list_widgets(tab=0)
    wb.move_widget("Key Risks", dx=20)
    wb.set_color("Key Risks", fill="#EAF5FA")
    print(wb.diff())
    wb.save("export_edited.json")
"""

from __future__ import annotations

import copy
import html
import json
import os
import random
import re
import string
import uuid
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from paw_mcp import protect

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

# Fallback canvas when a book has no layout.pageSize. Laptop size from the PAW
# design rules; every real book carries its own pageSize, which wins.
DEFAULT_PAGE_W, DEFAULT_PAGE_H = 1440, 1440

FONT_CLASS = "rt_fontFamilyIBMPlexSans-Regular"  # the design package's type face

SHAPE_SVG = {
    "shapesSquare": (
        '<svg xmlns="http://www.w3.org/2000/svg" version="1.1"  class="staticContent" '
        'height="100%" width="100%" preserveAspectRatio="none"  viewBox="0 0 100 100">'
        '<path xmlns="http://www.w3.org/2000/svg" vector-effect="non-scaling-stroke" '
        'd="M0 0h100v100H0z"/></svg>'
    ),
    "shapesLine": (
        '<svg xmlns="http://www.w3.org/2000/svg" version="1.1"  class="staticContent" '
        'height="100%" width="100%" preserveAspectRatio="none"  viewBox="0 0 100 100">'
        '<g xmlns="http://www.w3.org/2000/svg" vector-effect="non-scaling-stroke">'
        '<path stroke="currentColor" stroke-width="3" vector-effect="non-scaling-stroke" '
        'd="M0 50h100"{DASH}/>'
        '<path style="fill:none!important;stroke:none!important;pointer-events:all!important" '
        'vector-effect="non-scaling-stroke" d="M0 30h100v40H0z"/></g></svg>'
    ),
}

THEME_COLORS = {
    "transparent", "grayShade1",
    *(f"color{i}" for i in range(1, 40)),
}


class PawError(Exception):
    pass


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _px(v: Any) -> float:
    """'1099.9921875px' -> 1099.9921875 ; also tolerates ints/floats."""
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    m = re.match(r"^\s*(-?[\d.]+)", str(v))
    return float(m.group(1)) if m else 0.0


def _fmt_num(v: float, unit: str = "px") -> str:
    """Round to 2dp and drop trailing zeros, matching the file's loose style."""
    s = f"{round(float(v), 2):.2f}".rstrip("0").rstrip(".")
    return f"{s or '0'}{unit}"


def _fmt_px(v: float) -> str:
    """px-only formatter, for widgets minted fresh (no prior unit to preserve)."""
    return _fmt_num(v, "px")


def _unit(v: Any) -> str:
    """
    Unit suffix of a style value: '5.32px' -> 'px', '5.32%' -> '%'.
    Real exports mix conventions - some ship px, others percentages of the
    page - so editing an existing widget must preserve whichever one it
    already uses rather than assuming px. Defaults to 'px' for a bare
    number or a missing value, matching _px()'s own default assumption.
    """
    if v is None:
        return "px"
    m = re.match(r"^\s*-?[\d.]+([A-Za-z%]*)", str(v))
    unit = m.group(1) if m else ""
    return unit or "px"


def _axis_px(v: Any, page_dim: float) -> float:
    """
    Resolve a style value to page pixels regardless of its unit, for
    comparisons against the page's own px dimensions (e.g. overflow checks).
    '%' is a percentage of page_dim; anything else is already treated as px.
    """
    if v is None:
        return 0.0
    if _unit(v) == "%":
        return _px(v) / 100.0 * page_dim
    return _px(v)


def _rand_token(n: int = 11) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(random.choice(alphabet) for _ in range(n))


def mint_id(style: str = "content") -> str:
    """
    Both conventions appear in real exports:
      'content' + uuid4          (safest, guaranteed unique)
      'model' + 16hex + _ + 8hex (PAW designer style)
    """
    if style == "model":
        return f"model{uuid.uuid4().hex[:16]}_{uuid.uuid4().hex[:8]}"
    return f"content{uuid.uuid4()}"


def _mi(widget: dict) -> dict:
    """features.Models_internal, or {}."""
    return (widget.get("features") or {}).get("Models_internal") or {}


def _content_html(mi: dict) -> str:
    """
    A widget's HTML/SVG markup. Buttons and shapes keep it as a plain string;
    text widgets keep it under content.translationTable.Default. Anything else
    (cube viewers, selectors, images) has no markup and gives ''.
    """
    c = mi.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, dict):
        d = (c.get("translationTable") or {}).get("Default")
        return d if isinstance(d, str) else ""
    return ""


def _set_content_html(mi: dict, markup: str) -> None:
    """Write markup back in the same shape it was read from."""
    c = mi.get("content")
    if isinstance(c, dict) and isinstance((c.get("translationTable") or {}).get("Default"), str):
        c["translationTable"]["Default"] = markup
    else:
        mi["content"] = markup


def _name_of(widget: dict) -> str:
    n = _mi(widget).get("name")
    if isinstance(n, dict):
        tt = n.get("translationTable") or {}
        return tt.get("Default", "")
    return n or ""


def _button_text(widget: dict) -> Optional[str]:
    """Pull the visible <p> text out of a Summernote content blob."""
    content = _content_html(_mi(widget))
    if not content:
        return None
    m = re.search(r"<p[^>]*>(.*?)</p>", content, re.S)
    if not m:
        return None
    txt = re.sub(r"<[^>]+>", "", m.group(1))
    return html.unescape(txt).replace("\xa0", " ").strip()


def kind_of(widget: dict) -> str:
    """image | shape | text | actionButton | live:<visId> | group | templateIndicator | unknown"""
    if widget.get("type") in ("templateIndicator", "group"):
        return widget["type"]
    mi = _mi(widget)
    t = mi.get("type")
    if t == "live":
        return f"live:{mi.get('visId', '?')}"
    return t or "unknown"


def is_live(widget: dict) -> bool:
    return kind_of(widget).startswith("live")


# ---------------------------------------------------------------------------
# colour resolution
# ---------------------------------------------------------------------------

def _resolve_color(token: str, palette: List[str]) -> Tuple[str, Optional[str]]:
    """
    Returns (class_name, hex_to_register_or_None).

    '#BDDDEF' / 'BDDDEF' -> ('customColorBDDDEF', '#BDDDEF')
    'color15'            -> ('color15', None)
    'transparent'        -> ('transparent', None)

    Palette matching is case-insensitive so we reuse the existing entry's exact
    casing (the file contains both '#BDDDEF' and '#cacaca').
    """
    if token is None:
        raise PawError("color token is None")
    tok = str(token).strip()
    # The design package names fills by their CSS class ('fill-color9',
    # 'border-color9'); the widget property holds the bare class ('color9').
    tok = re.sub(r"^(fill|border)-", "", tok)

    if tok in THEME_COLORS or tok.startswith("customColor"):
        return tok, None

    if not tok.startswith("#"):
        if re.fullmatch(r"[0-9A-Fa-f]{6}", tok):
            tok = "#" + tok
        else:
            # unknown theme class — pass through, validate() will flag it
            return tok, None

    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", tok):
        raise PawError(f"bad colour {token!r}; expected #RRGGBB or a theme class")

    for existing in palette:
        if existing.lower() == tok.lower():
            return "customColor" + existing.lstrip("#"), None
    return "customColor" + tok.lstrip("#"), tok


def _rewrite_svg_classes(content: str, fill: Optional[str], border: Optional[str]) -> str:
    """
    Some shapes bake the colour into the inline SVG class attribute
    (e.g. class="staticContent fill-transparent border-color13"), others rely on
    the property alone. Only rewrite classes that are actually present.
    """
    if not content:
        return content
    if fill:
        content = re.sub(r"(?<![\w-])fill-[A-Za-z0-9]+", f"fill-{fill}", content)
    if border:
        content = re.sub(r"(?<![\w-])border-[A-Za-z0-9]+", f"border-{border}", content)
    return content


# ---------------------------------------------------------------------------
# content emitters
# ---------------------------------------------------------------------------

def _make_button_content(widget_id: str, text: str, font_size: int,
                         bold: bool, align: str, fill_cls: str,
                         border_cls: str, radius: int) -> str:
    """
    Emit the Summernote blob. Three things must agree with each other and with
    Models_internal.name: the <p> text, the aria-label, and the {id}Editable id.
    """
    esc = html.escape(text, quote=True)
    inner = f'<b>{esc}</b>' if bold else esc
    span = (f'<span class="{FONT_CLASS}" style="font-size: {int(font_size)}px;">'
            f'{inner}</span>')
    tooltip_id = f"__carbon-tooltip-trigger_{_rand_token()}"
    return (
        f'<div class="staticContent fill-{fill_cls} border-{border_cls} textFillNoScroll" '
        f'dir="auto" style="border-radius: {int(radius)}px;">'
        '<div class="summernote" style="display: none;"></div>'
        '<div class="note-editor"><div class="note-dropzone">  '
        '<div class="note-dropzone-message"></div></div>'
        '<div class="note-editing-area"><div class="note-handle">'
        '<div class="note-control-selection">'
        '<div class="note-control-selection-bg"></div>'
        '<div class="note-control-holder note-control-nw"></div>'
        '<div class="note-control-holder note-control-ne"></div>'
        '<div class="note-control-holder note-control-sw"></div>'
        '<div class="note-control-sizing note-control-se"></div>'
        '<div class="note-control-selection-info"></div></div></div>'
        f'<div class="note-editable" contenteditable="false" id="{widget_id}Editable">'
        '<span class="textFitted responsiveColor responsiveFontSize responsiveFontFamily" '
        'style="" data-inner-margins="0px 0px 0px 0px">'
        f'<p style="text-align: {align};">{span}</p>'
        '</span></div></div></div>'
        '<div class="tooltipContainer" style="position: absolute;">'
        '<div class="pa--custom-tooltip-placeholder">'
        f'<div id="{tooltip_id}" class="bx--tooltip__label" role="button" '
        f'tabindex="0" aria-expanded="false" aria-label="{esc}"></div>'
        '</div></div>'
        '<div class="tooltipContainer" style="position: absolute;"></div></div>'
    )


def _navigation(immediately: dict) -> dict:
    """A button link in the shape current PAW writes (seen in a PAW 3210 export)."""
    return {
        "navigationEnabled": True,
        "navigationMode": "immediately",
        "immediately": immediately,
        "onSuccess": {"type": "", "content": {}},
        "onFailure": {"type": "", "content": {}},
        "loading": False,
        "info": [],
    }


def navigation_to_tab(tab_id: str, tab_title: str) -> dict:
    """Link that opens a tab of the same book."""
    return _navigation({"type": "tabThisbook",
                        "content": {"thisBookTab": {"label": tab_title, "value": tab_id}}})


def navigation_to_book(book_id: str, book_name: str, path: str, tab_id: str, tab_name: str,
                       pass_context: bool = True, refresh_target: bool = True) -> dict:
    """Link that opens a tab of another book (PAW asset id + its path)."""
    return _navigation({"type": "tabOtherBook", "content": {
        "bookId": book_id, "tabId": tab_id, "tabName": tab_name, "bookName": book_name,
        "path": path, "passContext": bool(pass_context), "refreshTarget": bool(refresh_target)}})


def _reid_content(content: str, new_id: str) -> str:
    """Rewrite embedded DOM ids after a clone so they stay unique."""
    if not content:
        return content
    content = re.sub(r'id="[^"]*Editable"', f'id="{new_id}Editable"', content)
    content = re.sub(r'id="__carbon-tooltip-trigger_[^"]*"',
                     f'id="__carbon-tooltip-trigger_{_rand_token()}"', content)
    return content


# ---------------------------------------------------------------------------
# main class
# ---------------------------------------------------------------------------

class Workbook:
    def __init__(self, doc: dict, path: Optional[str] = None):
        self.doc = doc
        self.path = path
        self._log: List[str] = []
        # Issues already present on load. Real exports ship with some — PAW's
        # own duplicate-widget function does not remint tooltip DOM ids — so we
        # only hard-fail on problems THIS session introduced.
        self._baseline: set = set()
        self._baseline = {i["msg"] for i in self.validate()}
        # What the design package says must never change (queries, data,
        # IDs), captured as pulled, so every later check compares against it.
        self.baseline_snapshot = protect.snapshot(doc)

    # -- io ----------------------------------------------------------------

    @classmethod
    def open(cls, path: str) -> "Workbook":
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        if "layout" not in doc:
            raise PawError("no 'layout' key — is this a PAW workbook export?")
        return cls(doc, path)

    def save(self, path: Optional[str] = None, backup: bool = True,
             allow_errors: bool = False) -> str:
        issues = self.validate()
        new_errs = [i for i in issues
                    if i["level"] == "error" and i.get("new")]
        if new_errs and not allow_errors:
            raise PawError(
                "these errors were introduced by this session's edits "
                "(pre-existing ones are ignored):\n"
                + "\n".join("  - " + e["msg"] for e in new_errs)
                + "\n  Fix them, or pass allow_errors=True to save anyway.")
        out = path or self.path
        if not out:
            raise PawError("no output path")
        if backup and os.path.exists(out):
            with open(out, "r", encoding="utf-8") as fh:
                prior = fh.read()
            with open(out + ".bak", "w", encoding="utf-8") as fh:
                fh.write(prior)
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(self.doc, fh, indent=4, ensure_ascii=False)
        return out

    def diff(self) -> List[str]:
        """Human-readable log of pending changes. Review this before save()."""
        return list(self._log)

    # -- navigation --------------------------------------------------------

    def _tabs(self) -> List[dict]:
        return [t for t in self.doc["layout"].get("items", [])
                if t.get("type") == "container"]

    def _page(self, tab: dict) -> dict:
        for child in tab.get("items", []):
            if child.get("type") == "genericPage":
                return child
        raise PawError(f"tab {tab.get('id')} has no genericPage")

    def _tab(self, ref: Any) -> dict:
        tabs = self._tabs()
        if isinstance(ref, int):
            if not 0 <= ref < len(tabs):
                raise PawError(f"tab index {ref} out of range (0..{len(tabs)-1})")
            return tabs[ref]
        s = str(ref)
        for t in tabs:
            if t.get("id") == s:
                return t
        hits = [t for t in tabs
                if (t.get("title", {}).get("translationTable", {})
                     .get("Default", "").lower() == s.lower())]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise PawError(f"tab title {s!r} is ambiguous")
        raise PawError(f"no tab matching {ref!r}")

    def _widgets(self, tab: dict) -> List[dict]:
        """Top-level widgets of a tab, groups included as single items."""
        return [w for w in self._page(tab).get("items", [])
                if w.get("type") != "templateIndicator"]

    def _iter_widgets(self, tab: dict) -> Iterator[Tuple[dict, Optional[dict]]]:
        """
        Every widget on a tab, in draw order, including those inside groups
        (the design package uses groups for the Home link and KPI cards).
        Yields (widget, enclosing group or None); groups themselves are
        yielded too. A group's children are positioned in % of the group.
        """
        def walk(items, group):
            for w in items:
                if w.get("type") == "templateIndicator":
                    continue
                yield w, group
                if w.get("type") == "group":
                    yield from walk(w.get("items", []), w)
        yield from walk(self._page(tab).get("items", []), None)

    def _parent_items(self, tab: dict, widget: dict) -> List[dict]:
        """The items[] list that holds 'widget': the page's, or its group's."""
        for w, group in self._iter_widgets(tab):
            if w is widget:
                return (group or self._page(tab)).setdefault("items", [])
        raise PawError(f"{widget.get('id')} is not on tab {tab.get('id')}")

    def page_size(self) -> Tuple[float, float]:
        """The book's canvas (layout.pageSize), in px."""
        ps = self.doc.get("layout", {}).get("pageSize") or {}
        return (float(ps.get("width") or DEFAULT_PAGE_W),
                float(ps.get("height") or DEFAULT_PAGE_H))

    def _label_of(self, w: dict) -> str:
        return _button_text(w) or _name_of(w) or ""

    def _locate(self, ref: Any, tab: Any = None) -> Tuple[dict, dict, int]:
        """
        Resolve a widget reference to (tab, widget, index_in_items).

        Accepted forms:
            'contentdc96...'            widget id (always unique, always safe)
            'Key Risks'                 label, searched across every tab
            'Settings:Key Risks'        label scoped to one tab
            '1:Key Risks'               same, by tab index
            '0:3'                       tab index : widget index
        Or pass tab= to scope any of the label forms.

        Labels repeat across tabs in real workbooks (Settings is typically a
        fork of the main tab), so scoping is the normal case, not the exception.
        """
        s = str(ref).strip()
        scope: Optional[dict] = self._tab(tab) if tab is not None else None

        # 'tabref:rest' — only if the left side really resolves to a tab, so
        # labels that happen to contain a colon still work.
        if scope is None and ":" in s:
            left, right = s.rsplit(":", 1)
            try:
                cand = self._tab(int(left.strip()) if left.strip().isdigit()
                                 else left.strip())
            except PawError:
                cand = None
            if cand is not None:
                scope, s = cand, right.strip()

        # positional index within a scoped tab
        if scope is not None and s.isdigit():
            ws = self._widgets(scope)
            i = int(s)
            if not 0 <= i < len(ws):
                raise PawError(f"widget index {i} out of range on tab "
                               f"{self._tab_index(scope)} (0..{len(ws)-1})")
            return scope, ws[i], self._page(scope)["items"].index(ws[i])

        search = [scope] if scope is not None else self._tabs()

        # id wins, and is unique document-wide; group children are searched too
        for t in search:
            for w, _group in self._iter_widgets(t):
                if w.get("id") == s:
                    return t, w, self._parent_items(t, w).index(w)

        hits = [(t, w) for t in search for w, _group in self._iter_widgets(t)
                if w.get("type") != "group" and self._label_of(w).lower() == s.lower()]

        if len(hits) == 1:
            t, w = hits[0]
            return t, w, self._parent_items(t, w).index(w)

        if len(hits) > 1:
            lines = []
            for t, w in hits:
                ti = self._tab_index(t)
                title = t.get("title", {}).get("translationTable", {}).get("Default", "")
                st = w.get("style", {})
                lines.append(f"    tab {ti} ({title}) at "
                             f"({_px(st.get('left')):.0f},{_px(st.get('top')):.0f})  "
                             f"{w['id']}")
            same_tab = len({id(t) for t, _ in hits}) == 1
            if same_tab:
                t0 = hits[0][0]
                advice = (f"  All on tab {self._tab_index(t0)} — scoping won't help. "
                          f"Use one of the ids above.")
            else:
                title0 = (hits[0][0].get("title", {}).get("translationTable", {})
                          .get("Default", ""))
                advice = (f"  Scope it — e.g. \"{self._tab_index(hits[0][0])}:{s}\" "
                          f"or tab={title0!r} — or pass the id.")
            raise PawError(
                f"label {s!r} matches {len(hits)} widgets:\n"
                + "\n".join(lines) + "\n" + advice
            )

        where = (f" on tab {self._tab_index(scope)}" if scope is not None else "")
        raise PawError(f"no widget matching {ref!r}{where}")

    def _tab_index(self, tab: dict) -> int:
        return self._tabs().index(tab)

    # -- read --------------------------------------------------------------

    def list_tabs(self) -> List[dict]:
        out = []
        sync = (self.doc.get("sync") or {}).get("values") or {}
        for i, t in enumerate(self._tabs()):
            out.append({
                "index": i,
                "id": t.get("id"),
                "title": t.get("title", {}).get("translationTable", {}).get("Default", ""),
                "widgets": len(self._widgets(t)),
                "sync_entries": len(sync.get(f"sheet_{t.get('id')}", [])),
            })
        return out

    def list_widgets(self, tab: Any = None, kind: Optional[str] = None) -> List[dict]:
        tabs = self._tabs() if tab is None else [self._tab(tab)]
        rows = []
        for t in tabs:
            for z, (w, group) in enumerate(self._iter_widgets(t)):
                k = kind_of(w)
                if kind and not k.startswith(kind):
                    continue
                st = w.get("style", {})
                rows.append({
                    "tab": self._tab_index(t),
                    "z": z,
                    "id": w.get("id"),
                    "kind": k,
                    "group": group.get("id") if group else None,
                    "label": _button_text(w) or _name_of(w) or "",
                    "x": _px(st.get("left")), "y": _px(st.get("top")),
                    "w": _px(st.get("width")), "h": _px(st.get("height")),
                    "unit": _unit(st.get("left")),
                    "live": is_live(w),
                    "ref": w.get("id"),
                })
        return rows

    def find_widgets(self, label: str) -> List[dict]:
        """Every widget whose label matches, with an unambiguous ref for each.
        Use this when a bare label raises an ambiguity error."""
        out = []
        for t in self._tabs():
            ti = self._tab_index(t)
            title = t.get("title", {}).get("translationTable", {}).get("Default", "")
            for w, _group in self._iter_widgets(t):
                if self._label_of(w).lower() == str(label).strip().lower():
                    st = w.get("style", {})
                    out.append({"tab": ti, "tab_title": title, "id": w["id"],
                                "kind": kind_of(w),
                                "x": _px(st.get("left")), "y": _px(st.get("top")),
                                "ref": w["id"]})
        return out

    def describe_widget(self, ref: Any, tab: Any = None) -> dict:
        tab, w, idx = self._locate(ref, tab)
        mi = _mi(w)
        info = {
            "id": w.get("id"),
            "tab": self._tab_index(tab),
            "z": idx,
            "kind": kind_of(w),
            "label": _button_text(w) or _name_of(w) or "",
            "live": is_live(w),
            "style": w.get("style", {}),
            "fillColor": mi.get("fillColor"),
            "borderColor": mi.get("borderColor"),
            "subType": mi.get("subType"),
            "navigation": mi.get("navigationProperty"),
            "runsProcess": bool(mi.get("runProcessProperty")),
        }
        if info["runsProcess"]:
            rp = mi["runProcessProperty"]
            if isinstance(rp, dict):
                info["process"] = rp.get("selectedProcess")
        if w.get("type") == "group":
            info["children"] = [c.get("id") for c in w.get("items", [])]
        markup = _content_html(mi)
        if markup:
            info["text"] = self._label_of(w)
        return info

    def get_palette(self) -> dict:
        pal = self._palette()
        used = set()
        for t in self._tabs():
            for w, _group in self._iter_widgets(t):
                mi = _mi(w)
                for key in ("fillColor", "borderColor"):
                    if mi.get(key):
                        used.add(mi[key])
        return {"custom_hex": pal, "classes_in_use": sorted(used)}

    def _palette(self) -> List[str]:
        return (self.doc.setdefault("properties", {})
                    .setdefault("customColors", {})
                    .setdefault("colors", []))

    # -- layout ------------------------------------------------------------

    def move_widget(self, ref: Any, x: float = None, y: float = None,
                    dx: float = 0, dy: float = 0, tab: Any = None) -> dict:
        _t, w, _ = self._locate(ref, tab)
        st = w.setdefault("style", {})
        lu, tu = _unit(st.get("left")), _unit(st.get("top"))
        nx = _px(st.get("left")) + dx if x is None else float(x)
        ny = _px(st.get("top")) + dy if y is None else float(y)
        st["left"], st["top"] = _fmt_num(nx, lu), _fmt_num(ny, tu)
        self._log.append(f"move {w['id']} -> ({nx:.2f}{lu},{ny:.2f}{tu})")
        return {"id": w["id"], "x": nx, "y": ny, "unit": {"x": lu, "y": tu}}

    def resize_widget(self, ref: Any, w: float = None, h: float = None,
                      tab: Any = None) -> dict:
        _t, wid, _ = self._locate(ref, tab)
        st = wid.setdefault("style", {})
        if w is not None:
            st["width"] = _fmt_num(w, _unit(st.get("width")))
        if h is not None:
            st["height"] = _fmt_num(h, _unit(st.get("height")))
        self._log.append(f"resize {wid['id']} -> {st.get('width')}x{st.get('height')}")
        return {"id": wid["id"], "w": _px(st.get("width")), "h": _px(st.get("height"))}

    def _require_uniform_unit(self, items: List[dict], *keys: str) -> None:
        """
        Positions are only comparable numerically if they share a unit -
        mixing e.g. '%' and 'px' silently produces nonsense geometry. Real
        exports are consistent within a tab, so this should only ever fire
        on a genuinely mismatched set of refs.
        """
        for key in keys:
            units = {_unit(w["style"].get(key)) for w in items}
            if len(units) > 1:
                raise PawError(
                    f"widgets mix units on '{key}' ({sorted(units)}) - "
                    "can't align/distribute values in different units")

    def align_widgets(self, refs: Iterable[Any], edge: str,
                      tab: Any = None) -> List[dict]:
        items = [self._locate(r, tab)[1] for r in refs]
        if len(items) < 2:
            raise PawError("align needs at least 2 widgets")
        self._require_uniform_unit(items, "left", "top", "width", "height")
        lu = _unit(items[0]["style"].get("left"))
        tu = _unit(items[0]["style"].get("top"))
        box = [(_px(w["style"].get("left")), _px(w["style"].get("top")),
                _px(w["style"].get("width")), _px(w["style"].get("height")))
               for w in items]
        if edge == "left":
            tgt = min(b[0] for b in box)
            for w in items: w["style"]["left"] = _fmt_num(tgt, lu)
        elif edge == "right":
            tgt = max(b[0] + b[2] for b in box)
            for w, b in zip(items, box): w["style"]["left"] = _fmt_num(tgt - b[2], lu)
        elif edge == "top":
            tgt = min(b[1] for b in box)
            for w in items: w["style"]["top"] = _fmt_num(tgt, tu)
        elif edge == "bottom":
            tgt = max(b[1] + b[3] for b in box)
            for w, b in zip(items, box): w["style"]["top"] = _fmt_num(tgt - b[3], tu)
        elif edge == "hcenter":
            tgt = sum(b[0] + b[2] / 2 for b in box) / len(box)
            for w, b in zip(items, box): w["style"]["left"] = _fmt_num(tgt - b[2] / 2, lu)
        elif edge == "vcenter":
            tgt = sum(b[1] + b[3] / 2 for b in box) / len(box)
            for w, b in zip(items, box): w["style"]["top"] = _fmt_num(tgt - b[3] / 2, tu)
        else:
            raise PawError("edge must be left|right|top|bottom|hcenter|vcenter")
        self._log.append(f"align {len(items)} widgets to {edge}")
        return [{"id": w["id"], "x": _px(w["style"]["left"]),
                 "y": _px(w["style"]["top"])} for w in items]

    def distribute_widgets(self, refs: Iterable[Any], axis: str = "h",
                           gap: Optional[float] = None,
                           tab: Any = None) -> List[dict]:
        items = [self._locate(r, tab)[1] for r in refs]
        if len(items) < 3 and gap is None:
            raise PawError("distribute needs 3+ widgets, or an explicit gap")
        key = "left" if axis == "h" else "top"
        dim = "width" if axis == "h" else "height"
        self._require_uniform_unit(items, key, dim)
        ku = _unit(items[0]["style"].get(key))
        items.sort(key=lambda w: _px(w["style"].get(key)))
        start = _px(items[0]["style"].get(key))
        if gap is None:
            end = _px(items[-1]["style"].get(key)) + _px(items[-1]["style"].get(dim))
            total = sum(_px(w["style"].get(dim)) for w in items)
            gap = (end - start - total) / (len(items) - 1)
        pos = start
        for w in items:
            w["style"][key] = _fmt_num(pos, ku)
            pos += _px(w["style"].get(dim)) + gap
        self._log.append(f"distribute {len(items)} widgets on {axis} (gap {gap:.1f})")
        return [{"id": w["id"], key: _px(w["style"][key])} for w in items]

    def reorder_widget(self, ref: Any, where: str = None,
                       before: Any = None, after: Any = None,
                       tab: Any = None) -> dict:
        """z-order == index in the parent items[] (the page's, or the group's).
        Later index draws on top."""
        tab, w, idx = self._locate(ref, tab)
        items = self._parent_items(tab, w)
        items.pop(idx)
        if where == "front":
            items.append(w)
        elif where == "back":
            first = next((i for i, x in enumerate(items)
                          if x.get("type") != "templateIndicator"), 0)
            items.insert(first, w)
        elif before is not None:
            _, target, _ = self._locate(before, tab)
            items.insert(items.index(target), w)
        elif after is not None:
            _, target, _ = self._locate(after, tab)
            items.insert(items.index(target) + 1, w)
        else:
            items.insert(idx, w)
            raise PawError("specify where='front'|'back' or before=/after=")
        self._log.append(f"reorder {w['id']} ({where or 'relative'})")
        return {"id": w["id"], "z": items.index(w)}

    # -- style -------------------------------------------------------------

    def add_palette_color(self, hex_color: str) -> List[str]:
        pal = self._palette()
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", hex_color):
            raise PawError("expected #RRGGBB")
        if not any(c.lower() == hex_color.lower() for c in pal):
            pal.append(hex_color)
            self._log.append(f"palette += {hex_color}")
        return pal

    def set_color(self, ref: Any, fill: str = None, border: str = None,
                  dash: str = None, tab: Any = None) -> dict:
        """
        Sets the colour properties AND rewrites any fill-*/border-* classes
        baked into that widget's inline SVG. Skipping the second step is the
        classic silent no-op on shapes that carry their colour in the markup.
        """
        _t, w, _ = self._locate(ref, tab)
        mi = _mi(w)
        if not mi:
            raise PawError(f"{w['id']} has no Models_internal")
        pal = self._palette()
        fcls = bcls = None

        if fill is not None:
            fcls, new_hex = _resolve_color(fill, pal)
            if new_hex:
                self.add_palette_color(new_hex)
            mi["fillColor"] = fcls
        if border is not None:
            bcls, new_hex = _resolve_color(border, pal)
            if new_hex:
                self.add_palette_color(new_hex)
            mi["borderColor"] = bcls
        if dash is not None:
            mi["dashStyle"] = dash

        markup = _content_html(mi)
        if markup:
            markup = _rewrite_svg_classes(markup, fcls, bcls)
            if dash is not None and "stroke-dasharray" in markup:
                markup = re.sub(r'stroke-dasharray="[^"]*"', f'stroke-dasharray="{dash}"', markup)
            _set_content_html(mi, markup)

        self._log.append(f"colour {w['id']} fill={fcls} border={bcls}")
        return {"id": w["id"], "fillColor": mi.get("fillColor"),
                "borderColor": mi.get("borderColor")}

    def set_text(self, ref: Any, text: str, tab: Any = None) -> dict:
        """
        Replaces the innermost text of the first line (<p>) of a text or button
        widget, keeping its spans and styling (design package: replace the
        innermost text only). Keeps the aria-label and Models_internal.name
        in agreement.
        """
        _t, w, _ = self._locate(ref, tab)
        mi = _mi(w)
        if mi.get("type") not in ("actionButton", "text"):
            raise PawError(f"{w['id']} is {kind_of(w)}, not a text/button widget")
        esc = html.escape(text, quote=True)
        c = _content_html(mi)
        c = re.sub(r"(<p[^>]*>)(.*?)(</p>)",
                   lambda m: m.group(1) + re.sub(
                       r">([^<>]*)<",
                       lambda inner: f">{esc}<" if inner.group(1).strip() else inner.group(0),
                       m.group(2), count=1) + m.group(3),
                   c, count=1, flags=re.S)
        c = re.sub(r'aria-label="[^"]*"', f'aria-label="{esc}"', c)
        _set_content_html(mi, c)
        if isinstance(mi.get("name"), dict):
            mi["name"].setdefault("translationTable", {})["Default"] = text
        else:
            mi["name"] = text
        self._log.append(f"text {w['id']} -> {text!r}")
        return {"id": w["id"], "text": text}

    # -- create ------------------------------------------------------------

    def _new_widget(self, tab: dict, x, y, w, h, mi: dict,
                    wid: Optional[str] = None, rotate: float = 0) -> dict:
        wid = wid or self.mint_unique_id()
        mi["id"] = wid
        style = {"top": _fmt_px(y), "left": _fmt_px(x),
                 "width": _fmt_px(w), "height": _fmt_px(h)}
        node = {"id": wid, "style": style, "type": "widget",
                "relatedLayouts": "", "features": {"Models_internal": mi}}
        if rotate:
            style["transform"] = f"rotate( {rotate}deg )"
            style["-webkit-transform"] = f"rotate( {rotate}deg )"
            node["properties"] = {"transform": style["transform"],
                                  "-webkit-transform": style["transform"]}
        self._page(tab)["items"].append(node)
        return node

    def add_shape(self, tab: Any, subtype: str, x: float, y: float,
                  w: float, h: float, fill: str = "transparent",
                  border: str = "transparent", dash: str = None,
                  rotate: float = 0, svg: str = None) -> dict:
        tab_node = self._tab(tab)
        if svg is None:
            if subtype not in SHAPE_SVG:
                raise PawError(f"unknown subtype {subtype!r}; "
                               f"known: {sorted(SHAPE_SVG)} (or pass svg=)")
            svg = SHAPE_SVG[subtype]
            svg = svg.replace("{DASH}", f' stroke-dasharray="{dash}"' if dash else "")
        pal = self._palette()
        fcls, nh = _resolve_color(fill, pal)
        if nh: self.add_palette_color(nh)
        bcls, nh = _resolve_color(border, pal)
        if nh: self.add_palette_color(nh)
        mi = {"fillColor": fcls, "borderColor": bcls, "visTypeLocked": True,
              "name": subtype.replace("shapes", ""), "subType": subtype,
              "type": "shape", "content": _rewrite_svg_classes(svg, fcls, bcls)}
        if dash:
            mi["dashStyle"] = dash
        node = self._new_widget(tab_node, x, y, w, h, mi, rotate=rotate)
        self._log.append(f"add shape {subtype} {node['id']} on tab {self._tab_index(tab_node)}")
        return {"id": node["id"], "kind": "shape", "subType": subtype}

    def _add_button_like(self, tab: Any, text: str, x, y, w, h,
                         font_size: int, bold: bool, align: str,
                         nav: Any, run_process: Optional[str],
                         fill: str, border: str, radius: int) -> dict:
        tab_node = self._tab(tab)
        wid = self.mint_unique_id()
        pal = self._palette()
        fcls, nh = _resolve_color(fill, pal)
        if nh: self.add_palette_color(nh)
        bcls, nh = _resolve_color(border, pal)
        if nh: self.add_palette_color(nh)

        nav_prop: Any = False
        if nav is not None:
            target = self._tab(nav)
            nav_prop = navigation_to_tab(target.get("id"), self._tab_title(target))

        proc_prop: Any = False
        if run_process:
            # Minimal skeleton. Parameters (savedRowsStates) are process-specific;
            # clone an existing runner button if you need them prefilled.
            proc_prop = {
                "selectedProcess": run_process,
                "savedRowsStates": [],
                "refreshChecked": True,
                "isRunProcessToggled": True,
                "secondClickSelected": "sc_cancel_default",
                "onSuccess": {"showToastMessage": True, "time": 5,
                              "message": "Process completed successfully.",
                              "type": "seconds"},
                "onFailure": {"showToastMessage": True, "time": 0,
                              "message": "Process error", "type": "untilClose"},
            }

        mi = {"borderColor": bcls, "fillColor": fcls, "borderRadius": int(radius),
              "runProcessProperty": proc_prop, "navigationProperty": nav_prop,
              "visTypeLocked": True, "type": "actionButton", "version": "2.0",
              "isResponsive": False, "name": text,
              "content": _make_button_content(wid, text, font_size, bold, align,
                                              fcls, bcls, radius)}
        node = self._new_widget(tab_node, x, y, w, h, mi, wid=wid)
        self._log.append(f"add {'button' if (nav or run_process) else 'text'} "
                         f"{wid} {text!r} on tab {self._tab_index(tab_node)}")
        return {"id": wid, "text": text,
                "kind": "button" if (nav or run_process) else "text"}

    def add_text(self, tab: Any, text: str, x: float, y: float,
                 w: float = 300, h: float = 48, font_size: int = 20,
                 bold: bool = True, align: str = "left",
                 fill: str = "transparent", border: str = "transparent") -> dict:
        """An inert actionButton — this format has no dedicated text widget."""
        return self._add_button_like(tab, text, x, y, w, h, font_size, bold,
                                     align, None, None, fill, border, 10)

    def add_button(self, tab: Any, text: str, x: float, y: float,
                   w: float = 300, h: float = 48, navigate_to: Any = None,
                   run_process: str = None, font_size: int = 20,
                   bold: bool = True, align: str = "center",
                   fill: str = "transparent", border: str = "transparent",
                   radius: int = 10) -> dict:
        if navigate_to is None and run_process is None:
            raise PawError("give navigate_to= or run_process= (else use add_text)")
        return self._add_button_like(tab, text, x, y, w, h, font_size, bold,
                                     align, navigate_to, run_process,
                                     fill, border, radius)

    def clone_widget(self, ref: Any, tab: Any = None,
                     dx: float = 20, dy: float = 20,
                     force: bool = False, from_tab: Any = None) -> dict:
        """
        Copying a known-good node is safer than synthesising one.
        tab=      destination tab (default: same as source)
        from_tab= scopes an ambiguous source label
        """
        src_tab, w, _ = self._locate(ref, from_tab)
        live = [x for x in [w] + self._descendants(w) if is_live(x)]
        if live and not force:
            raise PawError(f"{live[0]['id']} is a live widget; cloning it needs "
                           "sync.values/pageContext work. Pass force=True to "
                           "copy the node anyway (it will not be wired up).")
        dst = self._tab(tab) if tab is not None else src_tab
        parent = self._parent_items(src_tab, w)
        in_group = parent is not self._page(src_tab).get("items")
        if in_group and dst is not src_tab:
            raise PawError(f"{w['id']} sits inside a group (positioned in % of it); "
                           "clone the whole group to move it to another tab")
        new = copy.deepcopy(w)
        self._remint(new)
        st = new.setdefault("style", {})
        st["left"] = _fmt_num(_px(st.get("left")) + dx, _unit(st.get("left")))
        st["top"] = _fmt_num(_px(st.get("top")) + dy, _unit(st.get("top")))
        (parent if in_group else self._page(dst)["items"]).append(new)
        self._log.append(f"clone {w['id']} -> {new['id']} on tab {self._tab_index(dst)}")
        return {"id": new["id"], "source": w["id"], "tab": self._tab_index(dst)}

    def insert_widget(self, tab: Any, node: dict, x: float = None, y: float = None) -> dict:
        """
        Add a widget (or a whole group) taken from another book, e.g. a
        reference book from the design package, with fresh IDs. Its query, if
        any, is kept exactly as it is (design package: a widget copied whole
        keeps its query). Any customColor it uses is added to this book's
        palette. Position in px; omit x/y to keep the node's own position.
        """
        tab_node = self._tab(tab)
        new = copy.deepcopy(node)
        self._remint(new)
        st = new.setdefault("style", {})
        if x is not None:
            st["left"] = _fmt_px(x)
        if y is not None:
            st["top"] = _fmt_px(y)
        for hex6 in sorted(set(re.findall(r"customColor([0-9A-Fa-f]{6})", json.dumps(new)))):
            if not any(c.lstrip("#") == hex6 for c in self._palette()):
                self._palette().append("#" + hex6)
                self._log.append(f"palette += #{hex6}")
        self._page(tab_node)["items"].append(new)
        self._log.append(f"insert {kind_of(new)} {new['id']} on tab {self._tab_index(tab_node)}")
        return {"id": new["id"], "kind": kind_of(new), "tab": self._tab_index(tab_node),
                "children": [c.get("id") for c in self._descendants(new)]}

    def replace_widget(self, ref: Any, node: dict, tab: Any = None) -> dict:
        """
        Rebuild a widget from another book's component (design rules §1:
        rebuild from the reference, move the client's content in). The new
        widget keeps the old one's ID, box, name, visible text and actions
        (navigationProperty, runProcessProperty), and its place in the draw
        order, so links and later exports still match (json-guide §2).
        Refuses live widgets: their query can't move into another widget.
        """
        t, old, idx = self._locate(ref, tab)
        if is_live(old) or old.get("type") == "group":
            raise PawError(f"{old['id']} is {kind_of(old)}; only plain widgets can be rebuilt")
        if is_live(node):
            raise PawError("the replacement must not be a live (data) widget")
        omi, text = _mi(old), self._label_of(old)
        new = copy.deepcopy(node)
        wid = old["id"]
        new["id"] = wid
        new.pop("from", None)
        new["style"] = copy.deepcopy(old.get("style", {}))
        nmi = new.setdefault("features", {}).setdefault("Models_internal", {})
        nmi["id"] = wid
        markup = _content_html(nmi)
        if markup:
            _set_content_html(nmi, _reid_content(markup, wid))
        for key in ("navigationProperty", "runProcessProperty"):
            if key in omi:
                nmi[key] = copy.deepcopy(omi[key])
            else:
                nmi.pop(key, None)
        if "name" in omi:
            nmi["name"] = copy.deepcopy(omi["name"])
        for hex6 in sorted(set(re.findall(r"customColor([0-9A-Fa-f]{6})", json.dumps(new)))):
            if not any(c.lstrip("#") == hex6 for c in self._palette()):
                self._palette().append("#" + hex6)
        self._parent_items(t, old)[idx] = new
        if text and _content_html(nmi):
            self.set_text(wid, text)  # the id is unique in the book
        self._log.append(f"rebuild {wid} as {kind_of(new)} from a reference component")
        return {"id": wid, "kind": kind_of(new), "was": kind_of(old), "text": text}

    def delete_widget(self, ref: Any, force: bool = False,
                      tab: Any = None) -> dict:
        tab, w, idx = self._locate(ref, tab)
        live = [x for x in [w] + self._descendants(w) if is_live(x)]
        if live and not force:
            raise PawError(f"{live[0]['id']} is live; deleting it may orphan "
                           "sync.values/pageContext entries. Pass force=True.")
        self._parent_items(tab, w).pop(idx)
        self._log.append(f"delete {w['id']}")
        return {"id": w["id"], "deleted": True}

    # -- tabs --------------------------------------------------------------

    def add_tab(self, title: str, copy_from: Any = None, source_doc: Optional[dict] = None,
                after: Any = None, first: bool = False) -> dict:
        """
        Add a tab, as json-guide §3 describes for overflow tabs: a copy of an
        existing tab ('copy_from', a tab of this book or of 'source_doc', e.g.
        a reference book) with fresh IDs for the tab, its page, its template
        indicator and every widget, or an empty tab when copy_from is None.
        Copied widgets keep their queries whole. A copy of a tab of this book
        also gets a copy of that tab's selector state (sync.values 'sheet_<id>'),
        so its grids open on the same members. Placed after 'after' (default:
        after the copied tab, else last).
        """
        title = (title or "").strip()
        if not title:
            raise PawError("a tab needs a title")
        if any(self._tab_title(t).lower() == title.lower() for t in self._tabs()):
            raise PawError(f"a tab called {title!r} already exists")
        tabs = self._tabs()
        if not tabs:
            raise PawError("the book has no tab to take the tab structure from")

        same_book = source_doc is None
        src_book = self if same_book else Workbook(copy.deepcopy(source_doc))
        if copy_from is not None:
            src = src_book._tab(copy_from)
            new = copy.deepcopy(src)
        else:
            src = None
            new = copy.deepcopy(tabs[0])
            self._page(new)["items"] = [w for w in self._page(new).get("items", [])
                                        if w.get("type") == "templateIndicator"]

        old_tab_id = new.get("id")
        new_tab_id = self.mint_unique_id()
        new["id"] = new_tab_id
        for key in ("from", "clones"):
            new.pop(key, None)
        tt = new.setdefault("title", {}).setdefault("translationTable", {})
        for lang in list(tt) or ["Default"]:
            tt[lang] = title
        for child in new.get("items", []):
            if child.get("type") == "genericPage":
                child["id"] = self.mint_unique_id()
                for w in child.get("items", []):
                    if w.get("type") == "templateIndicator":
                        w["id"] = self.mint_unique_id()
                    else:
                        self._remint(w)

        layout_items = self.doc["layout"]["items"]
        anchor = self._tab(after) if after is not None else (src if same_book and src is not None else None)
        pos = layout_items.index(anchor) + 1 if anchor is not None else len(layout_items)
        if first:
            pos = layout_items.index(tabs[0])
        layout_items.insert(pos, new)

        for hex6 in sorted(set(re.findall(r"customColor([0-9A-Fa-f]{6})", json.dumps(new)))):
            if not any(c.lstrip("#") == hex6 for c in self._palette()):
                self._palette().append("#" + hex6)

        sync_copied = False
        values = (self.doc.get("sync") or {}).get("values")
        if same_book and src is not None and isinstance(values, dict) \
                and f"sheet_{old_tab_id}" in values:
            values[f"sheet_{new_tab_id}"] = copy.deepcopy(values[f"sheet_{old_tab_id}"])
            sync_copied = True
        notes = []
        sync = self.doc.get("sync") or {}
        has_live = any(is_live(w) for w, _g in self._iter_widgets(new))
        if has_live and (sync.get("groups") or sync.get("mappings")):
            notes.append("the book uses sync groups/mappings; the copied selectors and grids "
                         "are not added to them - check filtering on the new tab in PAW")
        if has_live and not same_book:
            notes.append("data widgets copied from another book keep that book's queries: "
                         "connect them in PAW (UI pass)")
        self._log.append(f"add tab {title!r} ({new_tab_id})"
                         + (f" copied from {old_tab_id}" if src is not None else " (empty)"))
        return {"id": new_tab_id, "index": self._tab_index(new), "title": title,
                "copied_from": old_tab_id if src is not None else None,
                "widgets": len(self._widgets(new)), "sync_copied": sync_copied,
                "notes": notes}

    def rename_tab(self, ref: Any, title: str) -> dict:
        """Rename a tab (every language of its title). Links to it from this book
        carry the old label until fixed in PAW."""
        title = (title or "").strip()
        if not title:
            raise PawError("a tab needs a title")
        t = self._tab(ref)
        if any(x is not t and self._tab_title(x).lower() == title.lower() for x in self._tabs()):
            raise PawError(f"a tab called {title!r} already exists")
        old = self._tab_title(t)
        tt = t.setdefault("title", {}).setdefault("translationTable", {})
        for lang in list(tt) or ["Default"]:
            tt[lang] = title
        self._log.append(f"rename tab {old!r} -> {title!r}")
        return {"id": t["id"], "old": old, "title": title}

    def set_link(self, ref: Any, navigation: Any, tab: Any = None) -> dict:
        """
        Set the link of a button this session added (a new book, a new Home link
        or tile). A widget that was in the book when it was pulled or opened is
        refused: the design package never edits an existing navigationProperty.
        A group is resolved to the one button inside it.
        """
        _t, w, _ = self._locate(ref, tab)
        if w.get("type") == "group":
            buttons = [c for c in self._descendants(w) if kind_of(c) == "actionButton"]
            if len(buttons) != 1:
                raise PawError(f"group {w['id']} holds {len(buttons)} buttons; name one")
            w = buttons[0]
        if kind_of(w) != "actionButton":
            raise PawError(f"{w['id']} is {kind_of(w)}, not a button")
        existing = {i for tab_ in self.baseline_snapshot["tabs"].values() for i in tab_["ids"]}
        if w["id"] in existing:
            raise PawError(f"{w['id']} was in the book when it was pulled: the design package "
                           "never edits an existing link (a UI pass)")
        _mi(w)["navigationProperty"] = navigation or False
        self._log.append(f"link {w['id']}")
        return {"id": w["id"], "linked": bool(navigation)}

    def set_name(self, ref: Any, name: str, tab: Any = None) -> dict:
        """Set a widget's name (Models_internal.name), e.g. 'Connect data: <what>'."""
        _t, w, _ = self._locate(ref, tab)
        mi = _mi(w)
        if isinstance(mi.get("name"), dict):
            mi["name"].setdefault("translationTable", {})["Default"] = name
        else:
            mi["name"] = name
        self._log.append(f"name {w['id']} -> {name!r}")
        return {"id": w["id"], "name": name}

    @classmethod
    def new_book(cls, template: dict, name: str, tab_titles: List[str]) -> "Workbook":
        """
        A new, empty book (design rules §12 From scratch): the template's page
        settings and palette, fresh layout, tab and page ids, sync.values empty,
        selectedTabId the first tab. Book and first tab take the given names.
        """
        if not tab_titles:
            raise PawError("a new book needs at least one tab")
        doc = copy.deepcopy(template)
        doc["name"] = name
        doc["pageContext"] = []
        doc.setdefault("sync", {})["values"] = {}
        doc["mdvConditionalFormatDefinitions"] = []
        layout = doc["layout"]
        first = next(t for t in layout["items"] if t.get("type") == "container")
        layout["items"] = [first]
        page = next(c for c in first["items"] if c.get("type") == "genericPage")
        page["items"] = [w for w in page.get("items", []) if w.get("type") == "templateIndicator"]
        wb = cls(doc)
        layout["id"] = wb.mint_unique_id()
        first["id"] = wb.mint_unique_id()
        first.pop("from", None)
        first.pop("clones", None)
        page["id"] = wb.mint_unique_id()
        for w in page["items"]:
            w["id"] = wb.mint_unique_id()
        tt = first.setdefault("title", {}).setdefault("translationTable", {})
        for lang in list(tt) or ["Default"]:
            tt[lang] = tab_titles[0]
        for title in tab_titles[1:]:
            wb.add_tab(title)
        layout["selectedTabId"] = first["id"]
        fresh = cls(doc)  # a new book: its own baseline, nothing to protect yet
        fresh._log.append(f"new book {name!r} with tabs {tab_titles}")
        return fresh

    @staticmethod
    def _tab_title(tab: dict) -> str:
        return (tab.get("title") or {}).get("translationTable", {}).get("Default", "")

    # -- ids ---------------------------------------------------------------

    @staticmethod
    def _descendants(node: dict) -> List[dict]:
        """Every node nested under 'items': a group's children, and the inner
        nodes some widgets carry (a selector's sync tile, for one)."""
        out = []
        for c in node.get("items", []) or []:
            if isinstance(c, dict):
                out.append(c)
                out.extend(Workbook._descendants(c))
        return out

    def _all_ids(self) -> set:
        return set(re.findall(r'"id":\s*"([^"]+)"', json.dumps(self.doc)))

    def mint_unique_id(self) -> str:
        """A new ID in the design package's format: 'model' + 16 hex + '_00000000',
        unique in the book."""
        taken = self._all_ids()
        while True:
            wid = f"model{uuid.uuid4().hex[:16]}_00000000"
            if wid not in taken:
                return wid

    def _remint(self, node: dict) -> None:
        """Fresh IDs for a node and, for a group, everything inside it. The
        markup's '<id>Editable' DOM ids and tooltip tokens follow."""
        for n in [node] + self._descendants(node):
            wid = self.mint_unique_id()
            n["id"] = wid
            n.pop("from", None)
            if "clones" in n:
                n["clones"] = 0
            mi = _mi(n)
            if mi:
                mi["id"] = wid
                markup = _content_html(mi)
                if markup:
                    _set_content_html(mi, _reid_content(markup, wid))

    # -- validate ----------------------------------------------------------

    def validate(self, new_only: bool = False) -> List[dict]:
        """
        Each issue carries level, msg and 'preexisting' (True if it was already
        in the file when opened). save() only blocks on new errors.
        """
        issues: List[dict] = []

        base = getattr(self, "_baseline", set())

        def err(msg):
            issues.append({"level": "error", "msg": msg,
                           "new": msg not in base, "preexisting": msg in base})

        def warn(msg):
            issues.append({"level": "warn", "msg": msg,
                           "new": msg not in base, "preexisting": msg in base})

        seen_ids: Dict[str, int] = {}
        seen_dom: Dict[str, str] = {}
        pal_lower = {c.lower().lstrip("#") for c in self._palette()}
        tab_ids = {t.get("id") for t in self._tabs()}
        tab_titles = {t.get("id"): t.get("title", {}).get("translationTable", {})
                                    .get("Default", "") for t in self._tabs()}

        page_w, page_h = self.page_size()
        for t in self._tabs():
            ti = self._tab_index(t)
            for w, group in self._iter_widgets(t):
                wid = w.get("id")
                seen_ids[wid] = seen_ids.get(wid, 0) + 1
                mi = _mi(w)
                st = w.get("style", {})

                # group children are positioned in % of their group, not the page
                if group is None and (
                        _axis_px(st.get("left"), page_w) + _axis_px(st.get("width"), page_w) > page_w + 1 or
                        _axis_px(st.get("top"), page_h) + _axis_px(st.get("height"), page_h) > page_h + 1):
                    warn(f"tab {ti} {wid} extends past the {page_w:.0f}x{page_h:.0f} page")

                for key in ("fillColor", "borderColor"):
                    v = mi.get(key)
                    if isinstance(v, str) and v.startswith("customColor"):
                        if v[len("customColor"):].lower() not in pal_lower:
                            err(f"{wid}.{key}={v} not in properties.customColors.colors")

                content = _content_html(mi)
                for m in re.finditer(r'id="([^"]*(?:Editable|__carbon-tooltip-trigger_[^"]*))"',
                                     content):
                    dom = m.group(1)
                    if dom in seen_dom:
                        err(f"duplicate DOM id {dom!r} in {wid} and {seen_dom[dom]}")
                    else:
                        seen_dom[dom] = wid
                if content and f'id="{wid}Editable"' not in content \
                        and "Editable" in content:
                    err(f"{wid} content has a stale *Editable id (clone not re-ided)")

                for cls in re.findall(r"(?<![\w-])fill-([A-Za-z0-9]+)", content):
                    if mi.get("fillColor") and cls != mi["fillColor"]:
                        warn(f"{wid}: SVG class fill-{cls} disagrees with "
                             f"fillColor={mi['fillColor']}")
                    break
                for cls in re.findall(r"(?<![\w-])border-([A-Za-z0-9]+)", content):
                    if mi.get("borderColor") and cls != mi["borderColor"]:
                        warn(f"{wid}: SVG class border-{cls} disagrees with "
                             f"borderColor={mi['borderColor']}")
                    break

                nav = mi.get("navigationProperty")
                if isinstance(nav, dict):
                    tgt = ((nav.get("immediately") or {}).get("content") or {}) \
                          .get("thisBookTab") or {}
                    val, lbl = tgt.get("value"), tgt.get("label")
                    if val and val not in tab_ids:
                        err(f"{wid} navigates to unknown tab id {val!r}")
                    elif val and lbl != tab_titles.get(val):
                        warn(f"{wid} nav label {lbl!r} != target tab title "
                             f"{tab_titles.get(val)!r}")

        for wid, n in seen_ids.items():
            if n > 1:
                err(f"duplicate widget id {wid!r} ({n} occurrences)")

        for key in ((self.doc.get("sync") or {}).get("values") or {}):
            if key.startswith("sheet_") and key[len("sheet_"):] not in tab_ids:
                warn(f"sync.values[{key!r}] references a tab that no longer exists")

        if new_only:
            issues = [i for i in issues if i.get("new")]
        return issues

    def fix_duplicate_dom_ids(self) -> int:
        """
        Remint colliding tooltip-trigger tokens and stale *Editable ids.

        Optional. Real exports ship with these collisions because PAW's own
        duplicate function copies the token verbatim, and the workbooks work
        regardless — so only run this if you want a clean bill of health.
        """
        seen: set = set()
        fixed = 0
        for t in self._tabs():
            for w, _group in self._iter_widgets(t):
                mi = _mi(w)
                c = _content_html(mi)
                if not c:
                    continue
                changed = False

                want = f'id="{w["id"]}Editable"'
                if "Editable" in c and want not in c:
                    c = re.sub(r'id="[^"]*Editable"', want, c)
                    changed = True

                for tok in set(re.findall(r'id="__carbon-tooltip-trigger_([^"]*)"', c)):
                    if tok in seen:
                        new_tok = _rand_token()
                        while new_tok in seen:
                            new_tok = _rand_token()
                        c = c.replace(f'__carbon-tooltip-trigger_{tok}',
                                      f'__carbon-tooltip-trigger_{new_tok}')
                        seen.add(new_tok)
                        changed = True
                    else:
                        seen.add(tok)

                if changed:
                    _set_content_html(mi, c)
                    fixed += 1
        if fixed:
            self._log.append(f"reminted DOM ids on {fixed} widgets")
            self._baseline = {i["msg"] for i in self.validate()}
        return fixed

    def fix_nav_labels(self) -> int:
        """Rewrite every nav label from its target tab's real title."""
        titles = {t.get("id"): t.get("title", {}).get("translationTable", {})
                               .get("Default", "") for t in self._tabs()}
        n = 0
        for t in self._tabs():
            for w, _group in self._iter_widgets(t):
                nav = _mi(w).get("navigationProperty")
                if isinstance(nav, dict):
                    tgt = ((nav.get("immediately") or {}).get("content") or {}) \
                          .get("thisBookTab")
                    if tgt and tgt.get("value") in titles \
                            and tgt.get("label") != titles[tgt["value"]]:
                        tgt["label"] = titles[tgt["value"]]
                        n += 1
        if n:
            self._log.append(f"fixed {n} nav labels")
        return n


# ---------------------------------------------------------------------------
# round-trip check — run this before you trust anything else
# ---------------------------------------------------------------------------

def roundtrip_check(path: str) -> dict:
    """
    Load and re-serialise with no edits. Confirms the serializer is not mangling
    numbers, unicode or key order. Re-upload the output to PAW and confirm it
    still opens before doing any real editing.
    """
    with open(path, "r", encoding="utf-8") as fh:
        raw = fh.read()
    doc = json.loads(raw)
    out = json.dumps(doc, indent=4, ensure_ascii=False)
    return {
        "semantically_equal": json.loads(out) == doc,
        "byte_identical": out == raw,
        "in_bytes": len(raw),
        "out_bytes": len(out),
        "note": "byte_identical False is usually just indentation/spacing and is "
                "fine; semantically_equal False is a real problem.",
    }


