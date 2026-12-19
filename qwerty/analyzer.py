"""静态分析模块：ast 复杂度指标 + libcst 公有 API 签名提取与跨版本差异。"""
from __future__ import annotations

import warnings

warnings.filterwarnings("ignore", category=SyntaxWarning)
import ast
import io
import sqlite3
import subprocess
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

import libcst as cst

from .collector import parse_release_tag

_BRANCH_NODES = (
    ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler,
    ast.With, ast.AsyncWith, ast.IfExp,
)


@dataclass
class ModuleMetrics:
    module: str
    n_classes: int = 0
    n_functions: int = 0
    total_complexity: int = 0
    loc: int = 0


@dataclass
class ApiSymbol:
    module: str
    qualname: str
    kind: str
    signature: str
    params: tuple = field(default_factory=tuple)


def compute_complexity(func_node: ast.AST) -> int:
    """圈复杂度近似值：基准 1；每个分支节点 +1，每个布尔运算符 +1。"""
    score = 1
    for node in ast.walk(func_node):
        if isinstance(node, _BRANCH_NODES):
            score += 1
        elif isinstance(node, ast.BoolOp):
            score += max(0, len(node.values) - 1)
    return score


def module_metrics(module_name: str, source: str) -> ModuleMetrics:
    tree = ast.parse(source)
    classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    total = sum(compute_complexity(f) for f in funcs)
    return ModuleMetrics(
        module=module_name,
        n_classes=len(classes),
        n_functions=len(funcs),
        total_complexity=total,
        loc=len(source.splitlines()),
    )


def _param_text(param: cst.Param, mod: cst.Module) -> str:
    name = param.name.value
    if param.default is not None:
        try:
            default_src = mod.code_for_node(param.default).strip()
        except Exception:
            default_src = "..."
        return f"{name}={default_src}"
    return name


def _signature(node: cst.FunctionDef, mod: cst.Module) -> tuple[str, tuple]:
    params = node.params
    parts: list[str] = []
    infos: list[tuple[str, bool]] = []
    for p in params.posonly_params:
        parts.append(_param_text(p, mod))
        infos.append((p.name.value, p.default is not None))
    if params.posonly_params:
        parts.append("/")
    for p in params.params:
        parts.append(_param_text(p, mod))
        infos.append((p.name.value, p.default is not None))
    star = params.star_arg
    if isinstance(star, cst.Param):
        parts.append("*" + _param_text(star, mod))
    elif params.kwonly_params:
        parts.append("*")
    for p in params.kwonly_params:
        parts.append(_param_text(p, mod))
        infos.append((p.name.value, p.default is not None))
    if params.star_kwarg is not None:
        parts.append("**" + _param_text(params.star_kwarg, mod))
    return "(" + ", ".join(parts) + ")", tuple(infos)


class _SignatureVisitor(cst.CSTVisitor):
    def __init__(self, mod: cst.Module, module_name: str):
        self.mod = mod
        self.module = module_name
        self.classes: list[str] = []
        self.func_depth = 0
        self.symbols: dict[str, ApiSymbol] = {}

    def _hidden(self, name: str) -> bool:
        return name.startswith("_") or any(c.startswith("_") for c in self.classes)

    def visit_ClassDef(self, node: cst.ClassDef) -> None:
        name = node.name.value
        if self.func_depth == 0 and not self._hidden(name):
            qn = ".".join([self.module] + self.classes + [name])
            bases = []
            for b in node.bases:
                try:
                    bases.append(self.mod.code_for_node(b.value).strip())
                except Exception:
                    bases.append("?")
            self.symbols[qn] = ApiSymbol(
                module=self.module, qualname=qn, kind="class",
                signature="(" + ", ".join(bases) + ")",
            )
        self.classes.append(name)

    def leave_ClassDef(self, node: cst.ClassDef) -> None:
        self.classes.pop()

    def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
        name = node.name.value
        if self.func_depth == 0 and not self._hidden(name):
            qn = ".".join([self.module] + self.classes + [name])
            kind = "method" if self.classes else "function"
            sig, infos = _signature(node, self.mod)
            self.symbols[qn] = ApiSymbol(module=self.module, qualname=qn, kind=kind, signature=sig, params=infos)
        self.func_depth += 1

    def leave_FunctionDef(self, node: cst.FunctionDef) -> None:
        self.func_depth -= 1


