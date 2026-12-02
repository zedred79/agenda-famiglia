"""Backup del database SQLite con rotazione."""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from app.config import get_settings

log = logging.getLogger("agenda.backup")
PREFIX = "agenda-"


def database_path() -> Path:
    url = get_settings().database_url
    if not url.startswith("sqlite:///") or url == "sqlite://":
        raise RuntimeError("Il backup funziona solo con un database SQLite su file.")
    return Path(url.removeprefix("sqlite:///"))


def make_backup(db_path: Path | None = None, backup_dir: Path | None = None, keep: int | None = None,
                now: datetime | None = None) -> Path:
    """Copia coerente del database (API di backup di SQLite, come `.backup`) e rotazione delle vecchie."""
    settings = get_settings()
    db_path = db_path or database_path()
    backup_dir = Path(backup_dir or settings.backup_dir)
    keep = settings.backup_keep if keep is None else keep
    now = now or datetime.now(settings.zone)
    backup_dir.mkdir(parents=True, exist_ok=True)

    target = backup_dir / f"{PREFIX}{now.strftime('%Y%m%d-%H%M%S')}.db"
    tmp = target.with_suffix(".tmp")
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    tmp.replace(target)  # niente backup a metà se qualcosa va storto

    old = sorted(backup_dir.glob(f"{PREFIX}*.db"))[:-keep] if keep > 0 else []
    for path in old:
        path.unlink(missing_ok=True)
    log.info("Backup %s creato, %d vecchi rimossi", target.name, len(old))
    return target
