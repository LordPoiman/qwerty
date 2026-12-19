import pytest

from qwerty.bugfix import classify_fix, summarize_repo, top_fix_files
from qwerty.models import connect


@pytest.mark.parametrize("message,expected", [
    ("fix(api): 修复空指针", 1),
    ("fixes #12 crash when input empty", 1),
    ("hotfix: revert broken build", 1),
    ("bugfix: wrong offset", 1),
    ("docs: update readme", 0),
    ("prefix compile support", 0),
    ("fixture cleanup for tests", 0),
    ("refactor: simplify parser", 0),
    ("修复扩展名判断错误", 1),
])
def test_classify_fix(message, expected):
    assert classify_fix(message) == expected


def test_classify_fix_uses_first_line_only():
    assert classify_fix("feat: add parser\n\nthis fix is mentioned only in body") == 0


def test_summarize_and_top_fix_files(tmp_path):
    conn = connect(tmp_path / "t.sqlite3")
    commits = [
        ("1" * 40, 1, "fix: a"),
        ("2" * 40, 1, "fix: a and b"),
        ("3" * 40, 0, "feat: a"),
        ("4" * 40, 1, "fix: b"),
    ]
    for h, is_fix, msg in commits:
        conn.execute(
            "INSERT INTO qwerty (repo, commit_hash, author_name, author_email, authored_at, message, "
            "is_fix, files_changed, insertions, deletions) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("demo", h, "dev", f"{h[0]}@x.com", "2024-01-0%sT00:00:00+08:00" % h[0], msg, is_fix, 1, 5, 5),
        )
    for h, path, churn in [("1" * 40, "a.py", 10), ("2" * 40, "a.py", 40), ("2" * 40, "b.py", 6),
                           ("3" * 40, "a.py", 99), ("4" * 40, "b.py", 8)]:
        conn.execute(
            "INSERT INTO commit_file (repo, commit_hash, path, insertions, deletions, is_fix) "
            "VALUES ('demo', ?, ?, ?, 0, ?)",
            (h, path, churn, 1 if h != "3" * 40 else 0),
        )
    conn.commit()

    s = summarize_repo(conn, "demo")
    assert s["commits"] == 4 and s["fix_commits"] == 3
    assert s["fix_ratio"] == pytest.approx(0.75)
    assert s["contributors"] == 4

    top = top_fix_files(conn, "demo", limit=5)
    assert len(top) == 2
    by_path = {t["path"]: t for t in top}
    assert by_path["a.py"]["fix_count"] == 2 and by_path["a.py"]["churn"] == 50
    assert by_path["b.py"]["fix_count"] == 2 and by_path["b.py"]["churn"] == 14
    conn.close()
