"""命令行入口：python -m qwerty collect / analyze / verify / report / run。"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import __version__
from .analyzer import analyze_repo
from .bugfix import save_fix_functions, top_fix_functions
from .collector import collect_repo
from .models import connect
from .report import BASE_REPOS, generate_reports
from .verify import verify_repo

DEFAULT_DATA_DIR = Path(os.environ.get("QWERTY_DATA_DIR", r"qwerty-data"))


def _repos(value: str | None) -> list[str]:
    if not value:
        return list(BASE_REPOS)
    return [x.strip() for x in value.split(",") if x.strip()]


def _repo_path(data_dir: Path, name: str) -> Path:
    return data_dir / "repos" / name


def _db_path(data_dir: Path) -> Path:
    return data_dir / "db" / "qwerty.sqlite3"


def cmd_collect(args, data_dir: Path, conn) -> dict:
    out = {}
    for name in _repos(args.repos):
        path = _repo_path(data_dir, name)
        if not path.exists():
            print(f"[skip] {name}: 未找到仓库目录 {path}（请先 git clone）", file=sys.stderr)
            continue
        out[name] = collect_repo(conn, path, name)
    return out


def cmd_analyze(args, data_dir: Path, conn) -> dict:
    out = {}
    for name in _repos(args.repos):
        path = _repo_path(data_dir, name)
        if not path.exists():
            print(f"[skip] {name}: 未找到仓库目录 {path}", file=sys.stderr)
            continue
        summary = analyze_repo(conn, name, path, max_tags=getattr(args, "max_tags", None))
        try:
            funcs = top_fix_functions(conn, name, str(path), limit=10)
            save_fix_functions(conn, name, funcs)
            summary["top_fix_functions"] = funcs[:5]
        except Exception as exc:  # 热点函数为可选增强，失败不影响主流程
            summary["top_fix_functions_error"] = str(exc)
        out[name] = summary
    return out


def cmd_verify(args, data_dir: Path, conn) -> dict:
    out = {}
    for name in _repos(args.repos):
        path = _repo_path(data_dir, name)
        if not path.exists():
            print(f"[skip] {name}: 未找到仓库目录 {path}", file=sys.stderr)
            continue
        out[name] = verify_repo(conn, name, path)
    return out


def cmd_report(args, data_dir: Path, conn, pipeline_summary: dict | None = None) -> dict:
    return generate_reports(conn, data_dir / "reports", repos=_repos(args.repos),
                            pipeline_summary=pipeline_summary)


def cmd_run(args, data_dir: Path, conn) -> dict:
    t0 = time.time()
    summary = {"collect": {}, "analyze": {}, "verify": {}}
    summary["collect"] = cmd_collect(args, data_dir, conn)
    summary["analyze"] = cmd_analyze(args, data_dir, conn)
    summary["verify"] = cmd_verify(args, data_dir, conn)
    report = cmd_report(args, data_dir, conn, pipeline_summary=summary)
    summary["report"] = {k: v for k, v in report.items() if k != "repos"}
    summary["elapsed_seconds"] = round(time.time() - t0, 1)
    out_dir = data_dir / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "pipeline_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[done] 全流程耗时 {summary['elapsed_seconds']} 秒，报告目录：{out_dir}")
    return summary


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="qwerty", description="Python 开源项目演化分析工具（Git 历史 + ast/libcst + pysnooper + z3）")
    p.add_argument("--version", action="version", version=f"qwerty {__version__}")
    p.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR), help="数据目录（含 repos/、db/、reports/）")
    sub = p.add_subparsers(dest="command", required=True)
    for name, help_text in [
        ("collect", "采集提交历史与 release tag 到 SQLite"),
        ("analyze", "计算 AST 指标、API 签名与跨版本 API 差异"),
        ("verify", "对单表达式函数做 z3 等价性验证"),
        ("report", "生成 HTML 报告、图表与 CSV"),
        ("run", "依次执行 collect → analyze → verify → report"),
    ]:
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("--repos", default=None, help="逗号分隔的仓库名（默认 requests,flask,click,rich）")
        if name == "analyze":
            sp.add_argument("--max-tags", type=int, default=None, help="每个仓库最多分析最近 N 个 release tag")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir)
    for sub in ("repos", "db", "reports"):
        (data_dir / sub).mkdir(parents=True, exist_ok=True)
    conn = connect(_db_path(data_dir))
    try:
        if args.command == "collect":
            cmd_collect(args, data_dir, conn)
        elif args.command == "analyze":
            cmd_analyze(args, data_dir, conn)
        elif args.command == "verify":
            cmd_verify(args, data_dir, conn)
        elif args.command == "report":
            cmd_report(args, data_dir, conn)
        elif args.command == "run":
            cmd_run(args, data_dir, conn)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
