# -*- coding: utf-8 -*-
""" Version history for books: a local git repository with one commit per stage
(pull, every edit, every push to PAW), optionally published to a private
GitHub repository so any stage can be restored later.

Layout of the history repository:
    <key>/book.json    the book content, pretty-printed for readable diffs
    <key>/meta.json    where it came from (asset id, name, path) and the last action
where <key> is the PAW asset id, or 'file-<name>' for a local export.

Book JSON carries server, cube and member names inside its queries. Keep the
remote private.
"""
import json
import os
import re
import subprocess
from typing import Dict, List, Optional

from paw_mcp.connection import REPO_ROOT, load_env_file
from paw_mcp.paw_workbook import PawError


def _truthy(value: Optional[str]) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def history_key(book: str) -> str:
    """Folder name for a session: the asset id as is, or 'file-<stem>' for a path."""
    if os.path.sep in book or "/" in book or book.lower().endswith((".json", ".txt")):
        stem = os.path.splitext(os.path.basename(book))[0]
        return "file-" + (re.sub(r"[^A-Za-z0-9._-]+", "_", stem) or "book")
    return re.sub(r"[^A-Za-z0-9._-]+", "_", book)


class BookHistory:
    def __init__(self, folder: Optional[str] = None, remote: Optional[str] = None,
                 auto_publish: Optional[bool] = None):
        load_env_file()
        self.folder = os.path.abspath(folder or os.environ.get("PAW_BOOK_HISTORY_DIR")
                                      or os.path.join(REPO_ROOT, "book-history"))
        self.remote = remote if remote is not None else (os.environ.get("PAW_BOOK_HISTORY_REMOTE") or None)
        self.auto_publish = (auto_publish if auto_publish is not None
                             else _truthy(os.environ.get("PAW_BOOK_HISTORY_AUTO_PUBLISH")))
        os.makedirs(self.folder, exist_ok=True)
        if not os.path.isdir(os.path.join(self.folder, ".git")):
            self._git("init", "-q", "-b", "master")
        if not self._git("config", "user.email", check=False).strip():
            self._git("config", "user.name", "PAW MCP")
            self._git("config", "user.email", "paw-mcp@localhost")

    def _git(self, *args: str, check: bool = True) -> str:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        res = subprocess.run(["git", *args], cwd=self.folder, capture_output=True, text=True,
                             encoding="utf-8", env=env)
        if check and res.returncode != 0:
            raise PawError(f"git {' '.join(args[:2])} failed in {self.folder}: "
                           f"{(res.stderr or res.stdout).strip()}")
        return res.stdout

    def commit(self, key: str, doc: dict, message: str, meta: Optional[Dict] = None,
               always: bool = False) -> Optional[str]:
        """Save a stage. Returns the new version id, or None if the book did not
        change. always=True records the stage anyway (e.g. a push to PAW)."""
        os.makedirs(os.path.join(self.folder, key), exist_ok=True)
        with open(os.path.join(self.folder, key, "book.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(doc, f, indent=2, ensure_ascii=False)
            f.write("\n")
        # a stage is a change to the book itself; a tool that changed nothing adds no version
        if not always and not self._git("status", "--porcelain", "--", f"{key}/book.json").strip():
            return None
        if meta is not None:
            with open(os.path.join(self.folder, key, "meta.json"), "w", encoding="utf-8", newline="\n") as f:
                json.dump(meta, f, indent=2, ensure_ascii=False)
                f.write("\n")
        self._git("add", "--", key)
        self._git("commit", "-q", "--allow-empty", "-m", f"[{key}] {message}"[:2000])
        version = self._git("rev-parse", "--short", "HEAD").strip()
        if self.auto_publish and self.remote:
            self.publish()
        return version

    def log(self, key: str, limit: int = 50) -> List[Dict]:
        out = self._git("log", f"-n{int(limit)}", "--format=%h%x1f%ad%x1f%s", "--date=iso",
                        "--", key, check=False)
        rows = []
        for line in out.splitlines():
            version, date, subject = (line.split("\x1f") + ["", ""])[:3]
            rows.append({"version": version, "date": date,
                         "message": re.sub(r"^\[[^\]]*\]\s*", "", subject)})
        return rows

    def meta(self, key: str) -> Optional[Dict]:
        """The latest meta.json of a book (where it came from), or None."""
        path = os.path.join(self.folder, key, "meta.json")
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def latest_pull(self, key: str) -> Optional[str]:
        """Version id of the most recent 'pulled ...' or 'opened ...' stage."""
        for row in self.log(key, limit=1000):
            if row["message"].startswith(("pulled ", "opened ")):
                return row["version"]
        return None

    def load(self, key: str, version: str) -> dict:
        if not re.fullmatch(r"[0-9a-fA-F]{4,40}", version or ""):
            raise PawError(f"version {version!r} is not a commit id from workbook_history()")
        return json.loads(self._git("show", f"{version}:{key}/book.json"))

    def publish(self) -> str:
        """Push the whole history to the configured remote (PAW_BOOK_HISTORY_REMOTE)."""
        if not self.remote:
            raise PawError("PAW_BOOK_HISTORY_REMOTE is not set: create a private GitHub repo "
                           "and put its URL there")
        current = self._git("remote", "get-url", "origin", check=False).strip()
        if not current:
            self._git("remote", "add", "origin", self.remote)
        elif current != self.remote:
            self._git("remote", "set-url", "origin", self.remote)
        self._git("push", "-q", "origin", "master")
        return f"history published to {self.remote}"
