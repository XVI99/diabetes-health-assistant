# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""Stopped-app SQLite/local-object backup and verify-before-copy restore drill."""

import argparse
import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

from diabetes_platform.core.config import ROOT


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1_048_576), b""):
            digest.update(block)
    return digest.hexdigest()


def login_session_tables(connection):
    """兼容当前学习工程和早期备份的会话表名，只允许固定白名单。"""
    existing = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    names = [name for name in ("login_sessions", "sessions") if name in existing]
    if not names:
        raise ValueError("personal database has no recognized login-session table")
    return names


def within(path, parent):
    value = path.resolve()
    if value == parent.resolve() or not value.is_relative_to(parent.resolve()):
        raise ValueError("path must stay below the designated backup/restore workspace")
    return value


def backup(root, output, stopped):
    if not stopped:
        raise ValueError("stop the only application process before taking a cross-resource backup")
    output = within(output, root / "artifacts/backups")
    if output.exists():
        raise ValueError("new backup directory required")
    sources = [root / "artifacts" / name for name in ("personal.sqlite", "analytics.sqlite")]
    if not all(path.is_file() for path in sources):
        raise ValueError("both learning SQLite databases must exist; remote DB backup uses separate vendor tools")
    for directory in (root / "artifacts/knowledge_uploads", root / "artifacts/predictor"):
        if directory.exists() and any(path.is_symlink() for path in directory.rglob("*")):
            raise ValueError("backup trees cannot contain symbolic links")
    output.mkdir(parents=True)
    for source in sources:
        with (
            sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as live,
            sqlite3.connect(output / source.name) as copied,
        ):
            live.backup(copied)
    # Restored sessions must not authenticate browsers from an old snapshot.
    with sqlite3.connect(output / "personal.sqlite") as connection:
        for name in login_session_tables(connection):
            connection.execute(f'DELETE FROM "{name}"')  # 表名来自固定白名单；不接受调用方拼接SQL
    for name in ("knowledge_uploads", "predictor"):
        source = root / "artifacts" / name
        if source.is_dir():
            shutil.copytree(source, output / name)
    manifest = {
        "format": "learning-local-backup-v1",
        "sessions_removed": True,
        "files": {path.relative_to(output).as_posix(): sha(path) for path in output.rglob("*") if path.is_file()},
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def restore(root, source, target):
    source = within(source, root / "artifacts/backups")
    target = within(target, root / "artifacts/restore-checks")
    if target.exists():
        raise ValueError("restore only into a new drill directory; never overwrite live data")
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("format") != "learning-local-backup-v1" or manifest.get("sessions_removed") is not True:
        raise ValueError("unsupported backup manifest")
    files = manifest["files"]
    if not {"personal.sqlite", "analytics.sqlite"}.issubset(files):
        raise ValueError("backup missing required database")
    for name, expected in files.items():
        path = within(source / name, source)
        parts = Path(name).parts
        if Path(name).is_absolute() or any(part in {"..", "."} for part in parts):
            raise ValueError("backup names must be plain relative paths")
        if parts[0] not in {"personal.sqlite", "analytics.sqlite", "knowledge_uploads", "predictor"}:
            raise ValueError("unexpected file in backup")
        if path.is_symlink() or sha(path) != expected:
            raise ValueError("backup hash mismatch")
    target.mkdir(parents=True)
    for name in files:
        destination = within(target / name, target)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, destination)
    for name in ("personal.sqlite", "analytics.sqlite"):
        with sqlite3.connect((target / name).as_uri() + "?mode=ro", uri=True) as connection:
            if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("restored database integrity check failed")
    with sqlite3.connect((target / "personal.sqlite").as_uri() + "?mode=ro", uri=True) as connection:
        for name in login_session_tables(connection):
            if connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]:
                raise ValueError("restored sessions must be empty")
    return {"restored_files": len(files), "database_integrity": "ok", "sessions": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["backup", "restore"])
    parser.add_argument("--path", type=Path, required=True, help="backup output, or existing backup for restore")
    parser.add_argument("--target", type=Path, help="new artifacts/restore-checks directory")
    parser.add_argument("--confirm-stopped", action="store_true")
    args = parser.parse_args()
    if args.action == "restore" and args.target is None:
        parser.error("restore requires --target")
    result = (
        backup(ROOT, args.path, args.confirm_stopped)
        if args.action == "backup"
        else restore(ROOT, args.path, args.target)
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
