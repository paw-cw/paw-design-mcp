# -*- coding: utf-8 -*-
""" MCP server for IBM Planning Analytics Workspace (PAW): PAWPy for the PAW
REST API, paw_workbook for safe book edits, and the PAW design package for the
rules a restyle follows.

Run (stdio transport):
    python -m paw_mcp.server

Connection and folders come from environment variables set by the MCP client,
or the repo-root '.env' for local runs: PAW_BASE_URL, PAW_ACCESS_TOKEN,
PAW_DESIGN_DIR, PAW_BOOK_HISTORY_DIR, PAW_BOOK_HISTORY_REMOTE,
PAW_BOOK_HISTORY_AUTO_PUBLISH. See '.env.example'.

How a book is edited:
- workbook_pull(asset_id) loads a book from PAW into a session keyed by its
  asset id (workbook_open_workbook(path) does the same for a local export).
  Every other workbook_*/design_* tool takes that key as 'book'.
- Every editing tool saves a new version in the book history (a git repo);
  workbook_history/workbook_restore go back to any stage, and
  workbook_publish_history pushes the history to a private GitHub repo.
- Nothing reaches PAW until workbook_push(book, target), where target is
  'copy' (a new book next to the original) or 'original'.
- Queries, data, links and IDs are never edited: design_check() compares the
  book with the pulled original and workbook_push refuses on errors.

WARNING: the tools marked DESTRUCTIVE change real PAW content or local files,
with no dry-run. Point the server at an instance and folders you're
comfortable letting an MCP client modify.
"""
import atexit
import functools
import inspect
import json
import os
from typing import Dict, List, Optional, Union

from mcp.server.fastmcp import FastMCP
from PAWPy.Services.PAWService import PAWService

from paw_mcp import design_rules
from paw_mcp.connection import REPO_ROOT, load_paw_connection
from paw_mcp.design_package import TOOL_FLOW, DesignPackage, describe
from paw_mcp.history import BookHistory, history_key
from paw_mcp.paw_workbook import (
    PawError, Workbook, navigation_to_book, navigation_to_tab, roundtrip_check,
)

INSTRUCTIONS = """\
Tools for IBM Planning Analytics Workspace (PAW): users, groups, content assets, and
restyling PAW books to the PAW design system.
To restyle a book, use the 'restyle_book' prompt, or read paw-design://instructions and the
rules first. Pull the book, change it only with the workbook_* and design_* tools, run
design_check, then push with an explicit target ('copy' or 'original'). Never edit queries,
data, links or IDs. Every edit is versioned; use workbook_history/workbook_restore to go back.
"""

mcp = FastMCP("paw", instructions=INSTRUCTIONS)

_paw: Optional[PAWService] = None
_package: Optional[DesignPackage] = None
_history: Optional[BookHistory] = None


def _get_paw() -> PAWService:
    """ The single, shared PAW connection for this server process. """
    global _paw
    if _paw is None:
        _paw = PAWService(**load_paw_connection())
    return _paw


def _get_package() -> DesignPackage:
    global _package
    if _package is None:
        _package = DesignPackage()
    return _package


def _get_history() -> BookHistory:
    global _history
    if _history is None:
        _history = BookHistory()
    return _history


@atexit.register
def _close_paw():
    if _paw is not None:
        _paw.logout()


def _dict(obj) -> Dict:
    """ Every PAWPy object's 'body' property is already a faithful JSON
    representation - reuse it rather than re-deriving one. """
    return json.loads(obj.body)


def _permissions_dict(permissions) -> Dict:
    """ AssetPermissions.body only lists principal ids; build a richer dict
    with the per-entry permission lists for tool output. """
    return {
        "asset_id": permissions.asset_id,
        "path": permissions.path,
        "inherit": permissions.inherit,
        "entries": [
            {
                "principal_type": entry.principal_type,
                "principal_id": entry.principal_id,
                "permissions": entry.permissions,
            }
            for entry in permissions.entries
        ],
    }


# --- Connectivity -----------------------------------------------------------

@mcp.tool()
def is_connected() -> bool:
    """ Check whether the PAW connection works. Note: on PAaaS the Ping
    endpoint this uses returns 404, so this reports False there even when the
    token works - call get_asset_by_path('shared') to check instead. """
    return _get_paw().connection.is_connected()


# --- Security: users and groups (read-only) ---------------------------------

@mcp.tool()
def get_user(user_id: str) -> Dict:
    """ Get a single PAW user by its useradmin id. """
    return _dict(_get_paw().security.get_user(user_id))


@mcp.tool()
def get_all_users() -> List[Dict]:
    """ Get all PAW users. """
    return [_dict(user) for user in _get_paw().security.get_all_users()]


@mcp.tool()
def get_group(group_id: str) -> Dict:
    """ Get a single PAW security group by its useradmin id. """
    return _dict(_get_paw().security.get_group(group_id))


@mcp.tool()
def get_all_groups() -> List[Dict]:
    """ Get all PAW security groups. """
    return [_dict(group) for group in _get_paw().security.get_all_groups()]


# --- Assets: read -------------------------------------------------------------

@mcp.tool()
def get_asset(asset_id: str) -> Dict:
    """ Get a single PAW content asset's metadata by id (folder, dashboard,
    application, plan, workbench, ...). """
    return _dict(_get_paw().assets.get_asset(asset_id))


@mcp.tool()
def get_asset_by_path(path: str) -> Dict:
    """ Get a single asset's metadata by its root-level path, e.g. 'shared',
    'personal', or 'users'. Nested paths (e.g. 'shared/some folder') are not
    supported by the PAW API - use get_child_assets() to walk down instead. """
    return _dict(_get_paw().assets.get_asset_by_path(path))


@mcp.tool()
def get_child_assets(asset_id: str) -> List[Dict]:
    """ Get the direct children of a folder (or other container) asset. """
    return [_dict(asset) for asset in _get_paw().assets.get_child_assets(asset_id)]


