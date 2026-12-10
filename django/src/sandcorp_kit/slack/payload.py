"""Slack payload(JSON 객체) 한 칸을 문자열로 읽는 작은 도우미."""

from __future__ import annotations

from collections.abc import Mapping


def field(node: object, *path: str) -> str:
    """`path` 를 따라 내려가 글자를 준다. 길이 끊기거나 글이 아니면 빈 글."""
    for key in path:
        node = node.get(key) if isinstance(node, Mapping) else None
    return node if isinstance(node, str) else ""
