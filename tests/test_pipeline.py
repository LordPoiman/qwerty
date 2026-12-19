import json
import subprocess

import pytest

from qwerty.analyzer import analyze_repo
from qwerty.bugfix import save_fix_functions, top_fix_functions
from qwerty.collector import collect_repo, parse_release_tag
from qwerty.models import connect
from qwerty.report import generate_reports
from qwerty.verify import verify_repo


def _git(args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def demo_repo(tmp_path):
    repo = tmp_path / "demo_repo"
    repo.mkdir()
    _git(["init", "-q"], repo)
    _git(["config", "user.email", "tester@example.com"], repo)
    _git(["config", "user.name", "tester"], repo)

    _write(repo / "demo" / "__init__.py", "# demo package\n")
    v1 = '''def double(x):
    return x * 2

def inc(x):
    return x + 1

def helper(a, b=1):
    return a + b

def obsolete(x):
    return x
'''
    _write(repo / "demo" / "utils.py", v1)
    _git(["add", "-A"], repo)
    _git(["commit", "-q", "-m", "init: add demo package"], repo)
    _git(["tag", "v0.1.0"], repo)

    v2 = '''def double(x):
    return x + x

def inc(x):
    return x + 2

def helper(a, b=1, c=0):
    return a + b + c

def new_api(y):
    return y
'''
    _write(repo / "demo" / "utils.py", v2)
    _git(["add", "-A"], repo)
    _git(["commit", "-q", "-m", "fix(utils): correct inc and double"], repo)
    _git(["tag", "v0.2.0"], repo)
    return repo


def test_release_tag_parsing():
    info = parse_release_tag("v2.32.5")
    assert info.version == "2.32.5"
    assert parse_release_tag("2.0.0") is not None
    assert parse_release_tag("2.0.0rc1") is None
    assert parse_release_tag("release-1") is None


def test_full_pipeline_on_demo_repo(demo_repo, tmp_path):
    conn = connect(tmp_path / "demo.sqlite3")

    summary = collect_repo(conn, demo_repo, "demo", progress=None)
    assert summary["commits"] == 2 and summary["release_tags"] == 2
    rows = conn.execute("SELECT message, is_fix, files_changed FROM qwerty WHERE repo='demo'").fetchall()
    by_fix = {r["is_fix"]: r for r in rows}
    assert by_fix[0]["files_changed"] == 2 and "init" in by_fix[0]["message"].lower()
    assert by_fix[1]["files_changed"] == 1 and "fix" in by_fix[1]["message"].lower()
    assert conn.execute("SELECT COUNT(*) FROM commit_file WHERE repo='demo'").fetchone()[0] == 3

    analyze = analyze_repo(conn, "demo", demo_repo, progress=None)
    assert analyze["tags_analyzed"] == 2
    assert analyze["api_changes"] == 3
    assert analyze["breaking_changes"] == 1  # removed obsolete (helper added default is compatible)
    snaps = conn.execute("SELECT tag, n_functions, avg_complexity FROM snapshot WHERE repo='demo' ORDER BY id").fetchall()
    assert [r["tag"] for r in snaps] == ["v0.1.0", "v0.2.0"]
    assert all(r["n_functions"] == 4 for r in snaps)
    assert all(r["avg_complexity"] == 1.0 for r in snaps)
    types = {r["change_type"]: (r["qualname"], r["breaking"]) for r in
             conn.execute("SELECT change_type, qualname, breaking FROM api_change WHERE repo='demo'")}
    assert types["added"][0] == "demo.utils.new_api"
    assert types["removed"] == ("demo.utils.obsolete", 1)
    assert types["signature_changed"] == ("demo.utils.helper", 0)

    funcs = top_fix_functions(conn, "demo", str(demo_repo))
    save_fix_functions(conn, "demo", funcs)

    verify = verify_repo(conn, "demo", demo_repo, progress=None)
    assert verify["compared"] == 2
    assert verify["equivalent"] == 1 and verify["different"] == 1
    cases = {r["qualname"]: r for r in conn.execute("SELECT * FROM verify_case WHERE repo='demo'")}
    assert cases["demo.utils.double"]["status"] == "equivalent"
    assert cases["demo.utils.inc"]["status"] == "different"
    assert "x=" in cases["demo.utils.inc"]["counterexample"]

    out_dir = tmp_path / "reports"
    report = generate_reports(conn, out_dir, repos=["demo"], progress=None)
    assert len(report["figures"]) == 4
    assert (out_dir / "index.html").exists() and (out_dir / "report_demo.html").exists()
    assert (out_dir / "summary_all.csv").exists()
    html = (out_dir / "report_demo.html").read_text(encoding="utf-8")
    assert "demo" in html and "qwerty" in html
    assert all((out_dir / "figures" / f).exists() for f in report["figures"])
    data = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    assert data["repos"][0]["fix_commits"] == 1
    conn.close()


def test_cli_run_end_to_end(demo_repo, tmp_path):
    import shutil
    from qwerty.cli import main

    data_dir = tmp_path / "data"
    (data_dir / "repos").mkdir(parents=True)
    shutil.copytree(demo_repo, data_dir / "repos" / "demo")
    rc = main(["--data-dir", str(data_dir), "run", "--repos", "demo"])
    assert rc == 0
    assert (data_dir / "db" / "qwerty.sqlite3").exists()
    assert (data_dir / "reports" / "index.html").exists()
    assert (data_dir / "reports" / "report_demo.html").exists()
    assert (data_dir / "reports" / "pipeline_summary.json").exists()
