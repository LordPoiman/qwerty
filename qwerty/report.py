"""报告生成：pandas 聚合 + matplotlib 绘图 + jinja2 渲染 HTML。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from jinja2 import Environment, FileSystemLoader

from .bugfix import top_fix_files

BASE_REPOS = ["requests", "flask", "click", "rich"]
TEMPLATE_DIR = Path(__file__).parent / "templates"

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False
COLORS = ["#3b6ea5", "#d16b3c", "#4f9d69", "#8e6cae"]


def _fmt_date(value: str) -> str:
    return (value or "")[:10]


def collect_metrics(conn: sqlite3.Connection, repo: str) -> dict:
    """聚合单个仓库的报告所需指标。"""
    row = conn.execute(
        "SELECT COUNT(*) AS commits, COALESCE(SUM(is_fix),0) AS fixes, "
        "MIN(authored_at) AS first_date, MAX(authored_at) AS last_date "
        "FROM qwerty WHERE repo = ?",
        (repo,),
    ).fetchone()
    commits = int(row["commits"] or 0)
    fixes = int(row["fixes"] or 0)

    authors = pd.read_sql_query(
        "SELECT lower(author_email) AS email, COUNT(*) AS c FROM qwerty WHERE repo = ? "
        "GROUP BY lower(author_email) ORDER BY c DESC",
        conn, params=(repo,),
    )
    contributors = int(len(authors))
    top10_share = float(authors["c"].head(10).sum() / commits) if commits else 0.0

    monthly = pd.read_sql_query(
        "SELECT substr(authored_at,1,7) AS month, COUNT(*) AS commits FROM qwerty "
        "WHERE repo = ? GROUP BY month ORDER BY month",
        conn, params=(repo,),
    )

    snap_row = conn.execute(
        "SELECT tag, version, n_modules, n_classes, n_functions, avg_complexity, loc "
        "FROM snapshot WHERE repo = ? ORDER BY id DESC LIMIT 1",
        (repo,),
    ).fetchone()
    snapshot = dict(snap_row) if snap_row else {}
    n_tags = conn.execute("SELECT COUNT(*) FROM snapshot WHERE repo = ?", (repo,)).fetchone()[0]

    api_rows = conn.execute(
        "SELECT change_type, COUNT(*) AS c, COALESCE(SUM(breaking),0) AS b "
        "FROM api_change WHERE repo = ? GROUP BY change_type",
        (repo,),
    ).fetchall()
    api = {"added": 0, "removed": 0, "signature_changed": 0, "breaking": 0}
    for r in api_rows:
        if r["change_type"] in api:
            api[r["change_type"]] = int(r["c"])
        api["breaking"] += int(r["b"] or 0)
    api["total"] = api["added"] + api["removed"] + api["signature_changed"]

    ver_rows = conn.execute(
        "SELECT status, COUNT(*) AS c FROM verify_case WHERE repo = ? GROUP BY status",
        (repo,),
    ).fetchall()
    verify = {r["status"]: int(r["c"]) for r in ver_rows}

    return {
        "repo": repo,
        "commits": commits,
        "fix_commits": fixes,
        "fix_ratio_pct": round(fixes / commits * 100, 1) if commits else 0.0,
        "contributors": contributors,
        "top10_share_pct": round(top10_share * 100, 1),
        "first_date": _fmt_date(row["first_date"]),
        "last_date": _fmt_date(row["last_date"]),
        "n_tags": int(n_tags),
        "last_tag": snapshot.get("tag", ""),
        "n_modules": int(snapshot.get("n_modules", 0) or 0),
        "n_classes": int(snapshot.get("n_classes", 0) or 0),
        "n_functions": int(snapshot.get("n_functions", 0) or 0),
        "avg_complexity": float(snapshot.get("avg_complexity", 0) or 0),
        "loc": int(snapshot.get("loc", 0) or 0),
        "api": api,
        "verify_equivalent": verify.get("equivalent", 0),
        "verify_different": verify.get("different", 0),
        "top_files": top_fix_files(conn, repo, limit=10),
        "top_funcs": [
            {"func": r["func"], "fix_count": int(r["fix_count"])}
            for r in conn.execute(
                "SELECT func, fix_count FROM fix_function WHERE repo = ? "
                "ORDER BY fix_count DESC LIMIT 10", (repo,)
            ).fetchall()
        ],
        "_monthly": monthly,
    }


def _short_path(path: str, width: int = 34) -> str:
    return path if len(path) <= width else "..." + path[-(width - 3):]


def make_charts(metrics_list: list[dict], fig_dir: Path) -> list[str]:
    fig_dir.mkdir(parents=True, exist_ok=True)
    files: list[str] = []

    # 图 1：月度提交量
    fig, axes = plt.subplots(2, 2, figsize=(11, 6.5), sharex=False)
    for ax, m, color in zip(axes.flat, metrics_list, COLORS):
        df = m["_monthly"].copy()
        if not df.empty:
            df["month"] = pd.to_datetime(df["month"] + "-01")
            ax.plot(df["month"], df["commits"], color=color, linewidth=1.3)
            ax.fill_between(df["month"], df["commits"], color=color, alpha=0.15)
        ax.set_title(m["repo"], fontsize=12, fontweight="bold")
        ax.set_ylabel("月度提交数")
        ax.grid(alpha=0.25, linestyle="--", linewidth=0.6)
        ax.tick_params(labelsize=8)
    fig.suptitle("四个项目月度提交量变化", fontsize=14, fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    p = fig_dir / "fig_commits_monthly.png"
    fig.savefig(p, dpi=150)
    plt.close(fig)
    files.append(p.name)

    # 图 2：前十贡献者提交占比
    fig, ax = plt.subplots(figsize=(8, 4.2))
    names = [m["repo"] for m in metrics_list]
    shares = [m["top10_share_pct"] for m in metrics_list]
    bars = ax.bar(names, shares, color=COLORS, width=0.55)
    for bar, m in zip(bars, metrics_list):
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 1,
                f"{bar.get_height():.1f}%\n({m['contributors']}人)", ha="center", va="bottom", fontsize=9)
    ax.set_ylim(0, 110)
    ax.set_ylabel("前十贡献者提交占比 (%)")
    ax.set_title("贡献者集中度（前十贡献者提交占比）", fontsize=13, fontweight="bold")
    ax.grid(axis="y", alpha=0.25, linestyle="--", linewidth=0.6)
    fig.tight_layout()
    p = fig_dir / "fig_contributors.png"
    fig.savefig(p, dpi=150)
    plt.close(fig)
    files.append(p.name)

    # 图 3：修复热点文件 Top5
    fig, axes = plt.subplots(2, 2, figsize=(11, 6.5))
    for ax, m, color in zip(axes.flat, metrics_list, COLORS):
        top = m["top_files"][:5][::-1]
        labels = [_short_path(x["path"]) for x in top]
        vals = [x["fix_count"] for x in top]
        ax.barh(labels, vals, color=color, alpha=0.85)
        ax.set_title(m["repo"], fontsize=12, fontweight="bold")
        ax.tick_params(labelsize=8)
        for i, v in enumerate(vals):
            ax.text(v, i, f" {v}", va="center", fontsize=8)
        ax.grid(axis="x", alpha=0.25, linestyle="--", linewidth=0.6)
    fig.suptitle("修复提交命中的热点文件 Top5", fontsize=14, fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    p = fig_dir / "fig_hotspots.png"
    fig.savefig(p, dpi=150)
    plt.close(fig)
    files.append(p.name)

    # 图 4：API 变更汇总
    fig, ax = plt.subplots(figsize=(8.5, 4.4))
    categories = ["新增", "删除", "签名变更"]
    keys = ["added", "removed", "signature_changed"]
    width = 0.2
    idx = range(len(metrics_list))
    for j, (cat, key, color) in enumerate(zip(categories, keys, COLORS[:3])):
        vals = [m["api"][key] for m in metrics_list]
        ax.bar([i + (j - 1) * width for i in idx], vals, width=width, label=cat, color=color)
    ax.set_xticks(list(idx))
    ax.set_xticklabels([m["repo"] for m in metrics_list])
    ax.set_ylabel("变更数量")
    ax.set_title("相邻 release 之间公有 API 变更总量", fontsize=13, fontweight="bold")
    ax.legend()
    ax.grid(axis="y", alpha=0.25, linestyle="--", linewidth=0.6)
    fig.tight_layout()
    p = fig_dir / "fig_api_changes.png"
    fig.savefig(p, dpi=150)
    plt.close(fig)
    files.append(p.name)

    return files


def generate_reports(conn: sqlite3.Connection, out_dir: str | Path,
                     repos: list[str] | None = None,
                     pipeline_summary: dict | None = None, progress=print) -> dict:
    """生成每个仓库的 HTML 报告、汇总页、图表与 CSV。"""
    out_dir = Path(out_dir)
    fig_dir = out_dir / "figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    repos = repos or BASE_REPOS
    pipeline_summary = pipeline_summary or {}

    metrics_list = [collect_metrics(conn, r) for r in repos]
    for m in metrics_list:
        extra = (pipeline_summary.get("verify") or {}).get(m["repo"], {})
        m["verify_compared"] = extra.get("compared", m["verify_equivalent"] + m["verify_different"])
        m["verify_unsupported"] = extra.get("unsupported", 0)

    figures = make_charts(metrics_list, fig_dir)

    # CSV
    summary_rows = []
    for m in metrics_list:
        m["_monthly"].to_csv(out_dir / f"commits_monthly_{m['repo']}.csv", index=False, encoding="utf-8-sig")
        pd.DataFrame(m["top_files"]).to_csv(out_dir / f"hotspot_files_{m['repo']}.csv", index=False, encoding="utf-8-sig")
        summary_rows.append({
            "repo": m["repo"], "commits": m["commits"], "fix_commits": m["fix_commits"],
            "fix_ratio_pct": m["fix_ratio_pct"], "contributors": m["contributors"],
            "top10_share_pct": m["top10_share_pct"], "first_date": m["first_date"],
            "last_date": m["last_date"], "n_tags": m["n_tags"], "n_modules": m["n_modules"],
            "n_classes": m["n_classes"], "n_functions": m["n_functions"],
            "avg_complexity": m["avg_complexity"], "loc": m["loc"],
            "api_total": m["api"]["total"], "api_breaking": m["api"]["breaking"],
            "verify_equivalent": m["verify_equivalent"], "verify_different": m["verify_different"],
        })
    pd.DataFrame(summary_rows).to_csv(out_dir / "summary_all.csv", index=False, encoding="utf-8-sig")

    env = Environment(loader=FileSystemLoader(str(TEMPLATE_DIR)), autoescape=True)
    tpl = env.get_template("report.html.j2")
    public_metrics = [{k: v for k, v in m.items() if not k.startswith("_")} for m in metrics_list]
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    for m_public in public_metrics:
        html = tpl.render(repos=[m_public], figures=figures, single=True, generated_at=generated_at)
        (out_dir / f"report_{m_public['repo']}.html").write_text(html, encoding="utf-8")
    index_html = tpl.render(repos=public_metrics, figures=figures, single=False, generated_at=generated_at)
    (out_dir / "index.html").write_text(index_html, encoding="utf-8")

    result = {
        "out_dir": str(out_dir),
        "figures": figures,
        "repos": [{k: v for k, v in m.items() if not k.startswith("_")} for m in metrics_list],
    }
    (out_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if progress:
        progress(f"[report] {len(figures)} figures and {len(public_metrics)} repo reports written to {out_dir}")
    return result
