"""문서 템플릿 등록과 HTML 만들기(spec/modules/documents.md 「템플릿」).

템플릿 HTML·CSS 는 **코드 저장소에서 온 것만** 등록한다(화면에서 편집하지 않는다). 데이터 값은
Django 템플릿 엔진의 자동 이스케이프로 들어가고, 바깥 자원은 자식 프로세스의 fetcher 가 허용한 둘
(`kit-static:`·`kit-file:`)뿐이다(`render_child.py`).

    from sandcorp_kit.documents.templates import DocumentTemplate, template

    template(DocumentTemplate(key="quote", version=1, number_prefix="Q", html=..., css=...))

앱 적재 때(`ready` 가 부르는 모듈 최상위)만 등록한다 — 같은 (key, version) 을 다른
내용으로 다시 등록하면 `RegistryConflict`. 이미 발행한 문서는 자기 `template_version`
으로 다시 그릴 수 있어야 하므로 옛 판을 지우지 않는다.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from django.template import Context, Engine

from sandcorp_kit.core.errors import InvalidArgs, KitConfigError
from sandcorp_kit.core.ext.registry import Registry
from sandcorp_kit.documents.errors import UnknownTemplate

BUILTIN = Path(__file__).resolve().parent / "builtin"
FONT_FACE = """\
@font-face { font-family: "Pretendard"; font-weight: 400;
  src: url("kit-static:fonts/Pretendard-Regular.otf"); }
@font-face { font-family: "Pretendard"; font-weight: 700;
  src: url("kit-static:fonts/Pretendard-Bold.otf"); }
