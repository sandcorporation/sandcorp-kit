"""`spec/vectors/auth/cimd-fetch.json` 실행기 — CIMD 문서 받기의 SSRF 방어와 문서 검사.

실네트워크 없이 가짜 해석기·연결기·시계를 꽂은 `SafeFetcher` 로 돈다.
"""

import json
from collections.abc import Sequence
from typing import Any

import pytest

from sandcorp_kit.auth.cimd import CimdRejected, Connect, RawReply, SafeFetcher, fetch_metadata
from sandcorp_kit.auth.cimd import use_fetcher as use_cimd_fetcher
from tests.vectors import Case, cases, load

VECTOR = load("auth/cimd-fetch.json")
FIXTURES = VECTOR["fixtures"]
KEYS = {"url", "dns", "replies", "document"}


class _Net:
    def __init__(self, case: Case) -> None:
        self.dns: dict[str, Any] = {**FIXTURES["dns"], **case.get("dns", {})}  # Any: JSON
        self.replies: dict[str, Any] = case.get("replies", {})  # Any: JSON
        self.document = {**FIXTURES["document"], **case.get("document", {})}
        self.clock = 0.0
        self.connected: list[str] = []

    def resolve(self, host: str, port: int) -> Sequence[str]:
        found = self.dns.get(host)
        if found is None:
            raise OSError("해석 실패")
        return list(found)

    def monotonic(self) -> float:
        return self.clock

    def connect(self, call: Connect) -> RawReply:
        port = "" if call.port == 443 else f":{call.port}"
        url = f"https://{call.host}{port}{call.target}"
        self.connected.append(call.ip)
        reply = self.replies.get(url, {"status": 200})
        if reply.get("timeout"):
            raise TimeoutError("연결 시간 초과")
        self.clock += float(reply.get("seconds", 0.1))
        headers = {**FIXTURES["headers"], **reply.get("headers", {})}
        body = json.dumps(self.document).encode() + b" " * int(reply.get("pad_bytes", 0))
        return RawReply(
            int(reply["status"]), {name.lower(): value for name, value in headers.items()}, body
        )


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_cimd_fetch(case: Case) -> None:
    run_case(case)


def run_case(case: Case) -> None:
    net = _Net(case)
    fetcher = SafeFetcher(resolver=net.resolve, connector=net.connect, monotonic=net.monotonic)
    expect = case["expect"]
    with use_cimd_fetcher(fetcher):
        try:
            metadata = fetch_metadata(case.get("url", FIXTURES["url"]))
        except CimdRejected as error:
            assert not expect["accepted"]
            assert error.reason == expect["reason"]
        else:
            assert expect["accepted"], metadata
            assert expect["reason"] is None
            assert metadata.redirect_uris == net.document["redirect_uris"]
    good = {"93.184.215.14", "93.184.215.15"}
    if expect["accepted"]:  # 받아들인 사례의 주소는 그 사례가 준 해석 결과다
        good |= {ip for found in case.get("dns", {}).values() for ip in found or []}
    for ip in net.connected:  # 막힌 주소로는 연결 자체를 하지 않는다
        assert ip in good
