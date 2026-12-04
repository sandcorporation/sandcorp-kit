"""`spec/vectors/auth/cimd-fetch.json` 실행기 — CIMD 문서 받기의 SSRF 방어와 문서 검사.

실네트워크 없이 `FakeNetwork` 의 `public` 전송기를 꽂은 `SafeFetcher` 로 돈다.
"""

import ipaddress
import json
import urllib.parse
from typing import Any

import pytest

from sandcorp_kit.auth.cimd import CimdRejected, SafeFetcher, fetch_metadata
from sandcorp_kit.auth.cimd import use_fetcher as use_cimd_fetcher
from sandcorp_kit.core.outbound.testing import FakeNetwork
from tests.vectors import Case, cases, load

VECTOR = load("auth/cimd-fetch.json")
FIXTURES = VECTOR["fixtures"]
KEYS = {"url", "dns", "replies", "document"}


def _network(case: Case, url: str) -> tuple[FakeNetwork, dict[str, Any]]:  # Any: JSON
    dns: dict[str, Any] = {**FIXTURES["dns"], **case.get("dns", {})}  # Any: JSON
    document = {**FIXTURES["document"], **case.get("document", {})}
    net = FakeNetwork(dns)
    replies: dict[str, Any] = {url: {"status": 200}, **case.get("replies", {})}  # Any: JSON
    for at, reply in replies.items():
        answer = dns.get(urllib.parse.urlsplit(at).hostname or "")
        if not answer:
            continue
        net.reply(
            at,
            ip=answer[0],
            status=int(reply["status"]),
            headers={**FIXTURES["headers"], **reply.get("headers", {})},
            body=json.dumps(document).encode() + b" " * int(reply.get("pad_bytes", 0)),
            seconds=float(reply.get("seconds", 0.1)),
            fail="connect" if reply.get("timeout") else None,
            reason="timeout",
        )
    return net, document


@pytest.mark.parametrize("case", cases(VECTOR, KEYS | {"was"}))
def test_cimd_fetch(case: Case) -> None:
    run_case(case)


def run_case(case: Case) -> None:
    url = case.get("url", FIXTURES["url"])
    net, document = _network(case, url)
    expect = case["expect"]
    with use_cimd_fetcher(SafeFetcher(net.public())):
        try:
            metadata = fetch_metadata(url)
        except CimdRejected as error:
            assert not expect["accepted"]
            assert error.reason == expect["reason"]
        else:
            assert expect["accepted"], metadata
            assert expect["reason"] is None
            assert metadata.redirect_uris == document["redirect_uris"]
    good = {"93.184.215.14", "93.184.215.15"}
    if expect["accepted"]:  # 받아들인 사례의 주소는 그 사례가 준 해석 결과다
        good |= {ip for found in case.get("dns", {}).values() for ip in found or []}
    allowed = {ipaddress.ip_address(ip) for ip in good}  # 매핑 표기는 판마다 다르다(3.12)
    for ip in net.connections:  # 막힌 주소로는 연결 자체를 하지 않는다
        assert ipaddress.ip_address(ip) in allowed