@mcp.tool()
def get_asset_content(asset_id: str) -> Dict:
    """ Get the raw content payload of an asset. For a book this can be up to
    1 MB: prefer workbook_pull() and the workbook_* tools to read a book. """
    return _get_paw().assets.get_asset_content(asset_id)


@mcp.tool()
def get_asset_permissions(asset_id: str) -> Dict:
    """ Get an asset's own (non-effective) permissions. """
    return _permissions_dict(_get_paw().assets.get_asset_permissions(asset_id))


@mcp.tool()
def get_asset_effective_permissions(asset_id: str) -> Dict:
    """ Get an asset's effective permissions, including access inherited
    from parent folders/groups. """
    return _permissions_dict(_get_paw().assets.get_asset_effective_permissions(asset_id))


@mcp.tool()
def get_asset_types() -> List[Dict]:
    """ Get the catalog of PAW asset types and the attachment kinds each supports. """
    return _get_paw().assets.get_asset_types()


# --- Assets: write (destructive - see module docstring) ----------------------

@mcp.tool()
def create_asset(parent_id: str, name: str, type: str, content: Optional[Dict] = None,
                  custom_properties: Optional[Dict] = None, overwrite: bool = False) -> Dict:
    """ Create a new asset with content under the folder 'parent_id'. 'type'
    is an asset type name, e.g. 'dashboard' or 'folder'. If 'overwrite' is
    True, replaces an existing asset of the same name under that parent. """
    asset = _get_paw().assets.create_asset(
        parent_id, name=name, type=type, content=content,
        custom_properties=custom_properties, overwrite=overwrite)
    return _dict(asset)


@mcp.tool()
def update_asset_content(asset_id: str, content: Dict) -> str:
    """ DESTRUCTIVE: replaces an asset's entire content payload with 'content'.
    For books, use workbook_push(), which checks the book and versions it. """
    _get_paw().assets.update_asset_content(asset_id, content)
    return f"Content of asset '{asset_id}' updated."


@mcp.tool()
def delete_asset(asset_id: str) -> str:
    """ DESTRUCTIVE: permanently deletes a single asset by id. If it's a
    folder, everything under it is deleted too. """
    _get_paw().assets.delete_asset(asset_id)
    return f"Asset '{asset_id}' deleted."


@mcp.tool()
def bulk_copy(source_ids: List[str], target_id: str,
              conflict_resolution: str = "OVERWRITE") -> Dict:
    """ Copy one or more assets into the folder 'target_id'. With the default
    'OVERWRITE', a copy that collides by name with an existing asset merges
    into it instead of creating a duplicate. """
    return _get_paw().assets.bulk_copy(source_ids, target_id, conflict_resolution)


@mcp.tool()
def bulk_move(source_ids: List[str], target_id: str,
              conflict_resolution: str = "OVERWRITE") -> Dict:
    """ DESTRUCTIVE: moves one or more assets into the folder 'target_id'.
    Same name-collision behavior as bulk_copy(). """
    return _get_paw().assets.bulk_move(source_ids, target_id, conflict_resolution)


@mcp.tool()
def bulk_delete(asset_ids: List[str]) -> Dict:
    """ DESTRUCTIVE: permanently deletes one or more assets in a single call. """
    return _get_paw().assets.bulk_delete(asset_ids)


@mcp.tool()
def bulk_set_permissions(asset_ids: List[str], permissions: Optional[List[str]] = None,
                          user_ids: Optional[List[str]] = None,
                          group_ids: Optional[List[str]] = None,
                          inherit: bool = False, recursive: bool = False,
                          grants: Optional[List[Dict]] = None) -> Dict:
    """ DESTRUCTIVE: REPLACES the permissions of one or more assets. Grant
    'permissions' (e.g. ['list', 'open']) to user_ids/group_ids ('EVERYONE' is
    a valid group id), or pass several grants at once as 'grants' (a list of
    {'permissions': [...], 'users': [...], 'groups': [...]}). With inherit=True
    the assets inherit from their parent and the other arguments are ignored.
    Leaving yourself out can remove your own access. Ids are content-API ids
    (see the PAWPy README), not useradmin ids. """
    return _get_paw().assets.bulk_set_permissions(
        asset_ids, permissions=permissions, user_ids=user_ids, group_ids=group_ids,
        inherit=inherit, recursive=recursive, grants=grants)


# --- Design package: rules, references, icons --------------------------------

@mcp.resource("paw-design://instructions")
def design_instructions() -> str:
    """ How to work with PAW books here: the tool flow, then the design
    package's own project instructions. """
    return TOOL_FLOW + "\n" + _get_package().project_instructions()


@mcp.resource("paw-design://rules")
def design_rules_doc() -> str:
    """ PAW-design-rules.md: layout, colour, type, buttons, filters, charts. These rules win. """
    return _get_package().text("rules")


@mcp.resource("paw-design://json-guide")
def design_json_guide() -> str:
    """ PAW-json-guide.md: how a book's JSON is built and what is safe to change. """
    return _get_package().text("json-guide")


@mcp.resource("paw-design://icons")
def design_icons_doc() -> str:
    """ PAW-icons.md: the only icons allowed, with their SVG. """
    return _get_package().text("icons")


@mcp.resource("paw-design://reference/{name}")
def design_reference(name: str) -> str:
    """ A reference book from the design package, summarised: its tabs and
    widgets with ids, kinds, boxes and labels. """
    return _get_package().reference_summary(name)


@mcp.tool()
def design_read(document: str) -> str:
    """ Read a design package document: 'instructions' (start here), 'rules',
    'json-guide' or 'icons'. Same content as the paw-design:// resources. """
    if document == "instructions":
        return design_instructions()
    if document not in ("rules", "json-guide", "icons"):
        raise PawError("document must be 'instructions', 'rules', 'json-guide' or 'icons'")
    return _get_package().text(document)


@mcp.tool()
def design_list_references() -> List[str]:
    """ Names of the reference books (books built to the design rules). Read
    one with design_reference_summary(name). """
    return _get_package().reference_names()


