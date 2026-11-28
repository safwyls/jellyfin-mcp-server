"""Tool registration that respects JELLYFIN_MCP_MODE and sets MCP tool hints."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .config import Level, Settings

F = TypeVar("F", bound=Callable[..., Any])


class ToolRegistrar:
    """Decorator factory: ``@tool("read")``, ``@tool("write", destructive=True)``.

    Tools whose level isn't enabled by the current mode are never registered, so
    clients can't see or call them.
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
    ) -> Callable[[F], F]:
        """``read_only`` defaults to ``level == "read"``; pass True for admin tools that only read."""

        def decorator(fn: F) -> F:
            if level not in self.settings.enabled_levels:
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
            self.mcp.tool(fn, annotations=annotations, tags={level})
            self.registered.append(fn.__name__)
            return fn

        return decorator
