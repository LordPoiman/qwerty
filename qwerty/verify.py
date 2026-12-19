"""等价性验证模块：用 z3 判定纯表达式函数在版本间是否等价。

处理范围（按实现真实能力说明）：
- 函数体由简单赋值、if/else 分支与 return 组成，无循环、无异常处理、无副作用；
- 表达式支持整数 / 布尔 / 字符串常量、参数与自由变量（未解析的模块级标识符按符号常量处理）、
  算术与比较、布尔运算、条件表达式、abs / min / max、字符串拼接与 str.replace、
  ``'%s' % ...`` 格式化与 f-string、len(str)；
- 形参名与默认值必须一致；z3 求解 ``Not(old == new)``：unsat 为等价，sat 时给出反例。
"""
from __future__ import annotations

import ast
import sqlite3
import warnings
from dataclasses import dataclass, field
from pathlib import Path

warnings.filterwarnings("ignore", category=SyntaxWarning)

import z3

from .analyzer import load_package_sources
from .collector import parse_release_tag


class Unsupported(Exception):
    """表达式或语句超出当前符号编码范围。"""


@dataclass
class ExprFunction:
    name: str
    params: tuple[str, ...]
    defaults: tuple[str, ...]
    body: list = field(default_factory=list)

    def __post_init__(self) -> None:
        self._key_cache = (
            self.params,
            self.defaults,
            tuple(ast.dump(stmt) for stmt in self.body),
        )

    def key(self) -> tuple:
        return self._key_cache


def _strip_docstrings(stmts: list) -> list:
    out = []
    for stmt in stmts:
        if (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)):
            continue
        out.append(stmt)
    return out


def _body_supported(stmts: list) -> bool:
    for stmt in _strip_docstrings(stmts):
        if isinstance(stmt, ast.Return):
            continue
        if isinstance(stmt, ast.Assign):
            if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                return False
            continue
        if isinstance(stmt, ast.If):
            if not _body_supported(stmt.body) or not _body_supported(stmt.orelse):
                return False
            continue
        return False
    return True