@mcp.tool()
def design_reference_summary(name: str) -> str:
    """ A reference book's tabs and widgets (id, kind, box, label), to pick a
    component to copy with workbook_insert_reference_widget(). """
    return _get_package().reference_summary(name)


@mcp.tool()
def design_get_reference_widget(reference: str, ref: str) -> Dict:
    """ Describe one component of a reference book, found by id or label. A
    widget inside a group gives the whole group (composite components are
    copied whole). Insert it with workbook_insert_reference_widget(). """
    return describe(_get_package().get_reference_widget(reference, ref))


@mcp.tool()
def design_list_icons() -> List[str]:
    """ Names of the icons allowed by the design package (PAW-icons.md). """
    return _get_package().icon_names()


# --- Workbook sessions ---------------------------------------------------------

class _Session:
    def __init__(self, wb: Workbook, asset: Optional[Dict] = None, path: Optional[str] = None):
        self.wb = wb
        self.asset = asset  # {'id', 'name', 'path', 'type'} for a pulled book
        self.path = path    # for a local export


_sessions: Dict[str, _Session] = {}


def _session(book: str) -> _Session:
    s = _sessions.get(book)
    if s is not None:
        return s
    if history_key(book).startswith("file-"):
        wb = Workbook.open(book)
        s = _sessions[book] = _Session(wb, path=book)
        _save_stage(book, f"opened {book}")
        return s
    raise PawError(f"no session for book {book!r}: call workbook_pull({book!r}) first "
                   "(or workbook_open_workbook(path) for a local file)")


def _wb(book: str) -> Workbook:
    return _session(book).wb


def _meta(book: str, action: str) -> Dict:
    s = _sessions[book]
    return {"book": book, "asset": s.asset, "path": s.path, "last_action": action}


def _save_stage(book: str, message: str) -> Optional[str]:
    return _get_history().commit(history_key(book), _sessions[book].wb.doc, message,
                                 meta=_meta(book, message))


def _versioned(fn):
    """ Edit tools: after a successful change, save the book as a new version.
    Returns {'result': <the tool's result>, 'version': <id or None>}. """
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        result = fn(*args, **kwargs)
        book = bound.arguments["book"]
        details = ", ".join(f"{k}={v!r}" for k, v in bound.arguments.items()
                            if k != "book" and v is not None)
        version = _save_stage(book, f"{fn.__name__}({details[:300]})")
        return {"result": result, "version": version}
    return wrapper


@mcp.tool()
def workbook_pull(asset_id: str) -> Dict:
    """ Load a book from PAW into a session keyed by 'asset_id', and save it
    as the first version in the book history. Every workbook_*/design_* tool
    then takes this asset id as 'book'. Nothing goes back to PAW until
    workbook_push(). Replaces an existing session for this book, discarding
    its edits (they stay in the history). """
    paw = _get_paw()
    asset = paw.assets.get_asset(asset_id)
    content = paw.assets.get_asset_content(asset_id)
    # OData response metadata, not part of the book (a Ctrl+Q+/ export has none)
    content = {k: v for k, v in content.items() if not k.startswith("@odata.")}
    wb = Workbook(content)
    _sessions[asset_id] = _Session(wb, asset={"id": asset_id, "name": asset.name,
                                              "path": asset.path, "type": asset.type})
    version = _save_stage(asset_id, f"pulled '{asset.name}' from PAW")
    check = design_rules.check(wb)
    return {"book": asset_id, "name": asset.name, "path": asset.path, "version": version,
            "canvas": dict(zip(("width", "height"), wb.page_size())), "tabs": wb.list_tabs(),
            "design_errors": check["errors"], "design_warnings": check["warnings"]}


@mcp.tool()
def workbook_open_workbook(path: str) -> Dict:
    """ Open a local book export (JSON file) into a session keyed by 'path',
    and save it as a version. Replaces an existing session for that path. """
    _sessions.pop(path, None)
    s = _session(path)
    return {"book": path, "canvas": dict(zip(("width", "height"), s.wb.page_size())),
            "tabs": s.wb.list_tabs()}


@mcp.tool()
def workbook_new_book(path: str, name: str, tabs: List[str],
                      template: str = "single-table") -> Dict:
    """ Create a new, empty book (design rules §12 From scratch) as a local JSON
    file at 'path', with the given tab names, built on a reference book's page
    settings ('template', Laptop 1440 x 1440), and open it as a session keyed
    by 'path'. Push it to PAW later with workbook_push(path, 'copy',
    copy_name=..., copy_folder_id=...). """
    wb = Workbook.new_book(_get_package().reference(template), name, tabs)
    wb.path = path
    with open(path, "w", encoding="utf-8") as f:
        json.dump(wb.doc, f, indent=2, ensure_ascii=False)
    _sessions.pop(path, None)
    s = _session(path)
    return {"book": path, "name": name, "tabs": s.wb.list_tabs()}


@mcp.tool()
def workbook_close_workbook(book: str) -> str:
    """ Drop a book's session. Its versions stay in the history. """
    _sessions.pop(book, None)
    return f"Session for '{book}' closed."


@mcp.tool()
def workbook_save_workbook(book: str, out: Optional[str] = None, backup: bool = True,
                            allow_errors: bool = False) -> str:
    """ DESTRUCTIVE: write a session's book to a local file ('out', or the
    file it was opened from). Keeps a '.bak' unless backup=False. Refuses if
    the edits introduced validation errors, unless allow_errors=True. """
    out_path = _wb(book).save(out, backup=backup, allow_errors=allow_errors)
    return f"Book saved to '{out_path}'."


@mcp.tool()
def workbook_diff(book: str) -> List[str]:
    """ The edits made in this session, one line each. """
    return _wb(book).diff()


@mcp.tool()
def workbook_roundtrip_check(path: str) -> Dict:
    """ Load and re-serialise a local book file with no edits, to confirm the
    serializer round-trips it faithfully. """
    return roundtrip_check(path)


