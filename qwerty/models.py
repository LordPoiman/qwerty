"""数据模型：核心实体类 ``class qwerty`` 与 SQLite 表 ``qwerty`` 的定义和读写辅助。"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS qwerty (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    commit_hash TEXT NOT NULL,
    author_name TEXT,
    author_email TEXT,
    authored_at TEXT,
    message TEXT,
    is_fix INTEGER NOT NULL DEFAULT 0,
    files_changed INTEGER NOT NULL DEFAULT 0,
    insertions INTEGER NOT NULL DEFAULT 0,
    deletions INTEGER NOT NULL DEFAULT 0,
    UNIQUE (repo, commit_hash)
);

CREATE TABLE IF NOT EXISTS commit_file (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    commit_hash TEXT NOT NULL,
    path TEXT NOT NULL,
    insertions INTEGER NOT NULL DEFAULT 0,
    deletions INTEGER NOT NULL DEFAULT 0,
    is_fix INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS tag (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    commit_hash TEXT NOT NULL,
    tag_date TEXT,
    UNIQUE (repo, name)
);

CREATE TABLE IF NOT EXISTS snapshot (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    tag TEXT NOT NULL,
    version TEXT NOT NULL,
    commit_hash TEXT NOT NULL,
    n_modules INTEGER NOT NULL DEFAULT 0,
    n_classes INTEGER NOT NULL DEFAULT 0,
    n_functions INTEGER NOT NULL DEFAULT 0,
    avg_complexity REAL NOT NULL DEFAULT 0,
    loc INTEGER NOT NULL DEFAULT 0,
    UNIQUE (repo, tag)
);

CREATE TABLE IF NOT EXISTS api_symbol (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    tag TEXT NOT NULL,
    module TEXT NOT NULL,
    qualname TEXT NOT NULL,
    kind TEXT NOT NULL,
    signature TEXT NOT NULL,
    UNIQUE (repo, tag, qualname)
);

CREATE TABLE IF NOT EXISTS api_change (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    from_tag TEXT NOT NULL,
    to_tag TEXT NOT NULL,
    module TEXT NOT NULL,
    qualname TEXT NOT NULL,
    change_type TEXT NOT NULL,
    breaking INTEGER NOT NULL DEFAULT 0,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS fix_function (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    func TEXT NOT NULL,
    fix_count INTEGER NOT NULL,
    UNIQUE (repo, func)
);

CREATE TABLE IF NOT EXISTS verify_case (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    from_tag TEXT NOT NULL,
    to_tag TEXT NOT NULL,
    qualname TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT,
    counterexample TEXT
);

CREATE INDEX IF NOT EXISTS idx_commit_file_repo_path ON commit_file (repo, path);
CREATE INDEX IF NOT EXISTS idx_qwerty_repo_time ON qwerty (repo, authored_at);
CREATE INDEX IF NOT EXISTS idx_api_change_repo_to ON api_change (repo, to_tag);
"""


@dataclass
class qwerty:
    """一条提交记录，对应 SQLite 中的同名表 ``qwerty``。

    字段与表列一一对应：repo, commit_hash, author_name, author_email,
    authored_at, message, is_fix, files_changed, insertions, deletions。
    """

    repo: str
    commit_hash: str
    author_name: str
    author_email: str
    authored_at: str
    message: str
    is_fix: int = 0
    files_changed: int = 0
    insertions: int = 0
    deletions: int = 0
    id: int | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "qwerty":
        return cls(
            id=row["id"],
            repo=row["repo"],
            commit_hash=row["commit_hash"],
            author_name=row["author_name"] or "",
            author_email=row["author_email"] or "",
            authored_at=row["authored_at"] or "",
            message=row["message"] or "",
            is_fix=int(row["is_fix"] or 0),
            files_changed=int(row["files_changed"] or 0),
            insertions=int(row["insertions"] or 0),
            deletions=int(row["deletions"] or 0),
        )

    def to_tuple(self) -> tuple:
        return (
            self.repo,
            self.commit_hash,
            self.author_name,
            self.author_email,
            self.authored_at,
            self.message,
            self.is_fix,
            self.files_changed,
            self.insertions,
            self.deletions,
        )


QWERTY_COLUMNS = (
    "repo, commit_hash, author_name, author_email, authored_at, "
    "message, is_fix, files_changed, insertions, deletions"
)


def connect(db_path: str | Path) -> sqlite3.Connection:
    """打开（必要时创建）SQLite 数据库并初始化表结构。"""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    init_db(conn)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def insert_qwerty(conn: sqlite3.Connection, rows: Iterable[qwerty]) -> int:
    """批量写入提交记录（按 repo+commit_hash 去重覆盖）。"""
    data = [r.to_tuple() for r in rows]
    if not data:
        return 0
    conn.executemany(
        f"INSERT OR REPLACE INTO qwerty ({QWERTY_COLUMNS}) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        data,
    )
    return len(data)


def fetch_qwerty(conn: sqlite3.Connection, repo: str | None = None) -> list[qwerty]:
    sql = f"SELECT id, {QWERTY_COLUMNS} FROM qwerty"
    params: tuple = ()
    if repo:
        sql += " WHERE repo = ?"
        params = (repo,)
    sql += " ORDER BY authored_at, id"
    return [qwerty.from_row(row) for row in conn.execute(sql, params)]


def clear_repo_data(conn: sqlite3.Connection, repo: str, tables: Iterable[str] | None = None) -> None:
    """清空某个仓库在各表中的旧结果，便于重复运行。"""
    targets = list(tables) if tables is not None else [
        "qwerty", "commit_file", "tag", "snapshot", "api_symbol",
        "api_change", "fix_function", "verify_case",
    ]
    for table in targets:
        conn.execute(f"DELETE FROM {table} WHERE repo = ?", (repo,))
    conn.commit()
