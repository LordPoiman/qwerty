"""动态追踪模块：用 pysnooper 记录一次函数执行的轨迹。"""
from __future__ import annotations

import importlib
import io

import pysnooper


def _demo(x: int) -> int:
    """供测试与演示的小函数：返回 2*x + 1。"""
    y = x * 2
    return y + 1


def trace_callable(target: str, args: tuple = (), kwargs: dict | None = None,
                   max_lines: int = 80) -> str:
    """导入 ``module.func``，加 pysnooper 装饰器执行一次并返回轨迹文本。"""
    module_name, _, func_name = target.rpartition(".")
    if not module_name:
        raise ValueError("target 需形如 package.module.function")
    module = importlib.import_module(module_name)
    func = getattr(module, func_name)
    buf = io.StringIO()
    wrapped = pysnooper.snoop(output=buf)(func)
    wrapped(*args, **(kwargs or {}))
    lines = buf.getvalue().splitlines()
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines] + [f"...（其余 {len(lines) - max_lines} 行略）"]
    return "\n".join(lines)