def extract_signatures(source: str, module_name: str) -> dict[str, ApiSymbol]:
    """用 libcst 提取模块中的公有类与公有函数 / 方法签名。"""
    mod = cst.parse_module(source)
    visitor = _SignatureVisitor(mod, module_name)
    mod.visit(visitor)
    return visitor.symbols


def is_compatible_change(old_params: tuple, new_params: tuple) -> bool:
    """判断签名变化是否兼容：仅允许在末尾追加带默认值的参数或放宽默认值。"""
    if len(new_params) < len(old_params):
        return False
    for (on, od), (nn, nd) in zip(old_params, new_params[: len(old_params)]):
        if on != nn:
            return False
        if od and not nd:
            return False
    return all(has_default for _, has_default in new_params[len(old_params):])


def diff_symbols(old: dict[str, ApiSymbol], new: dict[str, ApiSymbol],
                 repo: str, from_tag: str, to_tag: str) -> list[dict]:
    """比较相邻两个 tag 的符号表，返回 api_change 行列表。"""
    rows: list[dict] = []
    for qn in sorted(set(new) - set(old)):
        s = new[qn]
        rows.append({
            "repo": repo, "from_tag": from_tag, "to_tag": to_tag, "module": s.module,
            "qualname": qn, "change_type": "added", "breaking": 0,
            "detail": f"新增 {s.kind} {s.signature}",
        })
    for qn in sorted(set(old) - set(new)):
        s = old[qn]
        rows.append({
            "repo": repo, "from_tag": from_tag, "to_tag": to_tag, "module": s.module,
            "qualname": qn, "change_type": "removed", "breaking": 1,
            "detail": f"删除 {s.kind} {s.signature}",
        })
    for qn in sorted(set(old) & set(new)):
        o, n = old[qn], new[qn]
        if o.params == n.params:
            continue
        compatible = is_compatible_change(o.params, n.params)
        rows.append({
            "repo": repo, "from_tag": from_tag, "to_tag": to_tag, "module": n.module,
            "qualname": qn, "change_type": "signature_changed",
            "breaking": 0 if compatible else 1,
            "detail": f"{o.signature} -> {n.signature}",
        })
    return rows


def detect_package_prefix(repo_path: str | Path, tag: str, name: str) -> str | None:
    """定位某个 tag 下包的根目录（兼容根目录 <name>/ 与 src/<name>/ 两种布局）。"""
    proc = subprocess.run(
        ["git", "-C", str(repo_path), "ls-tree", "-r", "--name-only", tag],
        capture_output=True,
    )
    if proc.returncode != 0:
        return None
    paths = set(proc.stdout.decode("utf-8", errors="replace").splitlines())
    for cand in (f"{name}/__init__.py", f"src/{name}/__init__.py"):
        if cand in paths:
            return cand.rsplit("/", 1)[0]
    return None


def load_package_sources(repo_path: str | Path, tag: str, name: str) -> tuple[dict[str, str], str | None]:
    """用 git archive 读取某个 tag 下包目录内的 .py 文件，返回 {模块名: 源码}（跳过 vendored 目录与包内测试目录）。"""
    prefix = detect_package_prefix(repo_path, tag, name)
    if not prefix:
        return {}, None
    proc = subprocess.run(
        ["git", "-C", str(repo_path), "archive", "--format=tar", tag, prefix],
        capture_output=True,
    )
    if proc.returncode != 0:
        return {}, prefix
    pkg_root = prefix.split("/")[-1]
    sources: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tf:
        for member in tf:
            if not member.isfile() or not member.name.endswith(".py"):
                continue
            rel = member.name[len(prefix) + 1:]
            if not rel.endswith(".py"):
                continue
            dir_parts = rel.split("/")[:-1]
            if any(part in {"packages", "_vendor", "vendor", "vendored", "tests", "testsuite", "test"}
                   for part in dir_parts):
                continue  # 忽略随包内置的第三方 vendored 代码与包内测试套件
            dir_parts = rel.split("/")[:-1]
            if any(part in {"packages", "_vendor", "vendor", "vendored", "tests", "testsuite", "test"}
                   for part in dir_parts):
                continue  # 忽略随包内置的第三方 vendored 代码与包内测试套件
            extracted = tf.extractfile(member)
            if extracted is None:
                continue
            text = extracted.read().decode("utf-8", errors="replace")
            module = pkg_root + "." + rel[:-3].replace("/", ".")
            if module.endswith(".__init__"):
                module = module[: -len(".__init__")]
            sources[module] = text
    return sources, prefix