@mcp.tool()
def workbook_history(book: str, limit: int = 50) -> List[Dict]:
    """ The saved versions of a book, newest first (version id, date, what changed). """
    return _get_history().log(history_key(book), limit=limit)


@mcp.tool()
def workbook_restore(book: str, version: str) -> Dict:
    """ Load an earlier version (from workbook_history) into the session.
    Works after a server restart too: the session is rebuilt from the
    history. Checks compare against the book as last pulled. Saved as a new
    version; push it with workbook_push() if wanted. """
    history, key = _get_history(), history_key(book)
    doc = history.load(key, version)
    s = _sessions.get(book)
    if s is None:
        meta = history.meta(key)
        if meta is None:
            raise PawError(f"no history for book {book!r}")
        pulled = history.latest_pull(key)
        base = Workbook(history.load(key, pulled)) if pulled else Workbook(json.loads(json.dumps(doc)))
        s = _sessions[book] = _Session(base, asset=meta.get("asset"), path=meta.get("path"))
    baseline, baseline_msgs = s.wb.baseline_snapshot, s.wb._baseline
    s.wb = Workbook(doc, s.wb.path)
    s.wb.baseline_snapshot, s.wb._baseline = baseline, baseline_msgs
    new_version = _save_stage(book, f"restored version {version}")
    return {"book": book, "restored": version, "version": new_version, "tabs": s.wb.list_tabs()}


@mcp.tool()
def workbook_publish_history() -> str:
    """ Push the whole book history to the private GitHub repo set in
    PAW_BOOK_HISTORY_REMOTE, so every stage can be restored from there. The
    history holds book JSON, including query details: keep that repo private. """
    return _get_history().publish()


def _parent_folder_id(path: str) -> str:
    """ PAW has no parent id on an asset; walk its path ('shared/a/b/book')
    from the root folder down to the folder that holds it. """
    parts = [p for p in (path or "").strip("/").split("/") if p]
    if len(parts) < 2:
        raise PawError(f"can't find the folder of {path!r}; pass copy_folder_id")
    assets = _get_paw().assets
    folder = assets.get_asset_by_path(parts[0])
    for name in parts[1:-1]:
        match = [a for a in assets.get_child_assets(folder.asset_id) if a.name == name]
        if len(match) != 1:
            raise PawError(f"can't resolve folder {name!r} in {path!r}; pass copy_folder_id")
        folder = match[0]
    return folder.asset_id


@mcp.tool()
def workbook_push(book: str, target: str, copy_name: Optional[str] = None,
                  copy_folder_id: Optional[str] = None, allow_errors: bool = False,
                  original_id: Optional[str] = None) -> Dict:
    """ DESTRUCTIVE: write a book to PAW. 'target' is required:
    - 'copy': create a new book (default name '<name> - redesigned', in the
      same folder unless copy_folder_id is given). The original is untouched.
      A local file (e.g. a new book) is pushed this way with copy_folder_id
      and copy_name.
    - 'original': overwrite the book the session was pulled from; for a local
      file, the PAW book named by original_id (e.g. its earlier push).
    Ask the consultant which one, unless they said. Runs design_check first
    and refuses on errors unless allow_errors=True. Saves the push as a version. """
    s = _session(book)
    if target not in ("copy", "original"):
        raise PawError("target must be 'copy' or 'original'")
    if s.asset is None or (s.asset.get("id") is None and original_id):
        # a local file (e.g. a new book): as a new book, or over the PAW book it
        # was pushed to before (original_id)
        if target == "original" and original_id:
            a = _get_paw().assets.get_asset(original_id)
            s.asset = {"id": original_id, "name": a.name, "path": a.path, "type": a.type}
        elif target != "copy" or not copy_folder_id or not copy_name:
            raise PawError(f"{book!r} is a local file: push it with target='copy', "
                           "copy_folder_id and copy_name, or target='original' and original_id")
        else:
            s.asset = {"id": None, "name": copy_name, "path": None, "type": "dashboard"}
    check = design_rules.check(s.wb)
    if check["errors"] and not allow_errors:
        raise PawError("design_check found errors; fix them first (or pass allow_errors=True):\n"
                       + "\n".join("  - " + e for e in check["errors"]))
    assets = _get_paw().assets
    if target == "original":
        assets.update_asset_content(s.asset["id"], s.wb.doc)
        result = {"target": "original", "asset_id": s.asset["id"], "name": s.asset["name"]}
    else:
        folder_id = copy_folder_id or _parent_folder_id(s.asset["path"])
        name = copy_name or f"{s.asset['name']} - redesigned"
        new = assets.create_asset(folder_id, name=name, type=s.asset["type"], content=s.wb.doc)
        result = {"target": "copy", "asset_id": new.asset_id, "name": new.name,
                  "folder_id": folder_id}
    result["version"] = _get_history().commit(
        history_key(book), s.wb.doc,
        f"pushed to {result['target']} '{result['name']}' ({result['asset_id']})",
        meta=_meta(book, f"pushed to {result['target']}"), always=True)
    result["warnings"] = check["warnings"]
    return result


# -- workbook: read -----------------------------------------------------------

@mcp.tool()
def workbook_list_tabs(book: str) -> List[Dict]:
    """ Every tab of the book, with widget and sync counts. """
    return _wb(book).list_tabs()


@mcp.tool()
def workbook_list_widgets(book: str, tab: Optional[Union[str, int]] = None,
                           kind: Optional[str] = None) -> List[Dict]:
    """ Widgets of the book (group contents included, with their group's id),
    optionally on one tab (index or title) and/or of one kind prefix (e.g.
    'live', 'shape', 'text', 'actionButton', 'group'). """
    return _wb(book).list_widgets(tab=tab, kind=kind)


@mcp.tool()
def workbook_find_widgets(book: str, label: str) -> List[Dict]:
    """ Every widget whose label matches, each with its id. """
    return _wb(book).find_widgets(label)