def extract_expr_functions(source: str) -> dict[str, ExprFunction]:
    """提取模块顶层公有函数中结构为“赋值 / if-else / return”的纯函数（不做求值）。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    result: dict[str, ExprFunction] = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
            continue
        args = node.args
        if args.vararg or args.kwarg:
            continue
        params = tuple(a.arg for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs))
        defaults = tuple(ast.dump(d) for d in list(args.defaults) + [x for x in args.kw_defaults if x is not None])
        body = _strip_docstrings(node.body)
        if not body or not _body_supported(node.body):
            continue
        result[node.name] = ExprFunction(node.name, params, defaults, body)
    return result


def extract_single_expr_functions(source: str) -> dict[str, tuple[ast.expr, list[str]]]:
    """兼容旧接口：仅返回“无默认值、函数体仅一条 return”的函数 {名: (表达式, 形参列表)}。"""
    out: dict[str, tuple[ast.expr, list[str]]] = {}
    for name, fn in extract_expr_functions(source).items():
        if fn.defaults or len(fn.body) != 1:
            continue
        stmt = fn.body[0]
        if isinstance(stmt, ast.Return) and stmt.value is not None:
            out[name] = (stmt.value, list(fn.params))
    return out


class _Ctx:
    def __init__(self, mode: str):
        self.mode = mode
        self.env: dict[str, z3.ExprRef] = {}

    def const(self, name: str) -> z3.ExprRef:
        if name not in self.env:
            if self.mode == "int":
                self.env[name] = z3.Int(name)
            elif self.mode == "bool":
                self.env[name] = z3.Bool(name)
            else:
                self.env[name] = z3.String(name)
        return self.env[name]


def _truthy(value: z3.ExprRef) -> z3.BoolRef:
    sort = value.sort()
    if sort == z3.BoolSort():
        return value
    if sort == z3.IntSort():
        return value != 0
    if sort == z3.StringSort():
        return z3.Length(value) > 0
    raise Unsupported("cannot test truthiness of this sort")


def _format_percent(pattern: str, arg_exprs: list[ast.expr], ctx: "_Ctx") -> z3.ExprRef:
    parts: list[z3.ExprRef] = []
    buf = ""
    i = 0
    arg_idx = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "%" and i + 1 < len(pattern):
            nxt = pattern[i + 1]
            if nxt == "%":
                buf += "%"
                i += 2
                continue
            if nxt == "s":
                if buf:
                    parts.append(z3.StringVal(buf))
                    buf = ""
                if arg_idx >= len(arg_exprs):
                    raise Unsupported("too few format args")
                parts.append(_to_z3(arg_exprs[arg_idx], ctx))
                arg_idx += 1
                i += 2
                continue
            raise Unsupported("unsupported format spec")
        buf += ch
        i += 1
    if buf:
        parts.append(z3.StringVal(buf))
    if arg_idx != len(arg_exprs):
        raise Unsupported("format arg count mismatch")
    if not parts:
        return z3.StringVal("")
    expr = parts[0]
    for part in parts[1:]:
        expr = z3.Concat(expr, part)
    return expr


def _to_z3(node: ast.expr, ctx: _Ctx) -> z3.ExprRef:
    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, bool):
            if ctx.mode == "bool":
                return z3.BoolVal(value)
            if ctx.mode == "int":
                return z3.IntVal(1 if value else 0)
            raise Unsupported("bool constant in string mode")
        if isinstance(value, int):
            if ctx.mode in ("int", "bool"):
                return z3.IntVal(value)
            raise Unsupported("int constant in string mode")
        if isinstance(value, str):
            if ctx.mode == "str":
                return z3.StringVal(value)
            raise Unsupported("string constant in numeric mode")
        raise Unsupported(f"unsupported constant type {type(value).__name__}")
    if isinstance(node, ast.Name):
        return ctx.const(node.id)
    if isinstance(node, ast.UnaryOp):
        operand = _to_z3(node.operand, ctx)
        if isinstance(node.op, ast.Not):
            return z3.Not(_truthy(operand))
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.UAdd):
            return operand
        raise Unsupported("unsupported unary op")
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Mod) and isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
            if ctx.mode != "str":
                raise Unsupported("string formatting outside string mode")
            arg_exprs = list(node.right.elts) if isinstance(node.right, ast.Tuple) else [node.right]
            return _format_percent(node.left.value, arg_exprs, ctx)
        left = _to_z3(node.left, ctx)
        right = _to_z3(node.right, ctx)
        if isinstance(node.op, ast.Add):
            if left.sort() == z3.StringSort() and right.sort() == z3.StringSort():
                return z3.Concat(left, right)
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        raise Unsupported("unsupported binary op")
    if isinstance(node, ast.BoolOp):
        values = [_to_z3(v, ctx) for v in node.values]
        acc = values[0]
        for nxt in values[1:]:
            if isinstance(node.op, ast.And):
                acc = z3.If(_truthy(acc), nxt, acc)
            elif isinstance(node.op, ast.Or):
                acc = z3.If(_truthy(acc), acc, nxt)
            else:
                raise Unsupported("unsupported bool op")
        return acc
    if isinstance(node, ast.Compare):
        left = _to_z3(node.left, ctx)
        right = _to_z3(node.comparators[0], ctx)
        if left.sort() != right.sort():
            raise Unsupported("comparison sort mismatch")
        op = node.ops[0]
        if isinstance(op, ast.Lt):
            return left < right
        if isinstance(op, ast.Gt):
            return left > right
        if isinstance(op, ast.LtE):
            return left <= right
        if isinstance(op, ast.GtE):
            return left >= right
        if isinstance(op, (ast.Eq, ast.Is)):
            return left == right
        if isinstance(op, (ast.NotEq, ast.IsNot)):
            return left != right
        raise Unsupported("unsupported compare op")
    if isinstance(node, ast.IfExp):
        cond = _truthy(_to_z3(node.test, ctx))
        return z3.If(cond, _to_z3(node.body, ctx), _to_z3(node.orelse, ctx))
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute) and node.func.attr == "replace" and len(node.args) == 2 and not node.keywords:
            if ctx.mode != "str":
                raise Unsupported("str.replace outside string mode")
            target = _to_z3(node.func.value, ctx)
            old = _to_z3(node.args[0], ctx)
            new = _to_z3(node.args[1], ctx)
            return z3.Replace(target, old, new)
        if isinstance(node.func, ast.Name) and not node.keywords:
            name = node.func.id
            args = [_to_z3(a, ctx) for a in node.args]
            if name == "abs" and len(args) == 1 and args[0].sort() == z3.IntSort():
                x = args[0]
                return z3.If(x >= 0, x, -x)
            if name == "min" and len(args) == 2:
                a, b = args
                return z3.If(a <= b, a, b)
            if name == "max" and len(args) == 2:
                a, b = args
                return z3.If(a >= b, a, b)
            if name == "len" and len(args) == 1 and ctx.mode == "str":
                return z3.Length(args[0])
        raise Unsupported("unsupported call")
    if isinstance(node, ast.JoinedStr):
        if ctx.mode != "str":
            raise Unsupported("f-string outside string mode")
        segments: list[z3.ExprRef] = [z3.StringVal("")]
        for part in node.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                segments.append(z3.StringVal(part.value))
            elif isinstance(part, ast.FormattedValue) and part.format_spec is None:
                val = _to_z3(part.value, ctx)
                if val.sort() != z3.StringSort():
                    raise Unsupported("non-string f-string field")
                segments.append(val)
            else:
                raise Unsupported("unsupported f-string part")
        out = segments[0]
        for seg in segments[1:]:
            out = z3.Concat(out, seg)
        return out
    raise Unsupported(f"unsupported expr {type(node).__name__}")


def _compile_block(stmts: list, ctx: _Ctx, depth: int = 0) -> z3.ExprRef:
    if depth > 40:
        raise Unsupported("control flow too deep")
    stmts = _strip_docstrings(list(stmts))
    if not stmts:
        raise Unsupported("path has no return")
    first, rest = stmts[0], stmts[1:]
    if isinstance(first, ast.Return):
        if first.value is None:
            raise Unsupported("bare return")
        return _to_z3(first.value, ctx)
    if isinstance(first, ast.Assign):
        if len(first.targets) != 1 or not isinstance(first.targets[0], ast.Name):
            raise Unsupported("unsupported assignment target")
        ctx.env[first.targets[0].id] = _to_z3(first.value, ctx)
        return _compile_block(rest, ctx, depth + 1)
    if isinstance(first, ast.If):
        cond = _truthy(_to_z3(first.test, ctx))
        then_env = _Ctx(ctx.mode)
        then_env.env = dict(ctx.env)
        then_expr = _compile_block(list(first.body) + rest, then_env, depth + 1)
        else_env = _Ctx(ctx.mode)
        else_env.env = dict(ctx.env)
        else_expr = _compile_block(list(first.orelse) + rest, else_env, depth + 1)
        return z3.If(cond, then_expr, else_expr)
    raise Unsupported(f"unsupported statement {type(first).__name__}")


def compile_function(fn: ExprFunction, mode: str) -> tuple[z3.ExprRef, _Ctx]:
    ctx = _Ctx(mode)
    for param in fn.params:
        ctx.const(param)
    expr = _compile_block(fn.body, ctx)
    return expr, ctx


def _expr_to_function(expr: ast.expr, arg_names: list[str]) -> ExprFunction:
    return ExprFunction("<expr>", tuple(arg_names), (), [ast.Return(value=expr)])


def check_equivalence(old, new, arg_names: list[str] | None = None) -> tuple[str, str, str]:
    """返回 (status, counterexample, detail)，status ∈ equivalent / different / unsupported。"""
    old_fn = old if isinstance(old, ExprFunction) else _expr_to_function(old, arg_names or [])
    new_fn = new if isinstance(new, ExprFunction) else _expr_to_function(new, arg_names or [])
    last_err = ""
    for mode in ("int", "bool", "str"):
        try:
            old_z3, old_ctx = compile_function(old_fn, mode)
            new_z3, new_ctx = compile_function(new_fn, mode)
            if old_z3.sort() != new_z3.sort():
                raise Unsupported("return sort mismatch")
            solver = z3.Solver()
            solver.set("timeout", 3000)
            solver.add(z3.Not(old_z3 == new_z3))
            result = solver.check()
            if result == z3.unsat:
                return "equivalent", "", f"mode={mode}"
            if result == z3.sat:
                model = solver.model()
                names = sorted(set(old_ctx.env) | set(new_ctx.env))
                values = []
                for name in names:
                    var = old_ctx.env.get(name, new_ctx.env.get(name))
                    val = model.eval(var, model_completion=True)
                    values.append(f"{name}={val}")
                return "different", ", ".join(values), f"mode={mode}; Not(old==new) satisfiable"
            last_err = "solver returned unknown"
        except Unsupported as exc:
            last_err = str(exc)
        except Exception as exc:  # z3 排序冲突等
            last_err = str(exc).splitlines()[0][:120]
    return "unsupported", "", last_err


def verify_repo(conn: sqlite3.Connection, repo_name: str, repo_path: str | Path,
                progress=print) -> dict:
    """对相邻 release tag 之间同形参的纯表达式函数做 z3 等价性检查，结果写入 verify_case 表。"""
    conn.execute("DELETE FROM verify_case WHERE repo = ?", (repo_name,))
    conn.commit()

    tag_rows = conn.execute("SELECT name FROM tag WHERE repo = ?", (repo_name,)).fetchall()
    tags = []
    for r in tag_rows:
        info = parse_release_tag(r["name"])
        if info is not None:
            tags.append((info.sort_key, r["name"]))
    tags.sort(key=lambda x: x[0])

    counts = {"compared": 0, "equivalent": 0, "different": 0, "unsupported": 0}
    prev_tag: str | None = None
    prev_funcs: dict[str, dict[str, ExprFunction]] | None = None

    def _funcs_for(tag_name: str) -> dict[str, dict[str, ExprFunction]]:
        sources, _ = load_package_sources(repo_path, tag_name, repo_name)
        out: dict[str, dict[str, ExprFunction]] = {}
        for module_name, source in sources.items():
            funcs = extract_expr_functions(source)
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
                    old_fn, new_fn = old_f[fname], new_f[fname]
                    if old_fn.params != new_fn.params or old_fn.defaults != new_fn.defaults:
                        continue
                    if old_fn.key() == new_fn.key():
                        continue
                    status, cex, detail = check_equivalence(old_fn, new_fn)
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