"""
MAX_DATA_BYTES = 256 * 1024
FILE_ID = re.compile(r"[0-9A-Z]{26}")
KIT_FILE = re.compile(r"kit-file:([0-9A-Z]{26})")
_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
_PREFIX = re.compile(r"[A-Z][A-Z0-9]{0,7}")
_NUMBER = re.compile(r"[A-Za-z0-9._-]{1,40}")
DEFAULT_NUMBER_FORMAT = "{prefix}-{year}-{seq:04d}"


@dataclass(frozen=True, slots=True)
class DocumentTemplate:
    """`key`(quote·invoice·settlement·contract 등)·`version` 이 한 판이다.

    `required` 는 데이터의 필수 최상위 칸, `file_fields` 는 값이 `StoredFile` id(이미지)인 칸 —
    발행할 때 같은 테넌트·읽기 권한·이미지 형식을 확인해 자식에게 바이트를 준다.
    `number_format` 은 `{prefix}`·`{year}`·`{seq}` 를 쓰는 `str.format` 문자열이고
    `{seq` 가 꼭 있어야 한다.
    """

    key: str
    version: int
    html: str
    number_prefix: str
    title: str = ""
    css: str = ""
    number_format: str = DEFAULT_NUMBER_FORMAT
    required: tuple[str, ...] = ()
    file_fields: tuple[str, ...] = ()


def _validate(key: tuple[str, int], value: DocumentTemplate) -> None:
    name, version = key
    if (value.key, value.version) != (name, version):
        raise KitConfigError(f"템플릿 키가 값과 다르다: {key!r}")
    if not _KEY.fullmatch(value.key) or value.version < 1:
        raise KitConfigError(f"템플릿 key 는 [a-z][a-z0-9_]*, version 은 1 이상: {key!r}")
    if not _PREFIX.fullmatch(value.number_prefix):
        raise KitConfigError(f"템플릿 {name}: number_prefix 는 대문자·숫자 8자 이내")
    if "{seq" not in value.number_format:
        raise KitConfigError(f"템플릿 {name}: number_format 에 {{seq}} 가 있어야 한다")
    try:
        sample = value.number_format.format(prefix=value.number_prefix, year=2026, seq=1)
    except (KeyError, IndexError, ValueError):
        raise KitConfigError(f"템플릿 {name}: number_format 이 틀렸다") from None
    if not _NUMBER.fullmatch(sample):
        raise KitConfigError(f"템플릿 {name}: 번호는 영문·숫자·.·_·- 40자 이내")
    for field in value.file_fields:
        if field not in value.required and not field.isidentifier():
            raise KitConfigError(f"템플릿 {name}: file_fields 이름이 틀렸다")


TEMPLATES: Registry[tuple[str, int], DocumentTemplate] = Registry(
    "documents.templates", validate=_validate
)


def template(value: DocumentTemplate) -> DocumentTemplate:
    return TEMPLATES.register((value.key, value.version), value)


def find(key: str, version: int | None = None) -> DocumentTemplate:
    """`version` 이 없으면 가장 높은 판. 없으면 `UnknownTemplate`(400)."""
    if version is not None:
        found = TEMPLATES.get((key, version))
    else:
        versions = [v for (k, v) in TEMPLATES if k == key]
        found = TEMPLATES.get((key, max(versions))) if versions else None
    if found is None:
        raise UnknownTemplate("등록하지 않은 문서 템플릿이다", fields={"type": ["unknown"]})
    return found


def format_number(tpl: DocumentTemplate, year: int, seq: int) -> str:
    return tpl.number_format.format(prefix=tpl.number_prefix, year=year, seq=seq)


# --- 데이터 점검 ---


def check_data(tpl: DocumentTemplate, data: object) -> dict[str, object]:
    """발행 데이터 — JSON 객체, 크기 한도, 필수 칸, 파일 칸 모양. 틀리면 `InvalidArgs`(400).

    오류는 칸 이름만 싣는다(값은 싣지 않는다 — 개인정보·금액이 오류 본문에 나가지 않게)."""
    if not isinstance(data, dict):
        raise InvalidArgs("data 는 JSON 객체", fields={"data": ["invalid"]})
    try:
        size = len(json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError):
        raise InvalidArgs(
            "data 는 JSON 으로 쓸 수 있어야 한다", fields={"data": ["invalid"]}
        ) from None
    if size > MAX_DATA_BYTES:
        raise InvalidArgs("data 가 너무 크다", fields={"data": ["too_large"]})
    problems = {name: ["required"] for name in tpl.required if data.get(name) in (None, "", [])}
    for name in tpl.file_fields:
        value = data.get(name)
        if value is not None and not (isinstance(value, str) and FILE_ID.fullmatch(value)):
            problems[name] = ["invalid"]
    if problems:
        raise InvalidArgs("data 의 칸이 틀렸다", fields=problems)
    return {str(k): v for k, v in data.items()}


def file_ids(tpl: DocumentTemplate, data: Mapping[str, object]) -> list[str]:
    """자식에게 바이트를 줄 `StoredFile` id(파일 칸 순서, 중복 없이)."""
    found: list[str] = []
    for name in tpl.file_fields:
        value = data.get(name)
        if isinstance(value, str) and value not in found:
            found.append(value)
    return found


# --- HTML ---

_ENGINE = Engine(
    autoescape=True,
    debug=False,
    string_if_invalid="",
    libraries={"kit_documents": "sandcorp_kit.documents.templatetags.kit_documents"},
    builtins=["sandcorp_kit.documents.templatetags.kit_documents"],
)
_BASE_CSS = (BUILTIN / "base.css").read_text(encoding="utf-8")


def build_html(
    tpl: DocumentTemplate, data: Mapping[str, object], *, number: str, issued: date
) -> str:
    """완성된 문서 HTML. 본문은 템플릿(자동 이스케이프), CSS 는 코드의 것을 그대로 넣는다."""
    body = _ENGINE.from_string(tpl.html).render(
        Context(
            {
                "data": dict(data),
                "doc": {"number": number, "date": issued.isoformat(), "type": tpl.key},
            }
        )
    )
    return wrap_html(body, title=tpl.title or tpl.key, css=tpl.css)


def build_sheet(source: str, context: Mapping[str, object], *, title: str) -> str:
    """키트의 조각 템플릿(서명 쪽·증적 쪽)을 같은 엔진·기본 CSS 로 그린다. 값은 자동 이스케이프."""
    body = _ENGINE.from_string(source).render(Context(dict(context)))
    return wrap_html(body, title=title)


def wrap_html(body: str, *, title: str, css: str = "") -> str:
    """본문 조각을 문서로 감싼다(글꼴 선언·기본 CSS·`css`). 제목은 이스케이프한다."""
    sheet = f"{FONT_FACE}\n{_BASE_CSS}\n{css}"
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        f"<title>{html_lib.escape(title)}</title><style>{sheet}</style></head><body>{body}</body></html>"
    )
