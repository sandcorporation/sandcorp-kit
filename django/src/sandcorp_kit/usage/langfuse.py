"""Langfuse 내보내기(push) — Outbox 처리기가 `POST {HOST}/api/public/ingestion` 으로 보낸다.

계정 옵션 `HOST`(운영자가 넣는다 — 코드에 고정하지 않음)·`PUBLIC_KEY`·`SECRET_KEY`. 전송은
`configured`
전송기로만 한다. 사건 id 가 같으면 Langfuse 가 같은 것으로 보므로 다시 보내도 중복이 없다.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from typing import ClassVar

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import KitConfigError, Rejected, Transient
from sandcorp_kit.core.ext import AccountRef
from sandcorp_kit.core.outbound.address import parse
from sandcorp_kit.core.outbound.errors import OutboundFailed, OutboundRefused
from sandcorp_kit.core.outbound.transport import Header, Target, Transmitter, configured
from sandcorp_kit.core.outbound.wire import Limits, Network
from sandcorp_kit.usage.exporter_base import ExporterBase
from sandcorp_kit.usage.exporting import PUSH

INGEST_PATH = "/api/public/ingestion"


class LangfuseExporter(ExporterBase):
    name: ClassVar[str] = "langfuse"
    fake: ClassVar[bool] = False
    capabilities: ClassVar[frozenset[str]] = frozenset({PUSH})
    required_options: ClassVar[frozenset[str]] = frozenset({"HOST", "PUBLIC_KEY", "SECRET_KEY"})

    def __init__(
        self,
        options: Mapping[str, object],
        *,
        account: AccountRef,
        transport: Transmitter | None = None,
    ) -> None:
        super().__init__(options, account=account)
        self.transport = transport

    @staticmethod
    def transmitter(
        options: Mapping[str, object], *, network: Network | None = None
    ) -> Transmitter:
        target = parse(str(options.get("HOST", "")).rstrip("/") + INGEST_PATH)
        raw = f"{options.get('PUBLIC_KEY', '')}:{options.get('SECRET_KEY', '')}".encode()
        auth = "Basic " + base64.b64encode(raw).decode()
        return configured(
            "usage.langfuse",
            origins=[target.origin],
            limits=Limits.API,
            credentials=[
                Header("Authorization", auth, to=Target(target.origin, "POST", target.path))
            ],
            network=network,
        )

    def push(self, event: Mapping[str, object]) -> None:
        body = {
            "batch": [
                {
                    "id": event["event_id"],
                    "type": "generation-create",
                    "timestamp": now().isoformat(),
                    "body": {
                        "id": event["event_id"],
                        "name": event["call_type"],
                        "model": event["model"],
                        "usage": {
                            "input": event["input_tokens"],
                            "output": event["output_tokens"],
                            "unit": "TOKENS",
                        },
                        "metadata": {
                            "kind": event["kind"],
                            "date": event["date"],
                            "subject": event["subject"],
                            "requests": event["requests"],
                            "cached_tokens": event["cached_tokens"],
                            "cost_usd": event["cost_usd"],
                        },
                    },
                }
            ]
        }
        url = self.option("HOST").rstrip("/") + INGEST_PATH
        try:
            if self.transport is None:
                self.transport = self.transmitter(self.options)
            reply = self.transport.fetch(
                url,
                method="POST",
                headers={"Content-Type": "application/json"},
                body=json.dumps(body, ensure_ascii=False).encode(),
            )
        except OutboundRefused as error:
            raise KitConfigError(f"Langfuse 호출을 관문이 거부했다: {error.reason}") from error
        except OutboundFailed as error:
            raise Transient(f"연결 실패: {error.stage}/{error.reason}") from error
        if reply.status >= 500 or reply.status == 429:
            raise Transient(f"HTTP {reply.status}")
        if reply.status >= 400:
            raise Rejected(f"HTTP {reply.status}")
