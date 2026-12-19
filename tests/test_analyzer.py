import ast

from qwerty.analyzer import (
    compute_complexity,
    diff_symbols,
    extract_signatures,
    is_compatible_change,
    module_metrics,
)


def _complexity(src: str) -> int:
    node = ast.parse(src).body[0]
    return compute_complexity(node)


def test_complexity_simple_and_branches():
    assert _complexity("def f(x):\n    return x\n") == 1
    src = "def f(x):\n    if x > 0:\n        pass\n    if x < 0:\n        pass\n    for i in range(3):\n        pass\n    return x\n"
    assert _complexity(src) == 4
    src2 = "def g(a, b):\n    return a if a and b else b\n"
    # 基准 1 + IfExp 1 + BoolOp(2 values -> 1) = 3
    assert _complexity(src2) == 3


def test_module_metrics():
    src = "class A:\n    def m(self):\n        return 1\n\ndef f(x):\n    if x:\n        return 1\n    return 0\n"
    m = module_metrics("pkg.mod", src)
    assert m.module == "pkg.mod"
    assert m.n_classes == 1 and m.n_functions == 2
    assert m.total_complexity == 1 + 2
    assert m.loc == 8


def test_extract_signatures_public_and_private():
    src = '''
def f(a, b=2, *, c):
    return a

def _private(x):
    return x

class C(Base):
    def m(self, x, y=1):
        return x

    def _hidden(self):
        return 1

    def n(self):
        def inner():
            return 1
        return inner
'''
    symbols = extract_signatures(src, "pkg.mod")
    assert set(symbols) == {"pkg.mod.f", "pkg.mod.C", "pkg.mod.C.m", "pkg.mod.C.n"}
    assert symbols["pkg.mod.f"].kind == "function"
    assert symbols["pkg.mod.f"].signature == "(a, b=2, *, c)"
    assert symbols["pkg.mod.f"].params == (("a", False), ("b", True), ("c", False))
    assert symbols["pkg.mod.C"].kind == "class"
    assert symbols["pkg.mod.C"].signature == "(Base)"
    assert symbols["pkg.mod.C.m"].kind == "method"
    assert symbols["pkg.mod.C.m"].signature == "(self, x, y=1)"
    assert "pkg.mod._private" not in symbols


def test_compatible_change_rules():
    old = (("a", False), ("b", True))
    assert is_compatible_change(old, old + (("c", True),)) is True
    assert is_compatible_change(old, old + (("c", False),)) is False
    assert is_compatible_change(old, (("a", False),)) is False
    assert is_compatible_change((("a", True),), (("a", False),)) is False
    assert is_compatible_change((("a", False), ("b", True)), (("a", False), ("b", False))) is False
    assert is_compatible_change(old, (("a", False), ("b2", True))) is False


def test_diff_symbols_types_and_breaking():
    old = extract_signatures("def keep(a, b=1):\n    return a\ndef gone():\n    return 1\n", "m")
    new = extract_signatures(
        "def keep(a, b=1, c=0):\n    return a\ndef fresh(y):\n    return y\n", "m")
    rows = diff_symbols(old, new, "demo", "v1", "v2")
    by_qn = {r["qualname"]: r for r in rows}
    assert by_qn["m.gone"]["change_type"] == "removed" and by_qn["m.gone"]["breaking"] == 1
    assert by_qn["m.fresh"]["change_type"] == "added" and by_qn["m.fresh"]["breaking"] == 0
    assert by_qn["m.keep"]["change_type"] == "signature_changed" and by_qn["m.keep"]["breaking"] == 0
    assert "(a, b=1)" in by_qn["m.keep"]["detail"] and "c=0" in by_qn["m.keep"]["detail"]