@mcp.tool()
def workbook_describe_widget(book: str, ref: Union[str, int],
                              tab: Optional[Union[str, int]] = None) -> Dict:
    """ Full details of one widget. 'ref' is a widget id or a label; 'tab'
    scopes a label used on several tabs. """
    return _wb(book).describe_widget(ref, tab=tab)


@mcp.tool()
def workbook_get_palette(book: str) -> Dict:
    """ The book's custom colours, and the colour classes its widgets use. """
    return _wb(book).get_palette()


@mcp.tool()
def workbook_validate(book: str, new_only: bool = False) -> List[Dict]:
    """ Structural issues (duplicate ids, stale markup ids, broken tab links,
    unlisted colours). new_only=True shows only issues this session added.
    For the design package's checks, use design_check(). """
    return _wb(book).validate(new_only=new_only)


@mcp.tool(structured_output=False)  # returns an image, not JSON
def workbook_preview(book: str, tab: Union[str, int] = 0, scale: float = 0.6,
                     save_to: Optional[str] = None) -> List:
    """ A wireframe image of one tab as it stands in the session, before anything
    is pushed to PAW: real positions and sizes, fills, text, button roles and
    images; grids, selectors, single cells and charts are drawn as labelled
    placeholders (PAW draws their data). Use it to agree a design with the
    consultant, then build and push. 'scale' 0.6 shows a 1440 canvas 864 wide.
    The PNG is also saved (to 'save_to', or local/previews/). """
    from mcp.server.fastmcp import Image as McpImage
    from paw_mcp.preview import render_png
    wb = _wb(book)
    png = render_png(wb, tab, scale)
    path = save_to or os.path.join(REPO_ROOT, "local", "previews",
                                   f"{history_key(book)}-{wb._tab_title(wb._tab(tab))}.png"
                                   .replace(" ", "_"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(png)
    return [McpImage(data=png, format="png"), f"Preview of tab {wb._tab_title(wb._tab(tab))!r}, "
                                              f"saved to {path}"]


@mcp.tool()
def design_check(book: str) -> Dict:
    """ The book against the design package's 'Before handing back JSON' list
    and self-check: protected data (queries, data, links, IDs) unchanged,
    page settings, canvas, colours, shapes, selectors, reading order.
    workbook_push refuses while 'errors' is not empty. """
    return design_rules.check(_wb(book))


# -- workbook: edits (each saves a version) ------------------------------------

@mcp.tool()
@_versioned
def workbook_move_widget(book: str, ref: Union[str, int], x: Optional[float] = None,
                          y: Optional[float] = None, dx: float = 0, dy: float = 0,
                          tab: Optional[Union[str, int]] = None) -> Dict:
    """ Move a widget to (x, y) or by (dx, dy), in its own unit. """
    return _wb(book).move_widget(ref, x=x, y=y, dx=dx, dy=dy, tab=tab)


@mcp.tool()
@_versioned
def workbook_resize_widget(book: str, ref: Union[str, int], w: Optional[float] = None,
                            h: Optional[float] = None,
                            tab: Optional[Union[str, int]] = None) -> Dict:
    """ Resize a widget, in its own unit. """
    return _wb(book).resize_widget(ref, w=w, h=h, tab=tab)


@mcp.tool()
@_versioned
def workbook_align_widgets(book: str, refs: List[Union[str, int]], edge: str,
                            tab: Optional[Union[str, int]] = None) -> Dict:
    """ Align 2+ widgets on one edge (left|right|top|bottom|hcenter|vcenter). """
    return _wb(book).align_widgets(refs, edge, tab=tab)


@mcp.tool()
@_versioned
def workbook_distribute_widgets(book: str, refs: List[Union[str, int]], axis: str = "h",
                                 gap: Optional[float] = None,
                                 tab: Optional[Union[str, int]] = None) -> Dict:
    """ Space 3+ widgets evenly (or by an explicit gap) along 'h' or 'v'. """
    return _wb(book).distribute_widgets(refs, axis=axis, gap=gap, tab=tab)


@mcp.tool()
@_versioned
def workbook_reorder_widget(book: str, ref: Union[str, int], where: Optional[str] = None,
                             before: Optional[Union[str, int]] = None,
                             after: Optional[Union[str, int]] = None,
                             tab: Optional[Union[str, int]] = None) -> Dict:
    """ Change a widget's draw order: where='front'|'back', or before=/after= another widget. """
    return _wb(book).reorder_widget(ref, where=where, before=before, after=after, tab=tab)


@mcp.tool()
@_versioned
def workbook_add_palette_color(book: str, hex_color: str) -> Dict:
    """ Add a '#RRGGBB' colour to the book's custom palette (keeps its letter case). """
    return _wb(book).add_palette_color(hex_color)


@mcp.tool()
@_versioned
def workbook_set_color(book: str, ref: Union[str, int], fill: Optional[str] = None,
                        border: Optional[str] = None, dash: Optional[str] = None,
                        tab: Optional[Union[str, int]] = None) -> Dict:
    """ Set a widget's fill/border: a class ('color9', 'fill-color9',
    'transparent') or a '#RRGGBB' hex (added to the palette). The design
    package uses classes for widget fills. """
    return _wb(book).set_color(ref, fill=fill, border=border, dash=dash, tab=tab)


@mcp.tool()
@_versioned
def workbook_set_text(book: str, ref: Union[str, int], text: str,
                       tab: Optional[Union[str, int]] = None) -> Dict:
    """ Replace the innermost text of a text or button widget's first line,
    keeping its styling. """
    return _wb(book).set_text(ref, text, tab=tab)


@mcp.tool()
@_versioned
def workbook_add_shape(book: str, tab: Union[str, int], subtype: str, x: float, y: float,
                        w: float, h: float, fill: str = "transparent",
                        border: str = "transparent", dash: Optional[str] = None,
                        rotate: float = 0, svg: Optional[str] = None) -> Dict:
    """ Add a shape ('shapesSquare', 'shapesLine', or a custom 'svg'). Prefer
    copying a reference component with workbook_insert_reference_widget. """
    return _wb(book).add_shape(tab, subtype, x, y, w, h, fill=fill, border=border,
                               dash=dash, rotate=rotate, svg=svg)


@mcp.tool()
@_versioned
def workbook_add_icon(book: str, tab: Union[str, int], icon: str, x: float, y: float,
                       size: float = 16, ink: str = "#0f62fe") -> Dict:
    """ Add a Carbon icon from the design package (design_list_icons) in a
    square box, prepared as json-guide §6 says (viewBox 0 0 16 16, ink colour). """
    svg = _get_package().icon_svg(icon, ink=ink)
    return _wb(book).add_shape(tab, "icon", x, y, size, size, svg=svg)


@mcp.tool()
@_versioned
def workbook_add_text(book: str, tab: Union[str, int], text: str, x: float, y: float,
                       w: float = 300, h: float = 48, font_size: int = 20, bold: bool = True,
                       align: str = "left", fill: str = "transparent",
                       border: str = "transparent") -> Dict:
    """ Add a simple text label. Prefer copying a reference text widget with
    workbook_insert_reference_widget and workbook_set_text. """
    return _wb(book).add_text(tab, text, x, y, w=w, h=h, font_size=font_size, bold=bold,
                              align=align, fill=fill, border=border)


@mcp.tool()
@_versioned
def workbook_add_button(book: str, tab: Union[str, int], text: str, x: float, y: float,
                         w: float = 300, h: float = 48,
                         navigate_to: Optional[Union[str, int]] = None,
                         run_process: Optional[str] = None, font_size: int = 20,
                         bold: bool = True, align: str = "center", fill: str = "transparent",
                         border: str = "transparent", radius: int = 10) -> Dict:
    """ Add a button that opens another tab (navigate_to) and/or runs a process. """
    return _wb(book).add_button(tab, text, x, y, w=w, h=h, navigate_to=navigate_to,
                                run_process=run_process, font_size=font_size, bold=bold,
                                align=align, fill=fill, border=border, radius=radius)


@mcp.tool()
@_versioned
def workbook_insert_reference_widget(book: str, tab: Union[str, int], reference: str,
                                      ref: str, x: Optional[float] = None,
                                      y: Optional[float] = None) -> Dict:
    """ Copy a component from a reference book (see design_reference_summary)
    onto a tab, with fresh ids, at (x, y) px or its reference position. Its
    query, if any, is copied whole and never changed (a 'Connect data' UI pass). """
    node = _get_package().get_reference_widget(reference, ref)
    return _wb(book).insert_widget(tab, node, x=x, y=y)


@mcp.tool()
@_versioned
def workbook_replace_with_reference(book: str, ref: Union[str, int], reference: str,
                                     reference_ref: str,
                                     tab: Optional[Union[str, int]] = None) -> Dict:
    """ Rebuild a widget from a reference component (design rules §1: rebuild
    from the reference, move the client's content in). The widget keeps its
    ID, box, name, text, actions and draw order; only its look comes from
    the reference. E.g. a button rebuilt from a tertiary button in the
    'buttons' book, a title rebuilt from a table title in 'single-table'.
    Data widgets (grids, selectors, charts) can't be rebuilt this way. """
    node = _get_package().get_reference_widget(reference, reference_ref, whole_group=False)
    return _wb(book).replace_widget(ref, node, tab=tab)


def _book_link(book_id: str, tab: Optional[Union[str, int]], pass_context: bool) -> Dict:
    """ A link to a tab of another PAW book: name, path and tab ids read from PAW. """
    paw = _get_paw()
    asset = paw.assets.get_asset(book_id)
    target = Workbook({k: v for k, v in paw.assets.get_asset_content(book_id).items()
                       if not k.startswith("@odata.")})
    t = target._tab(tab if tab is not None else 0)
    return navigation_to_book(book_id, asset.name, asset.path, t["id"],
                              target._tab_title(t), pass_context=pass_context)


@mcp.tool()
@_versioned
def design_add_button(book: str, tab: Union[str, int], label: str, role: str = "tertiary",
                      open_tab: Optional[Union[str, int]] = None,
                      open_book_id: Optional[str] = None,
                      open_book_tab: Optional[Union[str, int]] = None,
                      pass_context: bool = True,
                      x: Optional[float] = None, y: Optional[float] = None) -> Dict:
    """ Add a design rules §8 button from the Buttons book: role 'primary',
    'tertiary' or 'danger' (with its trash-can icon and divider).
    - Link (optional, one of): open_tab = a tab of this book; open_book_id =
      another PAW book (asset id), opening open_book_tab (default its first
      tab), passing the current members if pass_context.
    - Placement: without x/y the button goes on the title row and the row is
      laid out by §8 (tertiaries first, primary last, right-aligned, danger
      first); with x/y it is placed there (e.g. a per-grid button).
    The package prefers the PAW application panel for navigation and has no
    Next/Back buttons: add navigation buttons only when the consultant asks. """
    if open_tab is not None and open_book_id:
        raise PawError("give open_tab or open_book_id, not both")
    wb = _wb(book)
    navigation = None
    if open_tab is not None:
        t = wb._tab(open_tab)
        navigation = navigation_to_tab(t["id"], wb._tab_title(t))
    elif open_book_id:
        navigation = _book_link(open_book_id, open_book_tab, pass_context)
    return design_rules.add_button(wb, _get_package(), tab, label, role=role,
                                   navigation=navigation, x=x, y=y)


@mcp.tool()
@_versioned
def design_layout(book: str, tab: Union[str, int], pattern: str,
                  grids: Optional[List[str]] = None,
                  titles: Optional[List[Optional[str]]] = None,
                  selectors: Optional[List[List[str]]] = None,
                  buttons: Optional[List[List[str]]] = None,
                  rows: Optional[int] = None, rebuild_titles: bool = True) -> Dict:
    """ Lay out a tab's grids by a design rules §12 table pattern: 'single',
    'stacked', 'split' (left 472 / right 872), 'summary-detail' (3 and 12 rows),
    or 'quad' (four half-width grids, a closest call, not a package pattern).
    Lists are per block, in reading order: grids (default: the tab's grids),
    titles (an existing title widget per grid, rebuilt from the reference table
    title keeping its ID; None = a new title from the grid's own name, if any),
    selectors (lists of selector ids per block; default: all on the first
    block) and buttons (lists of button ids, right-aligned on the block's title
    row). Rules are added where missing; old ones are reported, not removed.
    The tab must be in px (run design_convert_to_px first). """
    return design_rules.layout(_wb(book), _get_package(), tab, pattern, grids=grids,
                               titles=titles, selectors=selectors, buttons=buttons,
                               rows=rows, rebuild_titles=rebuild_titles)


@mcp.tool()
@_versioned
def design_layout_title_row(book: str, tab: Union[str, int]) -> Dict:
    """ Lay out the buttons already on a tab's title row by design rules §8. """
    return design_rules.layout_title_row(_wb(book), tab)


@mcp.tool()
@_versioned
def workbook_add_tab(book: str, title: str, copy_from: Optional[Union[str, int]] = None,
                     reference: Optional[str] = None,
                     after: Optional[Union[str, int]] = None, first: bool = False) -> Dict:
    """ Add a tab (sheet) to the book, with fresh IDs throughout:
    - copy_from only: a copy of that tab of this book, including its selector
      state, so its grids open on the same members;
    - reference + copy_from: a copy of a tab of a reference book (its data
      widgets keep the reference queries: connect them in PAW, a UI pass);
    - neither: an empty tab.
    Placed after 'after' (index or title), else after the copied tab, else
    last. The design package keeps a book's tab structure: add a tab only when
    the consultant asks, or for overflow (named '<tab name> <what moved>'). """
    package_doc = _get_package().reference(reference) if reference else None
    if reference and copy_from is None:
        raise PawError("give copy_from (a tab index or title of the reference book)")
    return _wb(book).add_tab(title, copy_from=copy_from, source_doc=package_doc, after=after,
                             first=first)


@mcp.tool()
@_versioned
def workbook_rename_tab(book: str, tab: Union[str, int], title: str) -> Dict:
    """ Rename a tab. The design package keeps tab names; rename only on request
    or in a new book. """
    return _wb(book).rename_tab(tab, title)


@mcp.tool()
@_versioned
def workbook_set_link(book: str, ref: Union[str, int], open_tab: Optional[Union[str, int]] = None,
                      open_book_id: Optional[str] = None,
                      open_book_tab: Optional[Union[str, int]] = None,
                      pass_context: bool = True,
                      tab: Optional[Union[str, int]] = None) -> Dict:
    """ Link a button (or the one button in a group, e.g. a Home link) that this
    session added: to a tab of this book, or to another PAW book. Buttons that
    were in the book when it was pulled are refused (existing links are a UI
    pass). No target removes the link. """
    wb = _wb(book)
    if open_tab is not None and open_book_id:
        raise PawError("give open_tab or open_book_id, not both")
    nav = None
    if open_tab is not None:
        t = wb._tab(open_tab)
        nav = navigation_to_tab(t["id"], wb._tab_title(t))
    elif open_book_id:
        nav = _book_link(open_book_id, open_book_tab, pass_context)
    return wb.set_link(ref, nav, tab=tab)


@mcp.tool()
@_versioned
def workbook_set_name(book: str, ref: Union[str, int], name: str,
                      tab: Optional[Union[str, int]] = None) -> Dict:
    """ Set a widget's name, e.g. 'Connect data: <what it shows>' for a
    placeholder data widget (design rules §12 From scratch). """
    return _wb(book).set_name(ref, name, tab=tab)


@mcp.tool()
@_versioned
def design_add_kpi_card(book: str, tab: Union[str, int], x: float, y: float,
                        label: str) -> Dict:
    """ Add a KPI card from the Charts book (§11): tile 232 x 120, label, value,
    arrow and delta cells. The cells keep the reference query as a placeholder
    and are named 'Connect data: <label>' (a UI pass). Cards go 264 apart. """
    return design_rules.add_kpi_card(_wb(book), _get_package(), tab, x, y, label)


@mcp.tool()
@_versioned
def design_add_intro_band(book: str, tab: Union[str, int], y: float, text: str,
                          lines: int = 2) -> Dict:
    """ Add an intro band (§12 Text page) for instructions: full content width,
    Gray 10, 'information' icon, 16px text of 'lines' lines. """
    return design_rules.add_intro_band(_wb(book), _get_package(), tab, y, text, lines=lines)


@mcp.tool()
@_versioned
def design_add_status(book: str, tab: Union[str, int], x: float, y: float, text: str,
                      name: str = "Status") -> Dict:
    """ Add a status pair (icon + word, §9) at x, y (a 44-high text box). """
    return design_rules.add_status(_wb(book), _get_package(), tab, x, y, text, name)


@mcp.tool()
@_versioned
def design_set_launcher_tile(book: str, tab: Union[str, int], tile: str, title: str,
                             description: str, icon: Optional[str] = None,
                             open_tab: Optional[Union[str, int]] = None) -> Dict:
    """ Fill a launcher tile (copied from the Launcher book): title, description,
    icon (from design_list_icons, no icon twice on a page) and a link to a tab of
    this book. 'tile' is the tile's button id. """
    wb = _wb(book)
    nav = None
    if open_tab is not None:
        t = wb._tab(open_tab)
        nav = navigation_to_tab(t["id"], wb._tab_title(t))
    return design_rules.set_launcher_tile(wb, _get_package(), tab, tile, title, description,
                                          icon=icon, navigation=nav)


@mcp.tool()
@_versioned
def design_add_nav_row(book: str, tab: Union[str, int], y: float = 136) -> Dict:
    """ Add a row of buttons, one per tab: the current tab primary, the others
    tertiary with a link. Not a design package component (it navigates from the
    PAW application panel): use only when the consultant asks for navigation. """
    return design_rules.add_nav_row(_wb(book), _get_package(), tab, y)


@mcp.tool()
@_versioned
def workbook_clone_widget(book: str, ref: Union[str, int], tab: Optional[Union[str, int]] = None,
                           dx: float = 20, dy: float = 20, force: bool = False,
                           from_tab: Optional[Union[str, int]] = None) -> Dict:
    """ Duplicate a widget (or group), optionally onto another tab, offset by
    (dx, dy). Live widgets refuse unless force=True (the copy is not wired to
    sync/pageContext). """
    return _wb(book).clone_widget(ref, tab=tab, dx=dx, dy=dy, force=force, from_tab=from_tab)


@mcp.tool()
@_versioned
def workbook_delete_widget(book: str, ref: Union[str, int], force: bool = False,
                            tab: Optional[Union[str, int]] = None) -> Dict:
    """ Remove a widget. Live widgets refuse unless force=True. List every
    removal in the change list (design rules §1). """
    return _wb(book).delete_widget(ref, force=force, tab=tab)


@mcp.tool()
@_versioned
def workbook_fix_duplicate_dom_ids(book: str) -> Dict:
    """ Remint colliding tooltip tokens and stale '*Editable' markup ids. Optional. """
    return {"fixed": _wb(book).fix_duplicate_dom_ids()}


# -- design operations (each saves a version) -----------------------------------

@mcp.tool()
@_versioned
def design_convert_to_px(book: str) -> Dict:
    """ Convert a book positioned in % to px (px = % x the source canvas),
    positioning absolute, canvas 1440 x 1440 (or 1920 if already 1920 wide). """
    return {"changes": design_rules.convert_to_px(_wb(book))}


@mcp.tool()
@_versioned
def design_fix_page_settings(book: str) -> Dict:
    """ Fit page off, positioning absolute, no tab strip colour, white page
    fill, page css as in the reference books (json-guide §3). """
    return {"changes": design_rules.fix_page_settings(_wb(book))}


@mcp.tool()
@_versioned
def design_fix_palette(book: str) -> Dict:
    """ List every customColor the book uses in properties.customColors.colors,
    in its exact letter case (json-guide §8). """
    return {"changes": design_rules.fix_palette(_wb(book))}


@mcp.tool()
@_versioned
def design_fit_rules(book: str) -> Dict:
    """ Make every full-width rule span the canvas, with its SVG viewBox and
    line rewritten to match (json-guide §6), e.g. after copying a 1440-wide
    reference rule into a 1920 book. """
    return {"changes": design_rules.fit_rules(_wb(book))}


@mcp.tool()
@_versioned
def design_restyle_selectors(book: str, tab: Optional[Union[str, int]] = None) -> Dict:
    """ Selectors to the default style: custom fill/border removed, 40 high,
    dropdown not list (design rules §4). Positions are not changed. """
    return {"changes": design_rules.restyle_selectors(_wb(book), tab=tab)}


@mcp.tool()
@_versioned
def design_restyle_grids(book: str, tab: Optional[Union[str, int]] = None) -> Dict:
    """ Grids to the reference grid's look: white fill, no custom border,
    reference styling keys where the book carries them. Header colours, row
    height and zero suppression come back as UI passes (they live in the
    query or on the server). Positions are not changed. """
    return design_rules.restyle_grids(_wb(book), _get_package(), tab=tab)


@mcp.tool()
@_versioned
def design_change_width(book: str, target: str) -> Dict:
    """ Laptop 1440 <-> Docked 1920 (json-guide §4). Only on request: the
    default width is Laptop. Widgets that fit no rule stay as they are and are
    listed as 'unclassified' for the self-check. """
    return design_rules.change_width(_wb(book), target)


@mcp.tool()
@_versioned
def design_apply_header_stack(book: str, tab: Union[str, int], book_name: str,
                               page_title: Optional[str] = None,
                               logo_data_uri: Optional[str] = None,
                               home_page: bool = False,
                               logo_ref: Optional[str] = None) -> Dict:
    """ Add the design rules §4 header stack to a tab, from the reference
    books: logo tile (the book's own logo image if 'logo_ref' names it, else a
    'data:' PNG/JPEG URI, else the placeholder), breadcrumb
    'Home / <book name>', page title (default: the tab name), header rule, and
    the Home link (an existing one is reused; a new one is unlinked, a UI
    pass). Old header widgets are reported in 'notes', not removed. """
    return design_rules.apply_header_stack(_wb(book), _get_package(), tab, book_name,
                                           page_title=page_title, logo_data_uri=logo_data_uri,
                                           home_page=home_page, logo_ref=logo_ref)


# --- Prompts ---------------------------------------------------------------------

@mcp.prompt()
def restyle_book(asset_id: str = "", home_book: str = "", notes: str = "") -> str:
    """ Apply the PAW design system to a book in PAW (the package's consultant prompt). """
    package = _get_package()
    lines = [TOOL_FLOW, package.project_instructions(), "", package.prompt("restyle")]
    if asset_id:
        lines += ["", f"The book: asset id {asset_id} (call workbook_pull first)."]
    if home_book:
        lines += [f"The home book is called {home_book!r}."]
    if notes:
        lines += [notes]
    return "\n".join(lines)


@mcp.prompt()
def new_page(description: str = "", folder_id: str = "") -> str:
    """ Build a new PAW page from scratch from the reference books (the package's
    'New page from scratch' prompt). """
    package = _get_package()
    lines = [TOOL_FLOW, package.project_instructions(), "", package.prompt("new-page")]
    lines += ["", "Start from a reference book: pull or open one as the base, or build into a "
                  "copy of an existing book. Push to a copy" +
              (f" in folder {folder_id}." if folder_id else ".")]
    if description:
        lines += ["", f"The page: {description}"]
    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run()
