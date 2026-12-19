"""采集模块：用 GitPython 打开本地仓库，解析提交历史与 release tag 并写入 SQLite。"""
from __future__ import annotations

import re
import sqlite3
import subprocess
from dataclasses import dataclass
from pathlib import Path

from git import InvalidGitRepositoryError, NoSuchPathError, Repo

from .bugfix import classify_fix
from .models import clear_repo_data, insert_qwerty, qwerty

RELEASE_RE = re.compile(r"^v?(\d+(?:\.\d+)+)(.*)$")
PRE_RELEASE_RE = re.compile(r"^[.\-_]?(?:a|b|c|rc|alpha|beta|pre|dev)\d*", re.IGNORECASE)
FULL_RELEASE_RE = re.compile(r"^[.\-_]?(?:post|final)?\d*$", re.IGNORECASE)


@dataclass
class TagInfo:
    name: str
    version: str
    sort_key: tuple
    commit_hash: str
    date: str


def parse_release_tag(name: str) -> TagInfo | None:
    """解析形如 v2.32.5 / 8.1.7 / 13.9.4 的正式发布 tag；预发布 tag 返回 None。"""
    m = RELEASE_RE.match(name.strip())
    if not m:
        return None
    nums = [int(x) for x in m.group(1).split(".")]
    suffix = m.group(2) or ""
    if suffix and PRE_RELEASE_RE.match(suffix):
        return None
    if suffix and not FULL_RELEASE_RE.match(suffix):
        return None
    padded = tuple((nums + [0, 0, 0])[:3])
    return TagInfo(
        name=name.strip(),
        version=".".join(str(n) for n in nums),
        sort_key=(padded, suffix.lower()),
        commit_hash="",
        date="",
    )


def list_release_tags(repo: Repo) -> list[TagInfo]:
    """读取仓库中全部正式发布 tag，并按语义版本排序。"""
    tags: list[TagInfo] = []
    for tag in repo.tags:
        info = parse_release_tag(tag.name)
        if info is None:
            continue
        try:
            commit = tag.commit
        except Exception:
            continue
        info.commit_hash = commit.hexsha
        try:
            info.date = commit.committed_datetime.isoformat()
        except Exception:
            info.date = ""
        tags.append(info)
    tags.sort(key=lambda t: t.sort_key)
    return tags


def read_git_log(repo_path: str | Path) -> list[dict]:
    """一次 git log 调用读取全部非合并提交及 numstat 统计。"""
    cmd = [
        "git", "-C", str(repo_path), "log", "--no-merges", "--date=iso-strict",
        "--pretty=format:%x1e%H%x1f%an%x1f%ae%x1f%aI%x1f%B%x1f", "--numstat",
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", errors="replace")[:300])
    out = proc.stdout.decode("utf-8", errors="replace")

    commits: list[dict] = []
    for chunk in out.split("\x1e")[1:]:
        parts = chunk.split("\x1f")
        if len(parts) < 6:
            continue
        commit_hash, author_name, author_email, authored_at = parts[0].strip(), parts[1], parts[2], parts[3]
        message = parts[4].strip()
        stat_block = parts[5]
        files: list[tuple[str, int, int]] = []
        for line in stat_block.splitlines():
            if "\t" not in line:
                continue
            cols = line.split("\t")
            if len(cols) < 3:
                continue
            ins = int(cols[0]) if cols[0].isdigit() else 0
            dele = int(cols[1]) if cols[1].isdigit() else 0
            path = "\t".join(cols[2:])
            files.append((path, ins, dele))
        commits.append({
            "commit_hash": commit_hash,
            "author_name": author_name,
            "author_email": author_email,
            "authored_at": authored_at,
            "message": message,
            "is_fix": classify_fix(message),
            "files": files,
            "files_changed": len(files),
            "insertions": sum(f[1] for f in files),
            "deletions": sum(f[2] for f in files),
        })
    return commits


def collect_repo(conn: sqlite3.Connection, repo_path: str | Path, repo_name: str,
                 progress=print) -> dict:
    """采集单个仓库：提交记录 -> qwerty/commit_file 表，发布 tag -> tag 表。"""
    repo_path = Path(repo_path)
    try:
        repo = Repo(repo_path)
    except (InvalidGitRepositoryError, NoSuchPathError) as exc:
        raise ValueError(f"不是有效的 git 仓库：{repo_path}") from exc

    clear_repo_data(conn, repo_name, ["qwerty", "commit_file", "tag"])

    tags = list_release_tags(repo)
    conn.executemany(
        "INSERT OR REPLACE INTO tag (repo, name, version, commit_hash, tag_date) VALUES (?, ?, ?, ?, ?)",
        [(repo_name, t.name, t.version, t.commit_hash, t.date) for t in tags],
    )

    commits = read_git_log(repo_path)
    batch: list[qwerty] = []
    file_rows: list[tuple] = []
    for c in commits:
        batch.append(
            qwerty(
                repo=repo_name,
                commit_hash=c["commit_hash"],
                author_name=c["author_name"],
                author_email=c["author_email"],
                authored_at=c["authored_at"],
                message=c["message"],
                is_fix=c["is_fix"],
                files_changed=c["files_changed"],
                insertions=c["insertions"],
                deletions=c["deletions"],
            )
        )
        for path, ins, dele in c["files"]:
            file_rows.append((repo_name, c["commit_hash"], path, ins, dele, c["is_fix"]))
        if len(batch) >= 500:
            insert_qwerty(conn, batch)
            conn.executemany(
                "INSERT INTO commit_file (repo, commit_hash, path, insertions, deletions, is_fix) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                file_rows,
            )
            batch.clear()
            file_rows.clear()
    if batch:
        insert_qwerty(conn, batch)
        conn.executemany(
            "INSERT INTO commit_file (repo, commit_hash, path, insertions, deletions, is_fix) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            file_rows,
        )
    conn.commit()

    summary = {
        "repo": repo_name,
        "commits": len(commits),
        "release_tags": len(tags),
        "first_date": min((c["authored_at"] for c in commits), default=""),
        "last_date": max((c["authored_at"] for c in commits), default=""),
    }
    if progress:
        progress(
            f"[collect] {repo_name}: {summary['commits']} commits, "
            f"{summary['release_tags']} release tags ({summary['first_date'][:10]} ~ {summary['last_date'][:10]})"
        )
    return summary
