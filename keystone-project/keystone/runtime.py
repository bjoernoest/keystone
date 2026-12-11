"""Runtime observation: turn Python call events into observed graph edges.

This does not claim completeness. It records the paths that ran, so blast radius
can distinguish ``must`` (observed) from ``may`` (static or unresolved).
"""
from __future__ import annotations

import inspect
import sys
from pathlib import Path
from typing import Callable, Iterable

from .graph import EvidenceGraph


def qualified(fn: Callable) -> str:
    module = getattr(fn, "__module__", "")
    name = getattr(fn, "__qualname__", getattr(fn, "__name__", "?"))
    return f"fn:{module}.{name}"


def trace_calls(graph: EvidenceGraph, root: Path | str | None = None,
                module_prefix: str = "") -> "Tracer":
    """Trace Python calls for functions whose file is under ``root``."""
    return Tracer(graph, Path(root).resolve() if root else None, module_prefix)


class Tracer:
    """A lightweight call tracer using ``sys.monitoring`` (Python 3.12+) with a
    ``sys.setprofile`` fallback for older versions.

    Only functions whose source file is under ``root`` are recorded. Caller -> callee
    edges are observed, which makes them usable for must-reachability.
    """

    def __init__(self, graph: EvidenceGraph, root: Path | None, module_prefix: str = ""):
        self.graph = graph
        self.root = root
        self.module_prefix = module_prefix
        self.stack: list[str] = []
        self._mon = getattr(sys, "monitoring", None)
        self._tool_id = 3
        self._active = False
        self.calls = 0

    # -- context manager -------------------------------------------------
    def __enter__(self) -> "Tracer":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def start(self) -> None:
        if self._active:
            return
        self._active = True
        if self._mon is not None:
            mon = self._mon
            mon.use_tool_id(self._tool_id, "keystone")
            mon.register_callback(self._tool_id, mon.events.PY_START, self._on_start)
            mon.register_callback(self._tool_id, mon.events.PY_RETURN, self._on_return)
            mon.set_events(self._tool_id, mon.events.PY_START | mon.events.PY_RETURN)
        else:  # pragma: no cover - Python 3.11
            sys.setprofile(self._profile)

    def stop(self) -> None:
        if not self._active:
            return
        self._active = False
        if self._mon is not None:
            self._mon.set_events(self._tool_id, 0)
            self._mon.free_tool_id(self._tool_id)
        else:  # pragma: no cover
            sys.setprofile(None)
        self.stack.clear()

    # -- callbacks -------------------------------------------------------
    def _interesting(self, code) -> bool:
        if not self.root:
            return True
        try:
            Path(code.co_filename).resolve().relative_to(self.root)
            return True
        except (ValueError, OSError):
            return False

    def _fn_id(self, code) -> str:
        module = Path(code.co_filename).stem
        if self.module_prefix:
            module = f"{self.module_prefix}.{module}"
        return f"fn:{module}.{code.co_qualname}"

    def _on_start(self, code, offset):
        if not self._interesting(code):
            return None
        fid = self._fn_id(code)
        if fid not in {n["id"] for n in self.graph.nodes()}:
            self.graph.add_node(fid, "Function", name=code.co_qualname,
                                path=code.co_filename, line=code.co_firstlineno)
        if self.stack:
            self.graph.add_edge(self.stack[-1], "CALLS", fid, observed=True,
                                evidence=f"{code.co_filename}:{code.co_firstlineno}")
            self.calls += 1
        self.stack.append(fid)
        return None

    def _on_return(self, code, offset, retval):
        if self._interesting(code) and self.stack:
            fid = self._fn_id(code)
            if self.stack[-1] == fid:
                self.stack.pop()
            else:
                # Exception or skipped frames: trim to the matching frame if present.
                for i in range(len(self.stack) - 1, -1, -1):
                    if self.stack[i] == fid:
                        del self.stack[i:]
                        break
        return None

    def _profile(self, frame, event, arg):  # pragma: no cover - Python 3.11 fallback
        if event == "call":
            self._on_start(frame.f_code, 0)
        elif event in ("return", "exception"):
            self._on_return(frame.f_code, 0, arg)


def observe_dynamic_calls(graph: EvidenceGraph, root: Path | str | None = None) -> Callable:
    """Return a decorator that records unresolved ``getattr``/dispatch calls.

    Use it around functions whose dynamic calls matter::

        @observe_dynamic_calls(graph)
        def handle(name):
            return getattr(registry, name)()
    """
    root_path = Path(root).resolve() if root else None

    def decorate(fn: Callable) -> Callable:
        import functools

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            fid = qualified(fn)
            graph.add_node(fid, "Function", name=fn.__name__)
            unresolved = []
            for value in list(args) + list(kwargs.values()):
                if isinstance(value, str) and value.isidentifier():
                    unresolved.append(value)
            if unresolved:
                graph.add_node(fid, "Function", name=fn.__name__,
                               unresolved=sorted(set(unresolved)))
            return fn(*args, **kwargs)

        return wrapper

    return decorate
