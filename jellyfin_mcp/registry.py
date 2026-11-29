"""Tool registration that respects JELLYFIN_MCP_MODE and sets MCP tool hints."""

from __future__ import annotations

import functools
import inspect
import re
import typing
from collections.abc import Callable
from typing import Any, TypeVar

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .config import Level, Settings

F = TypeVar("F", bound=Callable[..., Any])


class ToolRegistrar:
    """Decorator factory: ``@tool("read")``, ``@tool("write", destructive=True)``.

    Tools whose level isn't enabled by the current mode are never registered, so
    clients can't see or call them. In user mode only tools marked ``user_safe`` are
    registered: ones that act just on the caller's own account and data.
    """

    def __init__(self, mcp: FastMCP, settings: Settings):
        self.mcp = mcp
        self.settings = settings
        self.registered: list[str] = []
        self.skipped: list[str] = []

    def __call__(
        self,
        level: Level,
        *,
        destructive: bool = False,
        idempotent: bool = False,
        read_only: bool | None = None,
        user_safe: bool = False,
        caller_args: tuple[str, ...] = ("user",),
    ) -> Callable[[F], F]:
        """``read_only`` defaults to ``level == "read"``; pass True for admin tools that only read.

        ``user_safe`` tools are offered in user mode. There, the ``caller_args`` (arguments
        that pick a user, default ``user``) are removed from the tool, so it always runs as
        the caller.
        """

        def decorator(fn: F) -> F:
            enabled = level in self.settings.enabled_levels
            if self.settings.user_mode and not user_safe:
                enabled = False
            if not enabled:
                self.skipped.append(fn.__name__)
                return fn
            is_read_only = (level == "read") if read_only is None else read_only
            annotations = ToolAnnotations(
                read_only_hint=is_read_only,
                # Hints below only mean something for tools that change state.
                destructive_hint=None if is_read_only else destructive,
                idempotent_hint=True if is_read_only else idempotent,
                # Tools only talk to the configured Jellyfin server.
                open_world_hint=False,
            )
            registered = without_args(fn, caller_args) if self.settings.user_mode else fn
            self.mcp.tool(registered, annotations=annotations, tags={level})
            self.registered.append(fn.__name__)
            return fn

        return decorator


def without_args(fn: F, names: tuple[str, ...]) -> F:
    """A copy of ``fn`` that doesn't offer the arguments ``names`` (they keep their defaults).

    The arguments also disappear from the docstring's Args section, so the model isn't told
    about options it can't use.
    """
    sig = inspect.signature(fn)
    hidden = [n for n in names if n in sig.parameters]
    if not hidden:
        return fn
    for name in hidden:
        if sig.parameters[name].default is inspect.Parameter.empty:
            raise TypeError(f"{fn.__name__}: can't hide '{name}', it has no default")

    @functools.wraps(fn)
    async def wrapper(**kwargs: Any) -> Any:
        return await fn(**kwargs)

    # Resolve string annotations (from __future__ import annotations) against fn's module
    # now; the wrapper lives in this module, where those names don't exist.
    hints = typing.get_type_hints(fn, include_extras=True)
    params = [
        p.replace(annotation=hints.get(n, p.annotation))
        for n, p in sig.parameters.items()
        if n not in hidden
    ]
    wrapper.__signature__ = sig.replace(  # type: ignore[attr-defined]
        parameters=params, return_annotation=hints.get("return", sig.return_annotation)
    )
    wrapper.__annotations__ = {k: v for k, v in hints.items() if k not in hidden}
    del wrapper.__wrapped__  # type: ignore[attr-defined]
    wrapper.__doc__ = _drop_doc_args(fn.__doc__ or "", hidden)
    return wrapper  # type: ignore[return-value]


def _drop_doc_args(doc: str, names: list[str]) -> str:
    """Remove ``name: ...`` entries (and their indented continuation lines) from Args."""
    lines = doc.splitlines()
    out: list[str] = []
    skipping_indent: int | None = None
    for line in lines:
        indent = len(line) - len(line.lstrip())
        if skipping_indent is not None:
            if line.strip() and indent > skipping_indent:
                continue
            skipping_indent = None
        if any(re.match(rf"\s*{re.escape(n)}\s*:", line) for n in names):
            skipping_indent = indent
            continue
        out.append(line)
    return "\n".join(out)
