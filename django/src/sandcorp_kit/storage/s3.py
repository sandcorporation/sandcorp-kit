"""s3 저장소 어댑터 — AWS·NCP Object Storage·R2·MinIO(S3 호환). `[s3]` extras(boto3).

boto3 는 이 모듈에서만 import 한다(Slot 이름표는 점 경로라 extras 없는 설치에서도 키트가 뜬다).

관문 밖 방어(design.md M0.2 ③ 「관문 밖」 S3 행):
- 끝점·지역은 계정 옵션(배포 설정)에서만 — `ENDPOINT_URL`(비우면 AWS)·`REGION`.
- 환경 프록시를 따르지 않는다 — `Config(proxies={})`(boto 는 `HTTPS_PROXY` 를 읽는다).
- 다른 끝점·지역으로의 리다이렉트를 따르지 않는다 — botocore 의 S3 지역 리다이렉터가 붙기 전
  `needs-retry.s3` 에서 3xx·지역 힌트 오류를 `Transient` 로 끊는다.

계정 옵션: `BUCKET`·`REGION`·`ACCESS_KEY_ID`·`SECRET_ACCESS_KEY`(비밀), 선택 `ENDPOINT_URL`.
etag 는 S3 `ETag` — 조건부 복사는 `CopySourceIfMatch`(design.md M11 「올리기」).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, ClassVar

try:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import ClientError
except ImportError:  # `[s3]` extras 없음 — 모듈은 실리고 어댑터를 만들 때 501
    _HAS_BOTO = False
else:
    _HAS_BOTO = True

from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import FeatureUnavailable, Transient
from sandcorp_kit.core.ext import AccountRef, Adapter
from sandcorp_kit.storage.backends import (
    CHUNK,
    SERVER_COPY,
    CopyRefused,
    Method,
    ObjectMissing,
    PutLimits,
    Stat,
)

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

_REDIRECT_CODES = frozenset(
    {"PermanentRedirect", "TemporaryRedirect", "AuthorizationHeaderMalformed", "Redirect"}
)
_MISSING_CODES = frozenset({"404", "NoSuchKey", "NotFound"})


def refuse_redirect(response: object = None, **_: object) -> None:
    """`needs-retry.s3` 처리기 — botocore 의 지역 리다이렉터보다 먼저 3xx·지역 힌트를 끊는다."""
    if not isinstance(response, tuple) or len(response) != 2:
        return
    http, parsed = response
    status = getattr(http, "status_code", 0)
    error = parsed.get("Error", {}) if isinstance(parsed, Mapping) else {}
    code = error.get("Code", "") if isinstance(error, Mapping) else ""
    if 300 <= status < 400 or code in _REDIRECT_CODES:
        raise Transient("S3 가 다른 끝점·지역으로 보냈다 — 설정의 끝점·지역을 확인")


class _Reader:
    """청크 반복자를 `read(n)` 파일처럼 — `upload_fileobj` 가 멀티파트로 흘려 올린다."""

    def __init__(self, stream: Iterable[bytes]) -> None:
        self._it = iter(stream)
        self._buf = b""

    def read(self, size: int = -1) -> bytes:
        while size < 0 or len(self._buf) < size:
            chunk = next(self._it, None)
            if chunk is None:
                break
            self._buf += chunk
        if size < 0:
            out, self._buf = self._buf, b""
        else:
            out, self._buf = self._buf[:size], self._buf[size:]
        return out


class S3Storage(Adapter):
    name: ClassVar[str] = "s3"
    fake: ClassVar[bool] = False
    capabilities: ClassVar[frozenset[str]] = frozenset({SERVER_COPY})
    required_options: ClassVar[frozenset[str]] = frozenset(
        {"BUCKET", "REGION", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY"}
    )

    def __init__(
        self,
        options: Mapping[str, object],
        *,
        account: AccountRef,
        client: S3Client | None = None,
    ) -> None:
        if not _HAS_BOTO:
            raise FeatureUnavailable("s3", "s3 저장소는 `sandcorp-kit[s3]`(boto3)가 필요하다")
        super().__init__(options, account=account)
        self._client = client

    def __repr__(self) -> str:  # 옵션(비밀 키)을 내보이지 않는다
        return f"S3Storage(account={self.account.id!r})"

    @property
    def bucket(self) -> str:
        return self.option("BUCKET")

    def client(self) -> S3Client:
        if self._client is None:
            session = boto3.session.Session()
            self._client = session.client(
                "s3",
                region_name=self.option("REGION"),
                endpoint_url=self.option("ENDPOINT_URL") or None,
                aws_access_key_id=self.option("ACCESS_KEY_ID"),
                aws_secret_access_key=self.option("SECRET_ACCESS_KEY"),
                config=Config(
                    proxies={},
                    signature_version="s3v4",
                    s3={"addressing_style": "path"},
                    retries={"max_attempts": 2, "mode": "standard"},
                ),
            )
            self._client.meta.events.register_first("needs-retry.s3", refuse_redirect)
        return self._client

    def put(self, key: str, stream: Iterable[bytes], content_type: str) -> Stat:
        guard_effect("저장소 put")
        self.client().upload_fileobj(
            _Reader(stream),  # type: ignore[arg-type]  # read(n) 만 쓰는 파일 꼴
            self.bucket,
            key,
            ExtraArgs={"ContentType": content_type},
        )
        return self.stat(key)

    def open(self, key: str) -> Iterator[bytes]:
        try:
            body = self.client().get_object(Bucket=self.bucket, Key=key)["Body"]
        except ClientError as error:
            raise self._missing(error, key) from None
        return iter(body.iter_chunks(CHUNK))

    def stat(self, key: str) -> Stat:
        try:
            head = self.client().head_object(Bucket=self.bucket, Key=key)
        except ClientError as error:
            raise self._missing(error, key) from None
        return Stat(int(head["ContentLength"]), str(head["ETag"]))

    def delete(self, key: str) -> None:
        guard_effect("저장소 delete")
        self.client().delete_object(Bucket=self.bucket, Key=key)

    def signed_url(
        self,
        key: str,
        method: Method = "GET",
        expires: int = 300,
        filename: str | None = None,
        limits: PutLimits | None = None,
    ) -> str:
        params: dict[str, object] = {"Bucket": self.bucket, "Key": key}
        if method == "PUT":
            if limits is not None:  # 형식·길이가 서명에 들어간다(다르면 S3 가 거부)
                params |= {"ContentType": limits.content_type, "ContentLength": limits.length}
            op = "put_object"
        else:
            if filename:
                params["ResponseContentDisposition"] = _disposition(filename)
            op = "get_object"
        return self.client().generate_presigned_url(op, Params=params, ExpiresIn=expires)

    def copy(self, src: str, dst: str, *, if_match: str) -> None:
        guard_effect("저장소 copy")
        try:
            self.client().copy_object(
                Bucket=self.bucket,
                Key=dst,
                CopySource={"Bucket": self.bucket, "Key": src},
                CopySourceIfMatch=if_match,
                MetadataDirective="COPY",
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in ("PreconditionFailed", "412"):
                raise CopyRefused(src) from None
            raise self._missing(error, src) from None

    @staticmethod
    def _missing(error: ClientError, key: str) -> Exception:
        if error.response.get("Error", {}).get("Code") in _MISSING_CODES:
            return ObjectMissing(key)
        return error


def _disposition(filename: str) -> str:
    from django.utils.http import content_disposition_header

    return content_disposition_header(True, filename) or "attachment"
