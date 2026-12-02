"""Tool layer for the store-design agent.

Workflow code invokes registered, named tools through this package so tool
inputs/outputs can be checkpointed in TaskState and reused by later steps.
Channel delivery remains a Gateway responsibility, not an Agent tool.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    function: Callable[..., Any]


_TOOLS: dict[str, ToolSpec] = {}


def register_tool(name: str, function: Callable[..., Any], description: str) -> None:
    key = str(name).strip()
    if not key or not callable(function):
        raise ValueError("Tool 名称或函数无效。")
    _TOOLS[key] = ToolSpec(key, str(description).strip(), function)


def call_tool(name: str, **arguments):
    try:
        tool = _TOOLS[name]
    except KeyError as error:
        raise KeyError(f"未注册 Agent 工具：{name}") from error
    return tool.function(**arguments)


def list_tools() -> list[dict[str, str]]:
    return [{"name": item.name, "description": item.description} for item in _TOOLS.values()]


__all__ = ["ToolSpec", "register_tool", "call_tool", "list_tools"]
