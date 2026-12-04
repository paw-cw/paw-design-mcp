# -*- coding: utf-8 -*-
""" The PAW design package (rules, JSON guide, icons, prompts, reference books),
read from the folder named by PAW_DESIGN_DIR.

The package is maintained by its own authors for use in a claude.ai Project;
this module serves it to an MCP client unchanged and adds a short preamble
that maps its copy/paste workflow onto this server's tools. Nothing here
writes to the package folder.
"""
import copy
import glob
import json
import os
import re
from typing import Dict, List, Optional

from paw_mcp.connection import load_env_file
from paw_mcp.paw_workbook import PawError, Workbook, _button_text, _name_of, _px, kind_of

DOCS = {
    "rules": "PAW-design-rules.md",
    "json-guide": "PAW-json-guide.md",
    "icons": "PAW-icons.md",
    "prompts": "PAW-prompts.md",
    "setup": "PAW-setup.md",
}

# How the package's copy/paste workflow maps onto this server. Prepended to
# the package's own prompts; the package text stays the source of truth.
TOOL_FLOW = """\
You are connected to PAW through the 'paw' MCP server, so there is no copy/paste of JSON.
Map the package's steps onto the tools:
- "Export" = workbook_pull(asset_id). It also records version 1 in the book history.
- Read the rules with the paw-design:// resources (rules, json-guide, icons) before you plan.
- Never rewrite the whole JSON. Change the book with the workbook_* and design_* tools;
  copy components from the reference books with design_get_reference_widget and
  workbook_insert_widget. Every change is saved as a new version automatically.
- "Before handing back JSON" (json-guide §12) = design_check(asset_id). Fix every error.
- "Paste back" = workbook_push(asset_id, target). Ask the consultant whether to push to the
  original book or to a copy, unless they already said. Never push with errors.
- The self-check at the end uses design_check's report (counts, order, removed widgets).
- If a step needs the PAW UI (a UI pass), list it; tools can't do it.
"""


