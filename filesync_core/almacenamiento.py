"""Carpeta de datos privados de la app y registro (log) a archivo."""

from __future__ import annotations

import logging
from pathlib import Path

from .platform_compat import app_data_root

APP_NAME = "FileSync Pro"
LOGGER = logging.getLogger("filesync_pro")


def get_app_storage_dir() -> Path:
    """Carpeta donde la app guarda sus datos privados (licencia, estado de
    procesos, logs): `%APPDATA%\\FileSync Pro` en Windows,
    `~/Library/Application Support/FileSync Pro` en macOS, o la carpeta
    personal del usuario si `APPDATA` no está definida. También configura,
    la primera vez, el logging a archivo (`filesync_pro.log`)."""
    base_dir = app_data_root() / APP_NAME
    base_dir.mkdir(parents=True, exist_ok=True)
    if not LOGGER.handlers:
        handler = logging.FileHandler(base_dir / "filesync_pro.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        LOGGER.addHandler(handler)
        LOGGER.setLevel(logging.INFO)
    return base_dir
