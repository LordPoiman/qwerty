from qwerty.trace import trace_callable


def test_trace_callable_captures_trace():
    out = trace_callable("qwerty.trace._demo", args=(3,))
    assert "x = 3" in out
    assert "y = 6" in out
    assert "return" in out.lower() or "return" in out


def test_trace_callable_max_lines_truncates():
    out = trace_callable("qwerty.trace._demo", args=(5,), max_lines=4)
    assert len(out.splitlines()) == 5
    assert "其余" in out
