import ast

from qwerty.verify import (
    check_equivalence,
    extract_single_expr_functions,
)


def _expr(src: str) -> ast.expr:
    return ast.parse(src, mode="eval").body


def test_extract_single_expr_functions():
    src = '''
def abs_old(x):
    return x if x > 0 else -x

def with_doc(x):
    """docstring"""
    return x + 1

def multi(x):
    y = x + 1
    return y

def with_default(x=1):
    return x

def _private(x):
    return x

class C:
    def method(self, x):
        return x
'''
    funcs = extract_single_expr_functions(src)
    assert set(funcs) == {"abs_old", "with_doc"}
    expr, args = funcs["with_doc"]
    assert args == ["x"]
    assert isinstance(expr, ast.BinOp)


def test_z3_equivalent_abs_rewrite():
    old = _expr("x if x > 0 else -x")
    new = _expr("abs(x)")
    status, cex, detail = check_equivalence(old, new, ["x"])
    assert status == "equivalent"
    assert cex == ""


def test_z3_detects_different_and_gives_counterexample():
    status, cex, _ = check_equivalence(_expr("x + 1"), _expr("x + 2"), ["x"])
    assert status == "different"
    assert "x=" in cex


def test_z3_bool_expressions():
    status, _, _ = check_equivalence(_expr("(a > 0) and (b > 0)"), _expr("(b > 0) and (a > 0)"), ["a", "b"])
    assert status == "equivalent"
    # 对任意整数，a and b 与 b and a 返回的操作数不同，z3 应能找到反例
    status2, cex2, _ = check_equivalence(_expr("a and b"), _expr("b and a"), ["a", "b"])
    assert status2 == "different" and "a=" in cex2


def test_z3_unsupported_expression():
    status, _, detail = check_equivalence(_expr("x // 2"), _expr("x // 2"), ["x"])
    assert status == "unsupported"
    assert detail


def test_z3_ifexp_with_bool_param_unsupported_or_valid():
    # 条件为整型比较：int 模式可直接判定
    status, _, _ = check_equivalence(_expr("x if x >= 10 else 10"), _expr("max(x, 10)"), ["x"])
    assert status == "equivalent"


def test_z3_boolean_comparison_equality():
    status, _, _ = check_equivalence(
        _expr("(x > 0) == (y > 0)"), _expr("(y > 0) == (x > 0)"), ["x", "y"])
    assert status == "equivalent"


def test_z3_ifexp_mixed_bool_condition():
    status, _, _ = check_equivalence(_expr("1 if a else 0"), _expr("1 if a else 0"), ["a"])
    assert status == "equivalent"



def test_z3_string_percent_vs_fstring():
    old = _expr("'%s/%s' % (name, __version__)")
    new = _expr("f'{name}/{__version__}'")
    status, _, detail = check_equivalence(old, new, ["name", "__version__"])
    assert status == "equivalent" and "mode=str" in detail


def test_z3_string_replace_finds_counterexample():
    old = _expr("markup.replace('[', '[[').replace(']', ']]')")
    new = _expr("markup.replace('[', '[' + '[')")
    status, cex, _ = check_equivalence(old, new, ["markup"])
    assert status == "different" and "markup=" in cex


def test_z3_string_replace_backslash_rule_diff():
    old = _expr("markup.replace('[', '[[').replace(']', ']]')")
    new = _expr("markup.replace('[', '\\[')")
    status, cex, _ = check_equivalence(old, new, ["markup"])
    assert status == "different" and "markup=" in cex
