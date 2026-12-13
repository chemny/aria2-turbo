"""Persist aria2 downloads and display them as logical projects."""
from contextlib import closing
import json
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import time

DB = Path(__file__).with_name("download-history.sqlite3")
TERMINAL = {"complete", "error", "removed"}
PROJECT_MARKER = ".aria2-download-project.json"
SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    bytes INTEGER,
    status TEXT NOT NULL,
    ended REAL NOT NULL,
    source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS download_members (
    id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    title TEXT NOT NULL,
    member TEXT NOT NULL
);
"""

UPSERT = """
INSERT INTO downloads VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT(id) DO UPDATE SET
    name = excluded.name,
    bytes = excluded.bytes,
    status = excluded.status,
    ended = excluded.ended,
    source = excluded.source
WHERE downloads.source = 'rpc' AND excluded.source = 'hook'
"""

PROJECTS = """
WITH classified AS (
    SELECT d.*, COALESCE(m.project, d.id) project,
           COALESCE(m.title, d.name) title, COALESCE(m.member, d.id) member
      FROM downloads d LEFT JOIN download_members m USING (id)
), versions AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY project, member ORDER BY ended DESC, id DESC) version
      FROM classified
), members AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY project ORDER BY ended DESC, id DESC) latest
      FROM versions WHERE version = 1
)
SELECT MAX(CASE WHEN latest = 1 THEN title END) name,
       SUM(bytes) bytes,
       CASE WHEN SUM(status = 'error') > 0 THEN 'error'
            WHEN SUM(status = 'removed') > 0 THEN 'removed' ELSE 'complete' END status,
       MAX(ended) ended, MAX(CASE WHEN latest = 1 THEN source END) source
  FROM members
 GROUP BY project
 ORDER BY ended DESC, project DESC
 LIMIT 10
"""


def setup(db):
    db.executescript(SCHEMA)


def project_for(path):
    if not path:
        return None
    path = re.sub(r"^/mnt/([a-z])/", r"\1:/", path, flags=re.I)
    file = PureWindowsPath(path)
    local_file = Path(file)
    if local_file.is_absolute():
        for directory in local_file.parents:
            marker = directory / PROJECT_MARKER
            try:
                config = json.loads(marker.read_text(encoding="utf-8"))
                project, title = config["id"], config["name"]
                if isinstance(project, str) and project.strip() and isinstance(title, str) and title.strip():
                    member = local_file.relative_to(directory).as_posix().casefold()
                    return "download-project:" + project, title, member
            except FileNotFoundError:
                continue
            except (OSError, ValueError, KeyError, TypeError):
                break
    return None


def write(rows, members=()):
    if not rows:
        return
    with closing(sqlite3.connect(DB, timeout=3)) as db, db:
        setup(db)
        db.executemany(UPSERT, rows)
        db.executemany("INSERT OR REPLACE INTO download_members VALUES (?, ?, ?, ?)", members)


def capture_stopped(items):
    now = time.time()
    rows, members = [], []
    for item in items:
        if item["status"] not in TERMINAL or not item["gid"] or not item["name"]:
            continue
        ident = "aria2:" + item["gid"]
        rows.append((ident, item["name"], item["total"] or item["completed"] or None,
                     item["status"], now, "rpc"))
        path = str(PureWindowsPath(item["dir"], item["name"])) if item.get("dir") else ""
        if item.get("dir", "").startswith("/"):
            path = item["dir"].rstrip("/") + "/" + item["name"]
        project = project_for(path)
        if project:
            members.append((ident, *project))
    write(rows, members)


def recent():
    with closing(sqlite3.connect(DB, timeout=3)) as db:
        setup(db)
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(PROJECTS)]


def complete(gid, name, size, path=""):
    if not re.fullmatch(r"[0-9a-fA-F]{16}", gid) or not name or int(size) < 0:
        raise ValueError("Invalid aria2 completion")
    ident = "aria2:" + gid
    project = project_for(path)
    write([(ident, name, int(size), "complete", time.time(), "hook")],
          [(ident, *project)] if project else [])


if __name__ == "__main__":
    import sys
    complete(*sys.argv[1:])
