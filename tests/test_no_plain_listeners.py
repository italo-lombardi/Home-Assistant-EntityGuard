"""Guard: every test event/dispatcher listener must be a @callback.

A listener passed to hass.bus.async_listen / async_listen_once or
async_dispatcher_connect that is NOT marked @callback (a plain lambda, a plain
def, a MagicMock) gets HassJobType.Executor (homeassistant/core.py:349-362,
get_hassjob_callable_job_type). Dispatching it then goes through
loop.run_in_executor (core.py:766), so the listener appends to its capture list
from a worker thread at an unspecified later time. Asserts that run before the
thread catches up flake under load (seen: ``assert 0 == 1``). A @callback job
runs inline during the fire (core.py:933-936), which makes capture deterministic.

Allowed: ``callback(lambda e: ...)``, ``callback(mock)``, ``@callback`` defs and
``self.<m>`` where the enclosing class defines ``m`` as a ``@callback`` method
(async defs are coroutine jobs, not executor jobs, and are allowed too).
"""

from __future__ import annotations

import ast
from pathlib import Path

_LISTENER_ARG = {
    "async_listen": 1,
    "async_listen_once": 1,
    "async_dispatcher_connect": 2,
}


def _is_callback(node: ast.expr) -> bool:
    return (isinstance(node, ast.Name) and node.id == "callback") or (
        isinstance(node, ast.Attribute) and node.attr == "callback"
    )


def _plain_listeners(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}

    def resolve(node: ast.AST, name: str) -> ast.AST | None:
        scope = parents.get(node)
        while scope is not None:
            if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
                for st in ast.walk(scope):
                    if (
                        isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and st.name == name
                    ):
                        return st
            scope = parents.get(scope)
        return None

    def method(node: ast.AST, name: str) -> ast.AST | None:
        """`self.<name>`: the method of that name on the enclosing class."""
        scope = parents.get(node)
        while scope is not None and not isinstance(scope, ast.ClassDef):
            scope = parents.get(scope)
        if scope is None:
            return None
        return next(
            (
                st
                for st in scope.body
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))
                and st.name == name
            ),
            None,
        )

    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        fname = (
            func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        )
        idx = _LISTENER_ARG.get(fname)
        if idx is None or len(node.args) <= idx:
            continue
        arg = node.args[idx]
        if isinstance(arg, ast.Call) and _is_callback(arg.func):
            continue
        target = None
        if isinstance(arg, ast.Name):
            target = resolve(node, arg.id)
        elif (
            isinstance(arg, ast.Attribute)
            and isinstance(arg.value, ast.Name)
            and arg.value.id == "self"
        ):
            target = method(node, arg.attr)
        if target is not None:
            if isinstance(target, ast.AsyncFunctionDef):
                continue
            if isinstance(target, ast.FunctionDef) and any(
                _is_callback(d) for d in target.decorator_list
            ):
                continue
        hits.append(f"{path.name}:{node.lineno} {fname}({ast.unparse(arg)[:60]})")
    return hits


def test_no_plain_listeners():
    hits = [
        hit
        for path in sorted(Path(__file__).parent.glob("*.py"))
        for hit in _plain_listeners(path)
    ]
    assert not hits, (
        "Plain (non-@callback) listeners run as executor jobs and race asserts; "
        "wrap them in callback(...):\n" + "\n".join(hits)
    )
