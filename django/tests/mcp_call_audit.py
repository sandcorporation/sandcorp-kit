"""`MCP["CALL_AUDIT"]` 시험 도우미 — 점 경로로 불리는 대체 구현(시험 모듈과 따로 둔다)."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass

from sandcorp_kit.mcp.registry import Tool, ToolContext

AUDITOR = "tests.mcp_call_audit.RECORDER"
MODULE_AUDITOR = "tests.mcp_call_audit_module"
BROKEN = "tests.mcp_call_audit.NOT_AN_AUDITOR"
NOT_AN_AUDITOR = object()
CANARY = "훅-예외-문장-3d9"


@dataclass
class Begun:
    tool: str
    arguments: Mapping[str, object]
    stage: str
    state_at_begin: dict[str, object]
    request_path: str | None


@dataclass
class Finished:
    handle: object | None
    outcome: str
    code: str | None
    state_at_finish: dict[str, object]


class Recorder:
    """호출을 기록하고, 시험이 정한 대로 `None`·예외를 낸다."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.begun: list[Begun] = []
        self.finished: list[Finished] = []
        self.begin_raises = False
        self.finish_raises = False
        self.skip_reads = False

    def begin(
        self, entry: Tool, context: ToolContext, arguments: Mapping[str, object], stage: str
    ) -> object | None:
        if self.begin_raises:
            raise RuntimeError(CANARY)
        self.begun.append(
            Begun(
                entry.name,
                copy.deepcopy(dict(arguments)),
                stage,
                dict(context.state),
                None if context.request is None else context.request.path,
            )
        )
        context.state["begin_ran"] = True
        if self.skip_reads and entry.read_only:
            return None
        return {"n": len(self.begun), "tool": entry.name}

    def finish(
        self, handle: object | None, context: ToolContext, outcome: str, code: str | None
    ) -> None:
        if self.finish_raises:
            raise RuntimeError(CANARY)
        self.finished.append(Finished(handle, outcome, code, dict(context.state)))


RECORDER = Recorder()
