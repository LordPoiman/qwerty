"""等价性验证模块：用 z3 判定单 return 表达式纯函数在重构前后是否等价。"""
from __future__ import annotations

import warnings

warnings.filterwarnings("ignore", category=SyntaxWarning)
import ast
import sqlite3
from pathlib import Path

import z3

from .analyzer import load_package_sources
from .collector import parse_release_tag


class Unsupported(Exception):
    """当前表达式超出支持范围。"""


def _to_z3(node: ast.expr, env: dict[str, z3.ExprRef]):
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return z3.BoolVal(node.value)
        if isinstance(node.value, int):
            return z3.IntVal(node.value)
        raise Unsupported(f"unsupported constant {node.value!r}")
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        raise Unsupported(f"unknown name {node.id}")
    if isinstance(node, ast.UnaryOp):
        operand = _to_z3(node.operand, env)
        if isinstance(node.op, ast.Not):
            return z3.Not(operand)
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.UAdd):
            return operand
        raise Unsupported("unsupported unary op")
    if isinstance(node, ast.BinOp):
        left = _to_z3(node.left, env)
        right = _to_z3(node.right, env)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        raise Unsupported("unsupported binary op")
    if isinstance(node, ast.BoolOp):
        values = [_to_z3(v, env) for v in node.values]
        if isinstance(node.op, ast.And):
            return z3.And(*values)
        if isinstance(node.op, ast.Or):
            return z3.Or(*values)
        raise Unsupported("unsupported bool op")
    if isinstance(node, ast.Compare):
        if len(node.ops) != 1:
            raise Unsupported("chained compare")
        left = _to_z3(node.left, env)
        right = _to_z3(node.comparators[0], env)
        op = node.ops[0]
        if isinstance(op, ast.Lt):
            return left < right
        if isinstance(op, ast.Gt):
            return left > right
        if isinstance(op, ast.LtE):
            return left <= right
        if isinstance(op, ast.GtE):
            return left >= right
        if isinstance(op, ast.Eq):
            return left == right
        if isinstance(op, ast.NotEq):
            return left != right
        raise Unsupported("unsupported compare op")
    if isinstance(node, ast.IfExp):
        cond = _to_z3(node.test, env)
        body = _to_z3(node.body, env)
        orelse = _to_z3(node.orelse, env)
        return z3.If(cond, body, orelse)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.keywords:
            raise Unsupported("unsupported call")
        args = [_to_z3(a, env) for a in node.args]
        if node.func.id == "abs" and len(args) == 1:
            x = args[0]
            return z3.If(x >= 0, x, -x)
        if node.func.id == "min" and len(args) == 2:
            a, b = args
            return z3.If(a <= b, a, b)
        if node.func.id == "max" and len(args) == 2:
            a, b = args
            return z3.If(a >= b, a, b)
        raise Unsupported(f"unsupported call {node.func.id}")
    raise Unsupported(f"unsupported expr {type(node).__name__}")


