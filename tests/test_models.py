import sqlite3

from qwerty.models import clear_repo_data, connect, fetch_qwerty, insert_qwerty, qwerty


def _rec(**over):
    base = dict(
        repo="demo", commit_hash="a" * 40, author_name="Alice", author_email="alice@example.com",
        authored_at="2024-01-01T08:00:00+08:00", message="init: hello", is_fix=0,
        files_changed=2, insertions=10, deletions=3,
    )
    base.update(over)
    return qwerty(**base)


def test_qwerty_entity_and_roundtrip(tmp_path):
    assert qwerty.__name__ == "qwerty"
    conn = connect(tmp_path / "t.sqlite3")
    assert insert_qwerty(conn, [_rec()]) == 1
    rows = fetch_qwerty(conn, "demo")
    assert len(rows) == 1
    r = rows[0]
    assert (r.repo, r.author_name, r.is_fix, r.insertions, r.deletions) == ("demo", "Alice", 0, 10, 3)
    assert r.id is not None
    conn.close()


def test_qwerty_table_named_qwerty_and_unique(tmp_path):
    conn = connect(tmp_path / "t.sqlite3")
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"qwerty", "commit_file", "tag", "snapshot", "api_symbol", "api_change", "verify_case"} <= names
    insert_qwerty(conn, [_rec(message="old")])
    insert_qwerty(conn, [_rec(message="new")])
    rows = fetch_qwerty(conn, "demo")
    assert len(rows) == 1 and rows[0].message == "new"
    conn.close()


def test_clear_repo_data_only_touches_target(tmp_path):
    conn = connect(tmp_path / "t.sqlite3")
    insert_qwerty(conn, [_rec(repo="a", commit_hash="1" * 40), _rec(repo="b", commit_hash="2" * 40)])
    conn.execute("INSERT INTO commit_file (repo, commit_hash, path) VALUES ('a', ?, 'x.py')", ("1" * 40,))
    clear_repo_data(conn, "a", ["qwerty", "commit_file"])
    assert fetch_qwerty(conn, "a") == []
    assert len(fetch_qwerty(conn, "b")) == 1
    assert conn.execute("SELECT COUNT(*) FROM commit_file").fetchone()[0] == 0
    conn.close()
