# -*- coding: utf-8 -*-
""" What a restyle must never change, captured as a snapshot and compared.

The PAW design package (PAW-json-guide.md §2, §12) forbids touching anything
named queryState, cube, server, dimensions, members, mdx, data, slotmapping or
mdvConditionalFormatDefinitions, and editing any navigationProperty. Display
state inside them is allowed: uiState.cellSizeInfo, uiState.scrollInfo and
genericProperties. Widget and tab IDs must be kept, and so must the reading
order of widgets on each tab.

A snapshot is taken when a book is pulled or opened; compare() reports what a
session changed against it. Paths are anchored on the nearest object with an
'id' (a widget, tab or group), so moving a widget or changing its z-order does
not count as a change.
"""
import hashlib
import json
from typing import Any, Dict, List, Tuple

PROTECTED_KEYS = {
    "querystate", "cube", "server", "dimensions", "members", "mdx", "data",
    "slotmapping", "mdvconditionalformatdefinitions", "navigationproperty",
}
# Display state the package allows to change, wherever it sits.
ALLOWED_INSIDE = {"genericProperties"}
ALLOWED_UISTATE = {"cellSizeInfo", "scrollInfo"}


def _strip_allowed(value: Any) -> Any:
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in ALLOWED_INSIDE:
                continue
            if k == "uiState" and isinstance(v, dict):
                v = {uk: uv for uk, uv in v.items() if uk not in ALLOWED_UISTATE}
            out[k] = _strip_allowed(v)
        return out
    if isinstance(value, list):
        return [_strip_allowed(v) for v in value]
    return value


def _hash(value: Any) -> str:
    raw = json.dumps(_strip_allowed(value), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _protected_paths(doc: dict) -> Dict[str, str]:
    found: Dict[str, str] = {}

    def walk(node: Any, anchor: str, rel: str):
        if isinstance(node, dict):
            if isinstance(node.get("id"), str):
                anchor, rel = node["id"], ""
            for k, v in node.items():
                path = f"{rel}/{k}" if rel else k
                if k.lower() in PROTECTED_KEYS:
                    # an empty value carries nothing to protect (e.g. a button
                    # with navigationProperty false has no link)
                    if v not in (None, False, "", [], {}):
                        found[f"{anchor}:{path}"] = _hash(v)
                else:
                    walk(v, anchor, path)
        elif isinstance(node, list):
            for v in node:
                walk(v, anchor, rel)

    walk(doc, "book", "")
    return found


def _px(v: Any) -> float:
    try:
        return float(str(v).rstrip("px%").strip() or 0)
    except ValueError:
        return 0.0


def _tabs(doc: dict) -> List[dict]:
    return [t for t in doc.get("layout", {}).get("items", []) if t.get("type") == "container"]


def _page_items(tab: dict) -> List[dict]:
    for child in tab.get("items", []):
        if child.get("type") == "genericPage":
            return child.get("items", [])
    return []


def _kind(w: dict) -> str:
    mi = (w.get("features") or {}).get("Models_internal") or {}
    if w.get("type") == "group":
        return "group"
    return f"live:{mi.get('visId')}" if mi.get("type") == "live" else (mi.get("type") or "unknown")


def _pos(value: Any, dim: float) -> float:
    """A style value in px; '%' is a share of the canvas dimension."""
    return _px(value) / 100.0 * dim if "%" in str(value) else _px(value)


def _tab_summary(tab: dict, canvas: Tuple[float, float]) -> Tuple[List[str], int, int, List[list]]:
    """(all widget ids incl. group children, widget count, selector count,
    top-level [id, kind, top px, left px] in reading order: top to bottom,
    then left to right)."""
    ids, selectors = [], 0

    def walk(items):
        nonlocal selectors
        for w in items:
            if w.get("type") == "templateIndicator":
                continue
            ids.append(w.get("id"))
            if _kind(w) == "live:paselector":
                selectors += 1
            if w.get("type") == "group":
                walk(w.get("items", []))

    top = [w for w in _page_items(tab) if w.get("type") != "templateIndicator"]
    walk(top)
    cw, ch = canvas
    rows = [[w.get("id"), _kind(w), _pos(w.get("style", {}).get("top"), ch),
             _pos(w.get("style", {}).get("left"), cw)] for w in top]
    order = sorted(rows, key=lambda r: (round(r[2]), r[3]))
    return ids, len(ids), selectors, order


def _canvas(doc: dict) -> Tuple[float, float]:
    ps = doc.get("layout", {}).get("pageSize") or {}
    return float(ps.get("width") or 1440), float(ps.get("height") or 1440)


def snapshot(doc: dict) -> dict:
    tabs = {}
    for t in _tabs(doc):
        ids, count, selectors, order = _tab_summary(t, _canvas(doc))
        title = (t.get("title") or {}).get("translationTable", {}).get("Default", "")
        tabs[t.get("id")] = {"title": title, "ids": ids, "widgets": count,
                             "selectors": selectors, "order": order}
    return {"protected": _protected_paths(doc), "tabs": tabs}


def compare(before: dict, doc_after: dict) -> dict:
    """What changed since the snapshot. 'changed'/'removed' protected data and
    'missing_tabs' are errors for the design package; the rest is for the
    self-check report."""
    after = snapshot(doc_after)
    bp, ap = before["protected"], after["protected"]
    changed = sorted(p for p in bp if p in ap and bp[p] != ap[p])
    removed = sorted(p for p in bp if p not in ap)
    added = sorted(p for p in ap if p not in bp)

    tabs, missing_tabs = [], []
    for tid, b in before["tabs"].items():
        a = after["tabs"].get(tid)
        if a is None:
            missing_tabs.append(tid)
            continue
        kept = set(a["ids"])
        after_rows = {r[0]: r for r in a["order"]}
        # judged on the final positions: widgets that end up in the header area
        # or are buttons/groups are laid out by the rules, not kept in order
        covered = {i for i in kept & {r[0] for r in b["order"]}
                   if i in after_rows and after_rows[i][2] >= 100
                   and after_rows[i][1] not in ("actionButton", "group")}
        tabs.append({
            "tab": b["title"] or tid,
            "widgets": (b["widgets"], a["widgets"]),
            "selectors": (b["selectors"], a["selectors"]),
            "removed_ids": [i for i in b["ids"] if i not in kept],
            "new_ids": [i for i in a["ids"] if i not in set(b["ids"])],
            "order_unchanged": [r[0] for r in b["order"] if r[0] in covered]
                               == [r[0] for r in a["order"] if r[0] in covered],
        })
    new_tabs = [a["title"] or tid for tid, a in after["tabs"].items() if tid not in before["tabs"]]
    return {"changed": changed, "removed": removed, "added": added,
            "missing_tabs": missing_tabs, "new_tabs": new_tabs, "tabs": tabs}
