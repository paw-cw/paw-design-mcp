# -*- coding: utf-8 -*-
""" Shared fixtures. Tests that need the PAW design package skip unless
PAW_DESIGN_DIR (env var or repo-root '.env') points at it. """
import glob
import json
import os

import pytest

from paw_mcp.connection import load_env_file

load_env_file()
DESIGN_DIR = os.environ.get("PAW_DESIGN_DIR", "")
needs_package = pytest.mark.skipif(not os.path.isdir(DESIGN_DIR),
                                   reason="PAW_DESIGN_DIR not set - see .env.example")


def book_files():
    if not os.path.isdir(DESIGN_DIR):
        return []
    return (sorted(glob.glob(os.path.join(DESIGN_DIR, "PAW-reference-*.json")))
            + sorted(glob.glob(os.path.join(DESIGN_DIR, "examples", "*.txt"))))


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture
def package():
    from paw_mcp.design_package import DesignPackage
    return DesignPackage(DESIGN_DIR)


@pytest.fixture
def cogs():
    """The COGS example book (% positions, 1280 x 720, Fit page on)."""
    from paw_mcp.paw_workbook import Workbook
    return Workbook(load(os.path.join(DESIGN_DIR, "examples", "4. COGS.txt")))
