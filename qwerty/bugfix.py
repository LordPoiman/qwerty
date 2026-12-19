"""修复类提交识别与热点统计。"""
from __future__ import annotations

import re
import sqlite3
import subprocess
from collections import Counter

# 只在词边界上匹配，避免 prefix、fixture、debugger 之类的词被误判
FIX_RE = re.compile(r"(?i)\b(?:fix(?:es|ed)?|bug(?:fix)?|hotfix|crash)\b|修复")

_HUNK_RE = re.compile(r"^@@ [^@]+ @@\s*(.*)$")
_DEF_RE = re.compile(r"(?:async\s+)?def\s+([A-Za-z_]\w*)")


def classify_fix(message: str) -> int:
    """根据提交信息首行判断是否为修复类提交，返回 1 或 0。"""
    first_line = (message or "").strip().splitlines()[0] if (message or "").strip() else ""
    return 1 if FIX_RE.search(first_line) else 0


def summarize_repo(conn: sqlite3.Connection, repo: str) -> dict:
    """返回某个仓库的提交与修复概览。"""
    row = conn.execute(
        "SELECT COUNT(*) AS total, COALESCE(SUM(is_fix), 0) AS fixes FROM qwerty WHERE repo = ?",
        (repo,),
    ).fetchone()
    total = int(row["total"] or 0)
    fixes = int(row["fixes"] or 0)
    authors = conn.execute(
        "SELECT COUNT(DISTINCT author_email) AS n FROM qwerty WHERE repo = ?", (repo,)
    ).fetchone()["n"]
    return {
        "repo": repo,
        "commits": total,
        "fix_commits": fixes,
        "fix_ratio": round(fixes / total, 4) if total else 0.0,
        "contributors": int(authors or 0),
    }


def top_fix_files(conn: sqlite3.Connection, repo: str, limit: int = 10) -> list[dict]:
    """按修复提交次数统计热点源代码文件（仅统计 .py，排除 CHANGES/文档等）。"""
    rows = conn.execute(
        """
        WITH norm AS (
            SELECT commit_hash, insertions, deletions,
                   CASE WHEN path LIKE 'src/%' THEN substr(path, 5) ELSE path END AS p
            FROM commit_file
            WHERE repo = ? AND is_fix = 1 AND path LIKE '%.py'
        ), norm2 AS (
            SELECT commit_hash, insertions, deletions,
                   CASE WHEN p LIKE 'tests/%' THEN substr(p, 7) ELSE p END AS path
            FROM norm
        )
        SELECT path,
               COUNT(DISTINCT commit_hash) AS fix_count,
               COALESCE(SUM(insertions + deletions), 0) AS churn
        FROM norm2
        GROUP BY path
        ORDER BY fix_count DESC, churn DESC, path
        LIMIT ?
        """,
        (repo, limit),
    ).fetchall()
    return [{"path": r["path"], "fix_count": int(r["fix_count"]), "churn": int(r["churn"])} for r in rows]


def top_fix_functions(conn: sqlite3.Connection, repo: str, repo_path: str, limit: int = 10) -> list[dict]:
    """从修复提交的 diff hunk 头部提取函数名并统计频次（启发式近似）。

    使用 git log --stdin 一次性读取修复提交的补丁，只保留 *.py 文件，
    hunk 头 ``@@ ... @@ def foo(...)`` 中的函数名视为该次改动命中的函数。
    """
    hashes = [
        r["commit_hash"]
        for r in conn.execute(
            "SELECT commit_hash FROM qwerty WHERE repo = ? AND is_fix = 1", (repo,)
        ).fetchall()
    ]
    if not hashes:
        return []

    cmd = [
        "git", "-C", repo_path, "log", "--no-walk=unsorted", "--stdin",
        "-p", "--unified=0", "--pretty=format:@@@%H", "--", "*.py",
    ]
    proc = subprocess.run(cmd, input=("\n".join(hashes) + "\n").encode("utf-8"), capture_output=True)
    text = proc.stdout.decode("utf-8", errors="replace")

    counter: Counter[str] = Counter()
    for line in text.splitlines():
        if line.startswith("@@@") or line.startswith("+++") or line.startswith("---"):
            continue
        m = _HUNK_RE.match(line)
        if not m:
            continue
        ctx = m.group(1)
        dm = _DEF_RE.search(ctx)
        if dm:
            counter[dm.group(1)] += 1

    top = counter.most_common(limit)
    return [{"func": name, "fix_count": int(cnt)} for name, cnt in top]


def save_fix_functions(conn: sqlite3.Connection, repo: str, rows: list[dict]) -> None:
    conn.execute("DELETE FROM fix_function WHERE repo = ?", (repo,))
    conn.executemany(
        "INSERT INTO fix_function (repo, func, fix_count) VALUES (?, ?, ?)",
        [(repo, r["func"], r["fix_count"]) for r in rows],
    )
    conn.commit()