def analyze_repo(conn: sqlite3.Connection, repo_name: str, repo_path: str | Path,
                 max_tags: int | None = None, progress=print) -> dict:
    """对某仓库各 release tag 做静态指标与 API 演化分析并写入数据库。"""
    for table in ("snapshot", "api_symbol", "api_change"):
        conn.execute(f"DELETE FROM {table} WHERE repo = ?", (repo_name,))
    conn.commit()

    tag_rows = conn.execute(
        "SELECT name, version, commit_hash FROM tag WHERE repo = ?", (repo_name,)
    ).fetchall()
    tags = []
    for r in tag_rows:
        info = parse_release_tag(r["name"])
        if info is not None:
            tags.append((info.sort_key, r["name"], r["version"], r["commit_hash"]))
    tags.sort(key=lambda x: x[0])
    if max_tags:
        tags = tags[-max_tags:]

    analyzed = 0
    skipped = 0
    module_errors = 0
    change_count = 0
    breaking_count = 0
    prev_symbols: dict[str, ApiSymbol] | None = None
    prev_tag: str | None = None
    last_snapshot: dict | None = None

    for _, tag_name, version, commit_hash in tags:
        sources, prefix = load_package_sources(repo_path, tag_name, repo_name)
        if not sources:
            skipped += 1
            continue

        n_modules = len(sources)
        n_classes = n_functions = total_complexity = loc = 0
        symbols: dict[str, ApiSymbol] = {}
        for module_name, source in sorted(sources.items()):
            try:
                metrics = module_metrics(module_name, source)
            except SyntaxError:
                module_errors += 1
                continue
            n_classes += metrics.n_classes
            n_functions += metrics.n_functions
            total_complexity += metrics.total_complexity
            loc += metrics.loc
            try:
                symbols.update(extract_signatures(source, module_name))
            except Exception:
                module_errors += 1

        avg = round(total_complexity / n_functions, 2) if n_functions else 0.0
        conn.execute(
            "INSERT OR REPLACE INTO snapshot (repo, tag, version, commit_hash, n_modules, n_classes, "
            "n_functions, avg_complexity, loc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (repo_name, tag_name, version, commit_hash, n_modules, n_classes, n_functions, avg, loc),
        )
        conn.executemany(
            "INSERT OR REPLACE INTO api_symbol (repo, tag, module, qualname, kind, signature) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(repo_name, tag_name, s.module, s.qualname, s.kind, s.signature) for s in symbols.values()],
        )

        if prev_symbols is not None and prev_tag is not None:
            rows = diff_symbols(prev_symbols, symbols, repo_name, prev_tag, tag_name)
            if rows:
                conn.executemany(
                    "INSERT INTO api_change (repo, from_tag, to_tag, module, qualname, change_type, breaking, detail) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [(r["repo"], r["from_tag"], r["to_tag"], r["module"], r["qualname"],
                      r["change_type"], r["breaking"], r["detail"]) for r in rows],
                )
                change_count += len(rows)
                breaking_count += sum(1 for r in rows if r["breaking"])
        prev_symbols = symbols
        prev_tag = tag_name
        analyzed += 1
        last_snapshot = {
            "tag": tag_name, "version": version, "n_modules": n_modules, "n_classes": n_classes,
            "n_functions": n_functions, "avg_complexity": avg, "loc": loc,
        }
        if analyzed % 10 == 0:
            conn.commit()
            if progress:
                progress(f"[analyze] {repo_name}: {analyzed} tags processed (last {tag_name})")

    conn.commit()
    summary = {
        "repo": repo_name, "tags_analyzed": analyzed, "tags_skipped": skipped,
        "module_errors": module_errors, "api_changes": change_count,
        "breaking_changes": breaking_count, "last_snapshot": last_snapshot,
    }
    if progress:
        progress(
            f"[analyze] {repo_name}: {analyzed} tags analyzed, {skipped} skipped, "
            f"{change_count} API changes ({breaking_count} breaking)"
        )
    return summary