def extract_single_expr_functions(source: str) -> dict[str, tuple[ast.expr, list[str]]]:
    """提取模块顶层、函数体仅一条 return 表达式的公有函数，返回 {函数名: (表达式, 形参名列表)}。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    result: dict[str, tuple[ast.expr, list[str]]] = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
            continue
        args = node.args
        if args.vararg or args.kwarg or args.kwonlyargs or args.defaults or args.kw_defaults:
            continue
        body = [
            s for s in node.body
            if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)
                    and isinstance(s.value.value, str))
        ]
        if len(body) == 1 and isinstance(body[0], ast.Return) and body[0].value is not None:
            result[node.name] = (body[0].value, [a.arg for a in list(args.posonlyargs) + list(args.args)])
    return result


def check_equivalence(old_expr: ast.expr, new_expr: ast.expr, arg_names: list[str]) -> tuple[str, str, str]:
    """返回 (status, counterexample, detail)，status 为 equivalent / different / unsupported。"""
    last_err = ""
    for sort_name in ("int", "bool"):
        maker = z3.Int if sort_name == "int" else z3.Bool
        env = {name: maker(name) for name in arg_names}
        try:
            old_z3 = _to_z3(old_expr, env)
            new_z3 = _to_z3(new_expr, env)
            if old_z3.sort() != new_z3.sort():
                raise z3.Z3Exception("sort mismatch")
            solver = z3.Solver()
            solver.set("timeout", 3000)
            solver.add(z3.Not(old_z3 == new_z3))
            result = solver.check()
            if result == z3.unsat:
                return "equivalent", "", f"sort={sort_name}"
            if result == z3.sat:
                model = solver.model()
                values = []
                for name in arg_names:
                    val = model.eval(env[name], model_completion=True)
                    values.append(f"{name}={val}")
                return "different", ", ".join(values), f"sort={sort_name}; old<>new is satisfiable"
            last_err = "solver returned unknown"
        except Unsupported as exc:
            last_err = str(exc)
        except Exception as exc:  # z3 类型不匹配等
            last_err = str(exc).splitlines()[0][:120]
    return "unsupported", "", last_err


def verify_repo(conn: sqlite3.Connection, repo_name: str, repo_path: str | Path,
                progress=print) -> dict:
    """对相邻 release tag 的同名单表达式函数做 z3 等价性检查，结果写入 verify_case 表。"""
    conn.execute("DELETE FROM verify_case WHERE repo = ?", (repo_name,))
    conn.commit()

    tag_rows = conn.execute(
        "SELECT name, version FROM tag WHERE repo = ?", (repo_name,)
    ).fetchall()
    tags = []
    for r in tag_rows:
        info = parse_release_tag(r["name"])
        if info is not None:
            tags.append((info.sort_key, r["name"]))
    tags.sort(key=lambda x: x[0])

    counts = {"compared": 0, "equivalent": 0, "different": 0, "unsupported": 0}
    prev_tag: str | None = None
    prev_funcs: dict[str, dict[str, tuple[ast.expr, list[str]]]] | None = None

    def _funcs_for(tag_name: str) -> dict[str, dict[str, tuple[ast.expr, list[str]]]]:
        sources, _ = load_package_sources(repo_path, tag_name, repo_name)
        out: dict[str, dict[str, tuple[ast.expr, list[str]]]] = {}
        for module_name, source in sources.items():
            funcs = extract_single_expr_functions(source)
            if funcs:
                out[module_name] = funcs
        return out

    for idx, (_, tag_name) in enumerate(tags):
        cur_funcs = _funcs_for(tag_name)
        if prev_funcs is not None and prev_tag is not None:
            rows = []
            for module_name in sorted(set(prev_funcs) & set(cur_funcs)):
                old_f = prev_funcs[module_name]
                new_f = cur_funcs[module_name]
                for fname in sorted(set(old_f) & set(new_f)):
                    old_e, old_args = old_f[fname]
                    new_e, new_args = new_f[fname]
                    if ast.dump(old_e) == ast.dump(new_e) and old_args == new_args:
                        continue
                    if old_args != new_args:
                        continue  # 形参变化不属于本次“重构等价性”比较范围
                    status, cex, detail = check_equivalence(old_e, new_e, old_args)
                    counts["compared"] += 1
                    counts[status] = counts.get(status, 0) + 1
                    if status in ("equivalent", "different"):
                        qn = f"{module_name}.{fname}"
                        rows.append((repo_name, prev_tag, tag_name, qn, status, detail, cex))
            if rows:
                conn.executemany(
                    "INSERT INTO verify_case (repo, from_tag, to_tag, qualname, status, detail, counterexample) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
            if idx % 10 == 0:
                conn.commit()
                if progress:
                    progress(f"[verify] {repo_name}: {idx}/{len(tags)} tag pairs, {counts}")
        prev_tag = tag_name
        prev_funcs = cur_funcs if cur_funcs else None

    conn.commit()
    counts["repo"] = repo_name
    if progress:
        progress(f"[verify] {repo_name}: compared={counts['compared']} equivalent={counts['equivalent']} "
                 f"different={counts['different']} unsupported={counts['unsupported']}")
    return counts
