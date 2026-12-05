"""CI 가 쓰는 판의 고정 — Playwright 판은 한 값, 외부 이미지는 digest."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_playwright_version_is_one_value() -> None:
    """데모 프런트의 `@playwright/test` 가 바뀌면 시험 이미지·글꼴 스크립트의 판도 같이 올린다."""
    web = "django/example/web"
    declared = json.loads(_read(f"{web}/package.json"))["devDependencies"]["@playwright/test"]
    locked = json.loads(_read(f"{web}/package-lock.json"))["packages"]
    image = re.findall(r"playwright:v([\d.]+)-noble", _read("tools/vendor/Dockerfile"))
    fonts = re.findall(r"playwright:v([\d.]+)-noble", _read("tools/pw-fonts.sh"))

    assert locked["node_modules/@playwright/test"]["version"] == declared
    assert image == [declared]
    assert fonts and set(fonts) == {declared}


def test_test_images_are_pinned_by_digest() -> None:
    """DB·Redis·납품 시험 이미지."""
    dockerfile = _read("tools/vendor/Dockerfile")
    refs = re.findall(r"^FROM (\S+)", dockerfile, re.M)
    refs += re.findall(r"^COPY --from=(\S+)", dockerfile, re.M)
    workflow = _read(".github/workflows/pr-check.yml")
    redis = re.findall(r"redis:\d[\w.-]*(?:@sha256:[0-9a-f]{64})?", workflow)

    assert refs and redis
    assert [ref for ref in [*refs, *redis] if not DIGEST.search(ref)] == []
    # DB 컨테이너의 이미지는 행렬 칸(tools/ci_gate.py)이 준다.
    assert workflow.count("${{ matrix.image }}") == 2


def test_ops_images_are_pinned_and_ci_pulls_the_same_digests() -> None:
    """운영 묶음의 이미지(선택 프로필 minio 의 S3 호환 이미지 포함)."""
    compose = _read("ops/django/compose.yml") + _read("ops/django/compose.e2e.yml")
    refs = [
        re.sub(r"^\$\{\w+:-(.*)\}$", r"\1", ref)
        for ref in re.findall(r"^\s+(?:image|PYTHON_IMAGE): (\S+)$", compose, re.M)
        if "KIT_IMAGE" not in ref
    ]
    s3 = re.search(r"^  minio:\n    image: (\S+)$", compose, re.M)
    dockerfile = _read("ops/django/Dockerfile")
    refs += re.findall(r"^ARG PYTHON_IMAGE=(\S+)", dockerfile, re.M)
    web_dockerfile = _read("ops/django/Dockerfile.web")  # 공개 데모의 화면 이미지
    refs += re.findall(r"^ARG NODE_IMAGE=(\S+)", web_dockerfile, re.M)
    workflow = _read(".github/workflows/pr-check.yml")
    mirrored = re.findall(r"^\s+KIT_\w+_IMAGE: mirror\.gcr\.io/(?:library/)?(\S+)$", workflow, re.M)

    assert [ref for ref in re.findall(r"^FROM (\S+)", dockerfile, re.M)] == ["${PYTHON_IMAGE}"] * 2
    froms = re.findall(r"^FROM (\S+)", web_dockerfile, re.M)
    assert froms == ["${NODE_IMAGE}"] * 2
    assert s3 and s3.group(1) in refs
    assert len(refs) == 7 and [ref for ref in refs if not DIGEST.search(ref)] == []
    # CI 는 선택 프로필 minio 를 올리지 않으므로 그 이미지만 미러 목록에 없다.
    # 같은 이미지를 쓰는 잡(운영 묶음·공개 데모)은 각자 적으므로 중복은 한 번으로 센다.
    assert sorted(set(mirrored)) == sorted(set(refs) - {s3.group(1)})


def test_actions_are_pinned_by_commit_and_checkout_drops_the_token() -> None:
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        # 같은 저장소의 재사용 워크플로(`./.github/workflows/…`)는 커밋 고정 대상이 아니다.
        uses = [ref for ref in re.findall(r"uses: (\S+)", text) if not ref.startswith("./")]
        assert uses, path.name
        assert [ref for ref in uses if not re.search(r"@[0-9a-f]{40}$", ref)] == [], path.name
        assert text.count("persist-credentials: false") == text.count("uses: actions/checkout@")
        assert re.search(r"^permissions:\n  contents: read$", text, re.M), path.name


def test_ci_prunes_the_uv_cache_and_checks_browser_libraries() -> None:
    workflow = _read(".github/workflows/pr-check.yml")
    setups = workflow.count("uses: astral-sh/setup-uv@")

    assert setups > 0 and workflow.count("prune-cache: true") == setups
    install = workflow.index("npx playwright install --only-shell chromium")
    assert 'libs="$(ldd "$shell")"' in workflow[install : install + 600]
