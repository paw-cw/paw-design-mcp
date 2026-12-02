# -*- coding: utf-8 -*-
""" Loads PAW connection details for the MCP server.

A real MCP client (e.g. Claude Desktop) sets these as plain environment
variables on the launched process - see the "env" block in the client's MCP
server config. For local development, the repo-root '.env' file (see
'.env.example') is also picked up as a fallback.
"""
import os

_ENV_KEYS = {
    "base_url": "PAW_BASE_URL",
    "access_token": "PAW_ACCESS_TOKEN",
}

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_ENV_FILE = os.path.join(REPO_ROOT, ".env")


def load_env_file(path: str = _ENV_FILE):
    """ Copy KEY=VALUE lines from '.env' into os.environ, without overriding
    variables the MCP client already set. """
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


def load_paw_connection() -> dict:
    """ Build PAWService kwargs from environment variables, falling back to
    the repo-root '.env' file if present.

    :raises RuntimeError: if 'base_url' or 'access_token' is missing
    """
    load_env_file()

    kwargs = {key: os.environ.get(env_key) for key, env_key in _ENV_KEYS.items()}
    kwargs = {key: value for key, value in kwargs.items() if value}

    if not kwargs.get("base_url"):
        raise RuntimeError("PAW_BASE_URL is not set (env var or repo-root '.env')")
    if not kwargs.get("access_token"):
        raise RuntimeError(
            "PAW_ACCESS_TOKEN is not set (env var or repo-root '.env'). PAWPy doesn't refresh "
            "tokens, so restart the server with a new token once it expires")

    return kwargs