class DesignPackage:
    def __init__(self, folder: Optional[str] = None):
        load_env_file()
        folder = folder or os.environ.get("PAW_DESIGN_DIR")
        if not folder:
            raise PawError("PAW_DESIGN_DIR is not set (env var or repo-root '.env'): "
                           "point it at the PAW design package folder")
        if not os.path.isdir(folder):
            raise PawError(f"PAW_DESIGN_DIR {folder!r} is not a folder")
        missing = [f for f in DOCS.values() if not os.path.exists(os.path.join(folder, f))]
        if missing:
            raise PawError(f"the design package in {folder!r} is missing {missing}")
        self.folder = folder
        self._docs: Dict[str, dict] = {}

    # -- documents --------------------------------------------------------

    def text(self, name: str) -> str:
        if name not in DOCS:
            raise PawError(f"unknown document {name!r}; known: {sorted(DOCS)}")
        with open(os.path.join(self.folder, DOCS[name]), encoding="utf-8") as f:
            return f.read()

    def project_instructions(self) -> str:
        """The instruction box at the end of PAW-setup.md."""
        setup = self.text("setup")
        tail = setup.split("## Project instructions", 1)[-1]
        m = re.search(r"```\s*\n(.*?)```", tail, re.S)
        return m.group(1).strip() if m else ""

    def prompt(self, which: str) -> str:
        """'restyle' = the consultant prompt, 'new-page' = New page from scratch,
        both as written in PAW-prompts.md."""
        heading = {"restyle": "## The consultant prompt", "new-page": "## New page from scratch"}[which]
        part = self.text("prompts").split(heading, 1)[-1]
        m = re.search(r"```\s*\n(.*?)```", part, re.S)
        return m.group(1).strip() if m else ""

    # -- icons --------------------------------------------------------------

    def icon_names(self) -> List[str]:
        return re.findall(r"^### (\S+)\s*$", self.text("icons"), re.M)

    def icon_svg(self, name: str, ink: str = "#0f62fe", size: Optional[int] = None) -> str:
        """
        An icon from PAW-icons.md as a complete shape SVG, prepared as
        json-guide §6 says: viewBox 0 0 16 16, every element without a fill
        given the ink colour. Scale the widget box, not the path.
        """
        # some entries carry a usage line ('Charts: In PAW') between the heading and the SVG
        m = re.search(rf"^### {re.escape(name)}\s*\n(?:[^`\n#][^\n]*\n)*?```svg\s*\n(.*?)```",
                      self.text("icons"), re.M | re.S)
        if not m:
            raise PawError(f"icon {name!r} is not in PAW-icons.md; use one of {self.icon_names()}")
        body = m.group(1).strip()
        body = re.sub(r"^<svg[^>]*>|</svg>$", "", body).strip()

        def ink_it(tag: re.Match) -> str:
            t = tag.group(0)
            if re.search(r"\sfill=", t):
                return t
            if t.endswith("/>"):
                return t[:-2].rstrip() + f' fill="{ink}"/>'
            return t[:-1] + f' fill="{ink}">'
        body = re.sub(r"<(path|circle|rect|polygon|ellipse|polyline)\b[^>]*?/?>", ink_it, body)
        dims = f' width="{size}" height="{size}"' if size else ' width="100%" height="100%"'
        return (f'<svg xmlns="http://www.w3.org/2000/svg" version="1.1" class="staticContent"'
                f'{dims} viewBox="0 0 16 16">{body}</svg>')

    # -- reference books ----------------------------------------------------

    def reference_names(self) -> List[str]:
        return sorted(os.path.basename(p)[len("PAW-reference-"):-len(".json")]
                      for p in glob.glob(os.path.join(self.folder, "PAW-reference-*.json")))

    def reference(self, name: str) -> dict:
        if name not in self._docs:
            path = os.path.join(self.folder, f"PAW-reference-{name}.json")
            if not os.path.exists(path):
                raise PawError(f"no reference book {name!r}; known: {self.reference_names()}")
            with open(path, encoding="utf-8") as f:
                self._docs[name] = json.load(f)
        return self._docs[name]

    def reference_summary(self, name: str) -> str:
        """Tabs and widgets of a reference book (id, kind, box, label), so a
        component can be picked without loading the full JSON."""
        wb = Workbook(copy.deepcopy(self.reference(name)))
        w, h = wb.page_size()
        lines = [f"Reference book '{name}', canvas {w:.0f} x {h:.0f}. "
                 f"Copy a component with design_get_reference_widget('{name}', <id>)."]
        for row in wb.list_tabs():
            lines.append(f"\nTab {row['index']}: {row['title']}")
            for wd in wb.list_widgets(tab=row["index"]):
                indent = "    " if wd["group"] else "  "
                lines.append(f"{indent}{wd['id']}  {wd['kind']:<28} "
                             f"x{wd['x']:.0f} y{wd['y']:.0f} {wd['w']:.0f}x{wd['h']:.0f}{wd['unit']}"
                             f"  {wd['label'][:60]}")
        return "\n".join(lines)

    def get_reference_widget(self, name: str, ref: str, whole_group: bool = True) -> dict:
        """
        A deep copy of one widget from a reference book, found by id or label.
        If it sits inside a group and whole_group is True, the whole group is
        returned, since composite components are copied whole (json-guide §11).
        """
        wb = Workbook(copy.deepcopy(self.reference(name)))
        tab, w, _ = wb._locate(ref)
        if whole_group:
            for x, group in wb._iter_widgets(tab):
                if x is w and group is not None:
                    w = group
                    break
        return copy.deepcopy(w)


def describe(node: dict) -> dict:
    """Short description of a node returned by get_reference_widget."""
    st = node.get("style", {})
    return {"id": node.get("id"), "kind": kind_of(node),
            "label": _button_text(node) or _name_of(node) or "",
            "x": _px(st.get("left")), "y": _px(st.get("top")),
            "w": _px(st.get("width")), "h": _px(st.get("height")),
            "children": len(node.get("items", [])) if node.get("type") == "group" else 0}
