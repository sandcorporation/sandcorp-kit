"""s3 어댑터(M11) — `botocore.stub.Stubber` 로 요청 인자·오류 번역을 본다(실계정·실네트워크 없음).

design.md M11·M0.2 ③ 「관문 밖」 S3 행: presigned 인자(형식·길이·내려받을 이름), 환경 프록시 무시,
리다이렉트 거부(`Transient`·첫 번째 등록), 조건부 복사 412 → `CopyRefused`, 404 → `ObjectMissing`,
`repr` 에 비밀 없음. boto3 가 없는 설치(extras `none`)는 건너뛴다.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

boto3 = pytest.importorskip("boto3")

from botocore.stub import Stubber  # noqa: E402

from sandcorp_kit.core.errors import FeatureUnavailable, Transient  # noqa: E402
from sandcorp_kit.core.ext.adapter import AccountRef  # noqa: E402
from sandcorp_kit.storage import s3 as s3_module  # noqa: E402
from sandcorp_kit.storage.backends import (  # noqa: E402
    CopyRefused,
    ObjectMissing,
    PutLimits,
)
from sandcorp_kit.storage.s3 import S3Storage, refuse_redirect  # noqa: E402

SECRET = "SECRETKEY-do-not-log"
OPTIONS = {
    "BUCKET": "kit-bucket",
    "REGION": "ap-northeast-2",
    "ACCESS_KEY_ID": "AKIAEXAMPLE000000000",
    "SECRET_ACCESS_KEY": SECRET,
    "ENDPOINT_URL": "https://objects.example.test",
}
ACCOUNT = AccountRef("storage.backend", "s3", "default", "s3-test")


def _adapter(**kwargs: object) -> S3Storage:
    return S3Storage(OPTIONS, account=ACCOUNT, **kwargs)  # type: ignore[arg-type]


@pytest.fixture
def adapter() -> S3Storage:
    return _adapter()


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(url).query)


def test_presigned_put_carries_content_type_and_length(adapter: S3Storage) -> None:
    url = adapter.signed_url(
        "t1/_incoming/A1", "PUT", expires=300, limits=PutLimits("application/pdf", 1234)
    )
    query = _query(url)
    assert urlparse(url).netloc == "objects.example.test"
    assert query["X-Amz-Expires"] == ["300"]
    signed = query["X-Amz-SignedHeaders"][0].split(";")
    assert "content-length" in signed
    assert "content-type" in signed
    assert SECRET not in url


def test_presigned_get_pins_download_name(adapter: S3Storage) -> None:
    url = adapter.signed_url("t1/docs/A1", "GET", filename="안내문 final.pdf")
    disposition = _query(url)["response-content-disposition"][0]
    assert disposition.startswith("attachment;")
    assert "filename*=utf-8''" in disposition
    assert "response-content-disposition" not in _query(adapter.signed_url("t1/docs/A1", "GET"))


def test_head_and_open_map_missing_to_object_missing(adapter: S3Storage) -> None:
    client = adapter.client()
    with Stubber(client) as stub:
        stub.add_client_error("head_object", service_error_code="404", http_status_code=404)
        stub.add_client_error("get_object", service_error_code="NoSuchKey", http_status_code=404)
        with pytest.raises(ObjectMissing):
            adapter.stat("t1/_incoming/A1")
        with pytest.raises(ObjectMissing):
            adapter.open("t1/_incoming/A1")
        stub.assert_no_pending_responses()


def test_stat_reads_size_and_etag(adapter: S3Storage) -> None:
    with Stubber(adapter.client()) as stub:
        stub.add_response(
            "head_object",
            {"ContentLength": 7, "ETag": '"abc"'},
            {"Bucket": "kit-bucket", "Key": "t1/docs/A1"},
        )
        stat = adapter.stat("t1/docs/A1")
    assert (stat.size, stat.etag) == (7, '"abc"')


def test_server_copy_is_conditioned_on_etag(adapter: S3Storage) -> None:
    expected = {
        "Bucket": "kit-bucket",
        "Key": "t1/docs/B2",
        "CopySource": {"Bucket": "kit-bucket", "Key": "t1/_incoming/A1"},
        "CopySourceIfMatch": '"abc"',
        "MetadataDirective": "COPY",
    }
    with Stubber(adapter.client()) as stub:
        stub.add_response("copy_object", {}, expected)
        adapter.copy("t1/_incoming/A1", "t1/docs/B2", if_match='"abc"')
        stub.assert_no_pending_responses()


@pytest.mark.parametrize("code", ["PreconditionFailed", "412"])
def test_copy_412_is_refused(adapter: S3Storage, code: str) -> None:
    with Stubber(adapter.client()) as stub:
        stub.add_client_error("copy_object", service_error_code=code, http_status_code=412)
        with pytest.raises(CopyRefused):
            adapter.copy("t1/_incoming/A1", "t1/docs/B2", if_match='"changed"')


def test_copy_missing_source_is_object_missing(adapter: S3Storage) -> None:
    with Stubber(adapter.client()) as stub:
        stub.add_client_error("copy_object", service_error_code="NoSuchKey", http_status_code=404)
        with pytest.raises(ObjectMissing):
            adapter.copy("t1/_incoming/A1", "t1/docs/B2", if_match='"abc"')


def test_delete_is_one_delete_object_call(adapter: S3Storage) -> None:
    with Stubber(adapter.client()) as stub:
        stub.add_response("delete_object", {}, {"Bucket": "kit-bucket", "Key": "t1/docs/A1"})
        adapter.delete("t1/docs/A1")
        stub.assert_no_pending_responses()


def test_client_ignores_environment_proxy_and_registers_redirect_guard_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.test:3128")
    client = _adapter().client()
    assert getattr(client.meta.config, "proxies") == {}  # noqa: B009 — stub 에 없는 속성
    assert client.meta.endpoint_url == "https://objects.example.test"
    redirect = SimpleNamespace(status_code=301)
    # 첫 번째 등록 — botocore 의 지역 리다이렉터가 붙기 전에 끊는다.
    with pytest.raises(Transient):
        client.meta.events.emit(
            "needs-retry.s3", response=(redirect, {}), attempts=1, caught_exception=None
        )


@pytest.mark.parametrize(
    ("status", "code"),
    [(301, ""), (307, ""), (400, "AuthorizationHeaderMalformed"), (301, "PermanentRedirect")],
)
def test_refuse_redirect_cuts_redirects_and_region_hints(status: int, code: str) -> None:
    parsed = {"Error": {"Code": code}} if code else {}
    with pytest.raises(Transient):
        refuse_redirect(response=(SimpleNamespace(status_code=status), parsed))


@pytest.mark.parametrize("response", [None, (), (SimpleNamespace(status_code=200), {})])
def test_refuse_redirect_lets_ordinary_responses_through(response: object) -> None:
    refuse_redirect(response=response)  # 끊지 않는다 — 예외 없이 끝난다


def test_repr_and_errors_hide_secrets(adapter: S3Storage) -> None:
    assert SECRET not in repr(adapter)
    assert OPTIONS["ACCESS_KEY_ID"] not in repr(adapter)
    assert SECRET not in str(adapter.options.get("BUCKET"))
    with Stubber(adapter.client()) as stub:
        stub.add_client_error("get_object", service_error_code="AccessDenied", http_status_code=403)
        with pytest.raises(Exception) as caught:
            adapter.open("t1/docs/A1")
    assert SECRET not in str(caught.value)


def test_without_boto3_the_adapter_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s3_module, "_HAS_BOTO", False)
    with pytest.raises(FeatureUnavailable):
        _adapter()


def test_signed_urls_are_short_lived(adapter: S3Storage) -> None:
    url = adapter.signed_url("t1/docs/A1", "GET", expires=int(timedelta(minutes=5).total_seconds()))
    assert _query(url)["X-Amz-Expires"] == ["300"]
