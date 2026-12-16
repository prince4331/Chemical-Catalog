"""Settings loading/saving with defaults, deep-merge and env-var overrides for secrets."""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
DEFAULT_SETTINGS_PATH = CONFIG_DIR / "settings.default.json"
SETTINGS_PATH = CONFIG_DIR / "settings.json"
ASSETS_DIR = PROJECT_ROOT / "assets"

# Secrets can be supplied by environment variables instead of being stored in settings.json.
# Env vars win over the file when they are set and non-empty.
ENV_OVERRIDES = {
    "B2B_AI_API_KEY": ("ai", "api_key"),
    "B2B_AI_BASE_URL": ("ai", "base_url"),
    "B2B_AI_MODEL": ("ai", "model"),
    "B2B_WEBSITE_TOKEN": ("website", "rest", "token"),
    "B2B_WEBSITE_USERNAME": ("website", "playwright", "username"),
    "B2B_WEBSITE_PASSWORD": ("website", "playwright", "password"),
    "B2B_FB_PAGE_ID": ("facebook", "page_id"),
    "B2B_FB_PAGE_TOKEN": ("facebook", "page_access_token"),
    "B2B_PHOTO_AI_API_KEY": ("product_photo", "ai_api_key"),
    "B2B_PEXELS_API_KEY": ("stock_photos", "pexels_api_key"),
    "B2B_PIXABAY_API_KEY": ("stock_photos", "pixabay_api_key"),
}


def deep_merge(base: dict, override: dict) -> dict:
    """Return a new dict where ``override`` is merged recursively into ``base``."""
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _set_path(data: dict, path: tuple, value: Any) -> None:
    node = data
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value


def _get_path(data: dict, path: tuple, default: Any = None) -> Any:
    node: Any = data
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node


def resolve_path(path_str: str | os.PathLike | None) -> Path | None:
    """Resolve a path from settings: absolute paths stay, relative ones are project-relative."""
    if not path_str:
        return None
    p = Path(os.path.expanduser(str(path_str)))
    return p if p.is_absolute() else (PROJECT_ROOT / p)


class Settings:
    """Thread-safe settings container.

    ``data`` holds the merged settings that are saved to disk.
    ``get()`` returns values with environment overrides applied (never written back).
    """

    def __init__(self, path: Path | None = None, default_path: Path | None = None):
        self.path = Path(path) if path else SETTINGS_PATH
        self.default_path = Path(default_path) if default_path else DEFAULT_SETTINGS_PATH
        self._lock = threading.RLock()
        self.data: dict = {}
        self.load()

    # ------------------------------------------------------------------ io
    def load(self) -> dict:
        with self._lock:
            defaults: dict = {}
            if self.default_path.exists():
                defaults = json.loads(self.default_path.read_text(encoding="utf-8"))
            user: dict = {}
            if self.path.exists():
                try:
                    user = json.loads(self.path.read_text(encoding="utf-8"))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"settings file is not valid JSON: {self.path}: {exc}") from exc
            self.data = deep_merge(defaults, user)
            # One-time switch to the new commercial ad look for settings saved before it existed.
            if user and "ad_style" not in (user.get("product_photo") or {}):
                if (user.get("brand") or {}).get("template") in (None, "product_hero", "product_studio",
                                                                 "corporate_blue", "clean_white", "dark_premium"):
                    self.data.setdefault("brand", {})["template"] = "commercial"
            # One-time: put the free stock photo libraries into the photo order, and stop asking the web
            # search for "25kg bag" photos (that made every ad show the same kind of bag).
            ph = self.data.setdefault("product_photo", {})
            if user and not ph.get("stock_added"):
                order = list(ph.get("order") or [])
                if order and "stock" not in order:
                    at = order.index("folder") + 1 if "folder" in order else 0
                    order.insert(at, "stock")
                    ph["order"] = order
                ph["stock_added"] = True
                im = self.data.setdefault("image_search", {})
                if im.get("query_suffix") == "25kg bag product photo":
                    im["query_suffix"] = "product"
            return self.data

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)

    # ------------------------------------------------------------- access
    def effective(self) -> dict:
        """Merged settings with env-var overrides applied (a copy)."""
        with self._lock:
            data = copy.deepcopy(self.data)
        for env, path in ENV_OVERRIDES.items():
            val = os.environ.get(env)
            if val:
                _set_path(data, path, val)
        return data

    def get(self, *path: str, default: Any = None) -> Any:
        return _get_path(self.effective(), tuple(path), default)

    def set(self, *path_and_value: Any) -> None:
        *path, value = path_and_value
        with self._lock:
            _set_path(self.data, tuple(path), value)

    def section(self, name: str) -> dict:
        return copy.deepcopy(self.effective().get(name, {}))

    def output_dir(self) -> Path:
        out = resolve_path(self.get("app", "output_dir", default="output")) or (PROJECT_ROOT / "output")
        out.mkdir(parents=True, exist_ok=True)
        return out
