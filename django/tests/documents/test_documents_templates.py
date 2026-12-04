"""문서 템플릿 — 등록 검증·번호 형식·자동 이스케이프·필터·내장 템플릿."""

from __future__ import annotations

from datetime import date

import pytest

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.ext.errors import RegistryConflict
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.documents.errors import UnknownTemplate
from sandcorp_kit.documents.templates import (
    TEMPLATES,
    DocumentTemplate,
    build_html,
    find,
    format_number,
    template,
    wrap_html,
)
from sandcorp_kit.documents.templatetags import kit_documents as tags
from tests.vectors import load


def make(**fields: object) -> DocumentTemplate:
    base: dict[str, object] = {
        "key": "memo",
        "version": 1,
        "html": "<p>x</p>",
        "number_prefix": "M",
    }
    return DocumentTemplate(**(base | fields))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad",
    [
        {"key": "Memo"},
        {"key": "1memo"},
        {"key": "a" * 40},
        {"version": 0},
        {"number_prefix": "m"},
        {"number_prefix": "TOOLONGPREFIX"},
        {"number_format": "{prefix}-{year}"},  # 연번이 없다
        {"number_format": "{prefix}-{nope}-{seq}"},
        {"number_format": "{prefix}/{seq}"},  # 번호에 쓸 수 없는 글자
        {"number_format": "{prefix}-{seq:04d}-" + "x" * 40},
    ],
)
def test_bad_registrations_are_refused(bad: dict[str, object]) -> None:
    with pytest.raises(KitConfigError):
        TEMPLATES.override({("memo", 1): make(**bad)})


def test_registering_a_different_body_under_the_same_version_conflicts() -> None:
    quote = find("quote")
    for_this_test(TEMPLATES.override({}))
    template(quote)  # 같은 것을 다시 등록하는 것은 괜찮다(앱 적재가 되풀이돼도)
    with pytest.raises(RegistryConflict):
        template(make(key="quote", version=1))


def test_find_takes_highest_version_or_the_asked_one() -> None:
    for_this_test(TEMPLATES.override({("quote", 2): make(key="quote", version=2)}))
    assert find("quote").version == 2 and find("quote", 1).version == 1
    for bad in (("quote", 3), ("nope", None)):
        with pytest.raises(UnknownTemplate):
            find(*bad)


def test_number_format() -> None:
    assert format_number(find("quote"), 2026, 7) == "Q-2026-0007"
    custom = make(number_format="{prefix}{year}{seq:06d}")
    assert format_number(custom, 2027, 12) == "M2027000012"


def test_body_is_autoescaped_and_css_comes_from_code() -> None:
    tpl = make(html="<p>{{ data.name }}</p>", css="p { color: red; }")
    html = build_html(tpl, {"name": "<script>x</script>&"}, number="M-1", issued=date(2026, 1, 1))
    assert "&lt;script&gt;x&lt;/script&gt;&amp;" in html and "<script>x" not in html
    assert "p { color: red; }" in html and "kit-static:fonts/Pretendard-Regular.otf" in html


def test_missing_values_render_empty_and_titles_are_escaped() -> None:
    html = build_html(
        make(html="<p>[{{ data.absent }}]</p>", title="<b>"),
        {},
        number="M",
        issued=date(2026, 1, 1),
    )
    assert "<p>[]</p>" in html and "<title>&lt;b&gt;</title>" in html
    assert "<title>x &amp; y</title>" in wrap_html("", title="x & y")


def test_filters_never_raise_on_unexpected_input() -> None:
    assert tags.won(15000) == "15,000원" and tags.won("15000") == "" and tags.won(True) == ""
    assert tags.count(1234567) == "1,234,567" and tags.count(None) == ""
    assert tags.line_total({"qty": 3, "unit_price": 500}) == 1500
    assert tags.line_total({"qty": "3", "unit_price": 500}) == "" and tags.line_total(None) == ""
    assert tags.lines_total([{"qty": 1, "unit_price": 5}, {"qty": 2, "unit_price": 7}]) == 19
    assert tags.lines_total([{"qty": 1}]) == "" and tags.lines_total("x") == ""
    assert tags.sum_of([{"a": 1}, {"a": 2}], "a") == 3 and tags.sum_of([{"a": 1}, {}], "a") == ""
    assert tags.kit_file("0" * 26) == f"kit-file:{'0' * 26}"
    assert tags.kit_file("file:///etc/passwd") == "" and tags.kit_file(None) == ""


def test_builtin_templates_use_only_the_two_resource_schemes() -> None:
    for case in load("documents/render.json")["cases"]:
        html = build_html(
            find(case["template"]), case["data"], number=case["number"], issued=date(2026, 12, 2)
        )
        for scheme in ("http:", "https:", "file:", "data:", "//"):
            assert f'src="{scheme}' not in html and f"url({scheme}" not in html, case["name"]
