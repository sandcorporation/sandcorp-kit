"""`tools/kit_vendor.py` — 납품 묶음의 해시·내부 이름·출처·라이선스 검사(K24, spec/vendor.md).

묶음 전체를 만들고 두 컨테이너에서 빌드·시험하는 판정은 CI `vendor` 잡(`tools/vendor-check.sh`).
이 파일도 소스 묶음에 들어가 검사받으므로 내부 이름은 글자 그대로 적지 않고 이어 붙인다.
"""

import importlib.util
import io
import json
import sys
import tarfile
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("kit_vendor", ROOT / "tools/kit_vendor.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


kv = _load()

SSH = "ssh:" + "//build@internal.example/kit.git"
ORG = "sandcorp" + "oration"
GHP = "npm.pkg." + "github.com"


def _tgz(members: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in members.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _zip(members: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in members.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def _write(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)


def _vendor(tmp_path: Path) -> Path:
    vendor = tmp_path / "vendor"
    _write(vendor / "LICENSE.md", (ROOT / "tools/vendor/LICENSE.md").read_text(encoding="utf-8"))
    _write(vendor / "NOTICE.md", (ROOT / "tools/vendor/NOTICE.md").read_text(encoding="utf-8"))
    _write(vendor / "Pretendard-LICENSE.txt", "SIL OPEN FONT LICENSE Version 1.1")
    _write(vendor / "python/sandcorp_kit-0.1.0-py3-none-any.whl", _zip({"a/b.py": "x = 1\n"}))
    _write(vendor / "npm/sandcorp-kit-ui-0.1.0.tgz", _tgz({"package/index.js": "export {}\n"}))
    return vendor


# ── SHA256SUMS ─────────────────────────────────────────────────────────────────


def test_sums_round_trip_and_every_kind_of_drift(tmp_path: Path) -> None:
    vendor = _vendor(tmp_path)
    kv.write_sums(vendor)
    lines = (vendor / "SHA256SUMS").read_text().splitlines()
    assert [line.split("  ")[1] for line in lines] == sorted(
        ["LICENSE.md", "NOTICE.md", "Pretendard-LICENSE.txt", "npm/sandcorp-kit-ui-0.1.0.tgz",
         "python/sandcorp_kit-0.1.0-py3-none-any.whl"]
    )  # fmt: skip
    assert kv.verify_sums(vendor) == []

    (vendor / "NOTICE.md").write_text("바뀜")
    (vendor / "LICENSE.md").unlink()
    _write(vendor / "extra.txt", "더함")
    assert kv.verify_sums(vendor) == [
        "빠짐: LICENSE.md",
        "목록에 없음: extra.txt",
        "해시 다름: NOTICE.md",
    ]


def test_sums_missing_file(tmp_path: Path) -> None:
    assert kv.verify_sums(_vendor(tmp_path)) == ["SHA256SUMS 없음"]


# ── 내부 이름 ──────────────────────────────────────────────────────────────────


def test_internal_names_found_inside_every_kit_artifact(tmp_path: Path) -> None:
    vendor = _vendor(tmp_path)
    _write(vendor / "python/sandcorp_kit-0.1.0-py3-none-any.whl", _zip({"k/x.py": f"# {SSH}\n"}))
    _write(vendor / "python/sandcorp_kit-0.1.0.tar.gz", _tgz({"k/PKG-INFO": f"Home: {ORG}\n"}))
    _write(vendor / "npm/sandcorp-kit-ui-0.1.0.tgz", _tgz({"package/.npmrc": "x"}))
    _write(
        vendor / "npm/sandcorp-kit-ui-0.1.0.tgz",
        _tgz({"package/package.json": json.dumps({"dependencies": {"x": f"https://{GHP}/x"}})}),
    )
    _write(
        vendor / "src/sandcorp-kit-0.1.0.tar.gz",
        _tgz({"sandcorp-kit-0.1.0/a.md": "kit.ts" + ".net"}),
    )
    _write(vendor / "README.md", "git@" + "example.com:team/kit.git")

    hits = kv.scan_internal(vendor, kv.deny_patterns(None))
    assert sorted(h.split("!")[0].split(":")[0] for h in hits) == [
        "README.md",
        "npm/sandcorp-kit-ui-0.1.0.tgz",
        "python/sandcorp_kit-0.1.0-py3-none-any.whl",
        "python/sandcorp_kit-0.1.0.tar.gz",
        "src/sandcorp-kit-0.1.0.tar.gz",
    ]


def test_publish_config_is_not_an_install_path(tmp_path: Path) -> None:
    """올리기 전용 `publishConfig` 만 보지 않는다 — 같은 주소가 다른 키에 있으면 잡는다."""
    vendor = _vendor(tmp_path)
    manifest = {"name": "@sandcorp-kit/ui", "publishConfig": {"registry": f"https://{GHP}"}}
    npm = vendor / "npm/sandcorp-kit-ui-0.1.0.tgz"
    _write(npm, _tgz({"package/package.json": json.dumps(manifest)}))
    src = {"sandcorp-kit-0.1.0/ui/package.json": json.dumps(manifest)}
    _write(vendor / "src/sandcorp-kit-0.1.0.tar.gz", _tgz(src))
    assert kv.scan_internal(vendor, kv.deny_patterns(None)) == []
    leaked = {**manifest, "repository": f"https://{GHP}/x"}
    _write(npm, _tgz({"package/package.json": json.dumps(leaked)}))
    assert len(kv.scan_internal(vendor, kv.deny_patterns(None))) == 1


@pytest.mark.parametrize(
    "text",
    ["설계: " + "docs/" + "design.md §9", "명령은 " + "CLAUDE" + ".md", "# 고침(" + "PR #" + "71)"],
)
def test_kit_repo_references_do_not_ship(tmp_path: Path, text: str) -> None:
    """묶음에 없는 키트 저장소 문서·리뷰 번호를 가리키는 글은 내부 참조로 잡는다."""
    vendor = _vendor(tmp_path)
    _write(vendor / "src/sandcorp-kit-0.1.0.tar.gz", _tgz({"sandcorp-kit-0.1.0/a.py": text}))
    _write(vendor / "npm/sandcorp-kit-ui-0.1.0.tgz", _tgz({"package/LICENSE.md": text}))
    hits = kv.scan_internal(vendor, kv.deny_patterns(None))
    assert [h.split("!")[0] for h in hits] == [
        "npm/sandcorp-kit-ui-0.1.0.tgz",
        "src/sandcorp-kit-0.1.0.tar.gz",
    ]


def test_repo_deny_list_and_extra_deny_file(tmp_path: Path) -> None:
    extra = tmp_path / "deny.txt"
    extra.write_text("# 주석\nbuild-box-\\d+\\.corp\n")
    deny = kv.deny_patterns(extra)
    assert deny.search("pip install " + "sandcorp" + "-auth" + "kit")
    assert deny.search("https://build-box-7.corp/simple")
    assert not deny.search("https://pypi.org/simple · demo.sandcorp.co.kr · @sandcorp-kit/ui")


def test_missing_extra_deny_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(kv.VendorError):
        kv.deny_patterns(tmp_path / "없음.txt")


def test_third_party_contents_are_not_scanned_but_names_and_cache_index_are(
    tmp_path: Path,
) -> None:
    vendor = _vendor(tmp_path)
    # 제3자 휠 본문의 ssh 주소는 그쪽 사정 — 출처는 잠금 검사가 본다.
    _write(vendor / "wheelhouse/thirdparty-1.0-py3-none-any.whl", _zip({"t/README": SSH}))
    _write(vendor / "npm-cache/_cacache/content-v2/sha512/aa/bb", _tgz({"package/x": SSH}))
    clean = kv.scan_internal(vendor, kv.deny_patterns(None))
    assert clean == []

    _write(vendor / f"wheelhouse/{ORG}_tool-1.0-py3-none-any.whl", _zip({}))
    _write(vendor / "npm-cache/_cacache/index-v5/aa/bb", f"https://{GHP}/x.tgz")
    hits = kv.scan_internal(vendor, kv.deny_patterns(None))
    assert len(hits) == 2


def test_harness_files_in_source_bundle_are_exempt_only_there(tmp_path: Path) -> None:
    vendor = _vendor(tmp_path)
    line = f"--add-host {GHP}:127.0.0.1"
    _write(
        vendor / "src/sandcorp-kit-0.1.0.tar.gz",
        _tgz({"sandcorp-kit-0.1.0/tools/vendor-check.sh": line, "sandcorp-kit-0.1.0/x.sh": line}),
    )
    hits = kv.scan_internal(vendor, kv.deny_patterns(None))
    assert [h.split(": ")[0] for h in hits] == [
        "src/sandcorp-kit-0.1.0.tar.gz!sandcorp-kit-0.1.0/x.sh"
    ]


# ── 출처 ───────────────────────────────────────────────────────────────────────


def test_uv_lock_only_pypi_and_vendor_paths(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text(
        """
[[package]]
name = "django"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "sandcorp-kit"
source = { path = "vendor/python/sandcorp_kit-0.1.0-py3-none-any.whl" }

[[package]]
name = "private"
source = { registry = "https://pkgs.example.com/simple" }

[[package]]
name = "fork"
source = { git = "https://example.com/fork.git?rev=1" }
"""
    )
    problems = kv.check_uv_lock(lock)
    assert [p.split(":")[1].split()[0] for p in problems] == ["private", "fork"]


def test_npm_lock_only_npmjs_and_file(tmp_path: Path) -> None:
    lock = tmp_path / "package-lock.json"
    lock.write_text(
        json.dumps(
            {
                "packages": {
                    "": {"name": "web"},
                    "node_modules/zod": {
                        "resolved": "https://registry.npmjs.org/zod/-/zod-3.25.76.tgz"
                    },
                    "node_modules/@sandcorp-kit/ui": {"resolved": "file:../vendor/npm/x.tgz"},
                    "node_modules/linked": {"resolved": "../ui", "link": True},
                    "node_modules/@acme/x": {"resolved": "https://npm.example.com/x.tgz"},
                }
            }
        )
    )
    assert kv.check_npm_lock(lock) == [
        "package-lock.json: node_modules/@acme/x 출처 https://npm.example.com/x.tgz"
    ]


def test_npmrc_registry_must_be_npmjs(tmp_path: Path) -> None:
    (tmp_path / ".npmrc").write_text(
        "install-links=true\nregistry=https://registry.npmjs.org\n@acme:registry=https://npm.example.com/\n"
    )
    assert kv.check_npmrc(tmp_path) == [".npmrc: @acme:registry=https://npm.example.com/"]


# ── 라이선스 ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "gpl"),
    [
        ("License-Expression: GPL-3.0-only", True),
        ("License: AGPL-3.0-or-later", True),
        ("Classifier: License :: OSI Approved :: GNU General Public License v3 (GPLv3)", True),
        ("Classifier: License :: OSI Approved :: GNU Affero General Public License v3", True),
        ("License-Expression: LGPL-2.1-or-later", False),
        (
            "Classifier: License :: OSI Approved :: GNU Lesser General Public License v3 (LGPLv3)",
            False,
        ),
        ("License-Expression: Apache-2.0 OR BSD-3-Clause", False),
        # 고를 수 있는 갈래에 GPL 이 아닌 것이 있으면 통과, 모두 GPL 이면 막는다
        ("License-Expression: GPL-2.0-or-later OR LGPL-2.1-or-later OR MPL-1.1", False),
        ("License-Expression: (GPL-2.0-only OR GPL-3.0-only)", True),
        ("License-Expression: GPL-3.0-only AND MIT", True),
        ("MIT", False),
    ],
)
def test_gpl_detection(text: str, gpl: bool) -> None:
    assert kv.is_gpl(text) is gpl


def test_license_check_reads_wheel_metadata_and_npm_lock(tmp_path: Path) -> None:
    wheelhouse = tmp_path / "wheelhouse"
    meta = "Metadata-Version: 2.4\nName: {n}\nLicense-Expression: {lic}\n\nbody GPL mention\n"
    for name, lic in (("ok", "MIT"), ("bad", "GPL-2.0-only")):
        _write(
            wheelhouse / f"{name}-1.0-py3-none-any.whl",
            _zip({f"{name}-1.0.dist-info/METADATA": meta.format(n=name, lic=lic)}),
        )
    lock = tmp_path / "package-lock.json"
    lock.write_text(
        json.dumps(
            {
                "packages": {
                    "node_modules/a": {"license": "MIT"},
                    "node_modules/b": {"license": "AGPL-3.0"},
                }
            }
        )
    )
    assert kv.check_licenses(wheelhouse, lock) == [
        "bad-1.0-py3-none-any.whl: License-Expression: GPL-2.0-only",
        "node_modules/b: AGPL-3.0",
    ]


# ── npm 캐시 플랫폼 ────────────────────────────────────────────────────────────


def test_npm_cache_keeps_only_packages_for_the_target_platform() -> None:
    url = "https://registry.npmjs.org/{}/-/x.tgz"
    lock = {
        "packages": {
            "": {},
            "node_modules/a": {"resolved": url.format("a")},
            "node_modules/swc-linux-gnu": {
                "resolved": url.format("swc-linux-gnu"), "os": ["linux"], "cpu": ["x64"],
                "libc": ["glibc"],
            },
            "node_modules/swc-linux-musl": {
                "resolved": url.format("swc-linux-musl"), "os": ["linux"], "cpu": ["x64"],
                "libc": ["musl"],
            },
            "node_modules/swc-darwin": {"resolved": url.format("swc-darwin"), "os": ["darwin"]},
            "node_modules/not-arm": {"resolved": url.format("not-arm"), "cpu": ["!arm64"]},
            "node_modules/kit": {"resolved": "file:../vendor/npm/x.tgz"},
        }
    }  # fmt: skip
    target = kv.Platform(os="linux", cpu="x64", libc="glibc")
    assert kv.npm_urls(lock, target) == [url.format(n) for n in ("a", "not-arm", "swc-linux-gnu")]
    arm = kv.Platform(os="linux", cpu="arm64", libc="glibc")
    assert url.format("not-arm") not in kv.npm_urls(lock, arm)


# ── 검사 묶음(CLI) ─────────────────────────────────────────────────────────────


def test_check_command_reports_contract_text_and_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vendor = _vendor(tmp_path)
    (vendor / "NOTICE.md").unlink()
    kv.write_sums(vendor)
    assert kv.main(["check", str(tmp_path)]) == 1
    assert "계약 문구 — vendor/NOTICE.md 없음" in capsys.readouterr().err

    _write(vendor / "NOTICE.md", (ROOT / "tools/vendor/NOTICE.md").read_text(encoding="utf-8"))
    kv.write_sums(vendor)
    assert kv.main(["check", str(tmp_path)]) == 0


def test_check_requires_notice_rows_and_font_license(tmp_path: Path) -> None:
    vendor = _vendor(tmp_path)
    notice = (vendor / "NOTICE.md").read_text(encoding="utf-8")
    assert kv.notice_problems(vendor) == []
    (vendor / "NOTICE.md").write_text(
        "\n".join(line for line in notice.splitlines() if "tailwindcss" not in line),
        encoding="utf-8",
    )
    (vendor / "Pretendard-LICENSE.txt").unlink()
    kv.write_sums(vendor)
    found = kv.check(tmp_path, kv.Projects(None, None), kv.deny_patterns(None))
    assert "고지 — NOTICE.md 에 tailwindcss 행 없음" in found
    assert "고지 — Pretendard-LICENSE.txt 동봉 안 됨" in found
    (vendor / "NOTICE.md").write_text(notice.replace("SIL OFL 1.1", "OFL"), encoding="utf-8")
    assert "NOTICE.md Pretendard 행에 SIL OFL 1.1 없음" in kv.notice_problems(vendor)


def test_font_license_text_lives_with_the_kit() -> None:
    assert kv.FONT_LICENSE.parent == ROOT / "tools/vendor"
    text = kv.FONT_LICENSE.read_text(encoding="utf-8")
    assert "SIL OPEN FONT LICENSE Version 1.1" in text
    assert "Pretendard" in text


def test_build_kit_ships_font_license_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """build_kit 이 원문을 묶음에 그대로 복사한다(외부 명령은 돌리지 않는다)."""
    monkeypatch.setattr(kv, "run", lambda *a, **k: "")
    vendor = tmp_path / "vendor"
    kv.build_kit(vendor)
    shipped = vendor / kv.FONT_LICENSE.name
    assert shipped.read_bytes() == kv.FONT_LICENSE.read_bytes()
    assert kv.notice_problems(vendor) == []


def test_ui_license_names_seller_by_trade_name() -> None:
    text = (ROOT / "ui/LICENSE.md").read_text(encoding="utf-8")
    assert "Copyright © 2026 샌드코프(Sandcorp)." in text
    assert "납품 계약 없이 이 패키지를 사용·복제·배포할 수 없다." in text
    assert "법인" not in text and "주식회사" not in text


# ── 계약 문구 본문 ─────────────────────────────────────────────────────────────


def test_contract_clauses_must_match_word_for_word(tmp_path: Path) -> None:
    template = (ROOT / "tools/vendor/LICENSE.md").read_text(encoding="utf-8")
    assert kv.contract_problems(template) == []
    assert sorted(kv.contract_clauses(template)) == list("①②③④⑤")
    old = "이 밖의 제한은 ③에 적은 것 말고는 두지 않는다."
    changed = template.replace(old, "이 밖의 제한은 따로 정한다.")
    assert kv.contract_problems(changed) == ["LICENSE.md ④ 조항이 계약 문구와 다름"]
    dropped = "\n\n".join(p for p in template.split("\n\n") if not p.startswith("⑤"))
    assert kv.contract_problems(dropped) == ["LICENSE.md 에 ⑤ 조항 없음"]
    assert kv.contract_problems("사용권") == [f"LICENSE.md 에 {m} 조항 없음" for m in "①②③④⑤"]

    vendor = _vendor(tmp_path)
    _write(vendor / "LICENSE.md", changed)
    kv.write_sums(vendor)
    assert "계약 문구 — LICENSE.md ④ 조항이 계약 문구와 다름" in kv.check(
        tmp_path, kv.Projects(None, None), kv.deny_patterns(None)
    )


@pytest.mark.parametrize(
    ("mark", "phrase"),
    [
        ("①", "그 안의 원래 부분은 샌드코프 키트로 본다"),  # L1
        ("③", "대금을 모두 지급한 때부터 영구적이고 철회할 수 없다"),  # L2
        (
            "③",
            "도급인이 자기 내부 업무에만 쓰는 소프트웨어"
            "(계열사를 포함한 제3자에게 제공·판매하는 것은 제외)",
        ),  # L3
        ("④", "또는 결과물이 아닌 소프트웨어의 구성요소로"),  # L3
        ("③", "도급인을 위한 일 밖에서 샌드코프 키트를 쓰거나 반출하지 않도록"),  # L4
        ("③", "합병·분할·영업양도로 이전하면"),  # L5
        ("④", "누구나 받을 수 있는 곳에 소스를 공개할 수 없다"),  # L6
        ("②", "도급인 업무에 고유하지 않은 범용 개선"),  # L7
        ("①", "다른 고객에게 제공하고 개량할 수 있으며"),  # L7
        ("⑤", "이 계약의 대금을 한도로 한다"),  # L8
    ],
)
def test_contract_clauses_carry_review_fixes(mark: str, phrase: str) -> None:
    clauses = kv.contract_clauses((ROOT / "tools/vendor/LICENSE.md").read_text(encoding="utf-8"))
    assert phrase in clauses[mark]


def test_contract_wording_names_seller_by_trade_name_only() -> None:
    """판매자는 상호로만 적고, 전면 면책 문구를 쓰지 않는다(약관규제법 제7조)."""
    for name in ("LICENSE.md", "NOTICE.md"):
        text = (ROOT / "tools/vendor" / name).read_text(encoding="utf-8")
        for word in ("법인", "주식회사", "어떠한 경우에도"):
            assert word not in text, (name, word)
    assert "고의 또는 중대한 과실이 없는 한" in (ROOT / "tools/vendor/LICENSE.md").read_text(
        encoding="utf-8"
    )


def test_contract_template_matches_design_section_9() -> None:
    """키트 저장소에서만: 묶음 문구가 설계 명세 §9 인용과 같다(명세는 묶음에 없다)."""
    design = ROOT / "docs" / ("design" + ".md")
    if not design.is_file():
        pytest.skip("설계 명세가 없는 소스 묶음")
    text = design.read_text(encoding="utf-8")
    section = text.split("\n## 9.", 1)[1].split("\n## 10.", 1)[0]
    template = (ROOT / "tools/vendor/LICENSE.md").read_text(encoding="utf-8")
    assert kv.contract_clauses(template) == kv.contract_clauses(section)


def test_slow_commands_leave_a_timing_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "steps.log"
    monkeypatch.setenv("KIT_VENDOR_TIMING_LOG", str(log))

    kv._timed(["uv", "lock"], 0.2)  # 0.5초 미만은 남기지 않는다
    kv._timed(["uv", "lock", "--quiet"], 12.34)

    assert capsys.readouterr().err == "[묶음 단계]  12.3초  uv lock --quiet\n"
    assert log.read_text(encoding="utf-8") == "[묶음 단계]  12.3초  uv lock --quiet\n"


# ── 묶음 만들기 캐시(#192): ui/dist 와 제3자 의존성 ───────────────────────────────


def test_build_kit_skips_the_ui_install_and_build_when_the_cached_dist_is_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commands: list[list[str]] = []

    def fake_run(cmd: Any, *args: Any, **kwargs: Any) -> str:
        commands.append(list(cmd))
        return ""

    monkeypatch.setattr(kv, "run", fake_run)
    dist = ROOT / "ui" / "dist"
    made = not dist.exists()
    dist.mkdir(exist_ok=True)
    stylesheet = dist / "styles.css"
    existed = stylesheet.exists()
    stylesheet.touch()
    try:
        monkeypatch.setenv(kv.UI_DIST_ENV, "reuse")
        kv.build_kit(tmp_path / "vendor")
        reused = [c[:2] for c in commands]

        commands.clear()
        monkeypatch.delenv(kv.UI_DIST_ENV)
        kv.build_kit(tmp_path / "other")
        rebuilt = [c[:2] for c in commands]
    finally:
        if not existed:
            stylesheet.unlink()
        if made:
            dist.rmdir()

    assert ["pnpm", "run"] not in reused and ["pnpm", "install"] not in reused
    assert ["npm", "pack"] in reused  # 묶는 일은 그대로
    assert ["pnpm", "run"] in rebuilt
    assert "캐시에서 받아" in capsys.readouterr().err


def _locks(tmp_path: Path, uv: str = "uv-lock", npm: str = "npm-lock") -> Any:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "uv.lock").write_text(uv, encoding="utf-8")
    web = tmp_path / "web"
    web.mkdir(exist_ok=True)
    (web / "package-lock.json").write_text(npm, encoding="utf-8")
    return kv.Projects(python=tmp_path, npm=web)


def test_deps_key_follows_both_locks_the_python_and_the_machine(tmp_path: Path) -> None:
    base = kv.deps_key(_locks(tmp_path), "3.12")

    assert kv.deps_key(_locks(tmp_path), "3.12") == base
    assert kv.deps_key(_locks(tmp_path, uv="바뀜"), "3.12") != base
    assert kv.deps_key(_locks(tmp_path, npm="바뀜"), "3.12") != base
    assert kv.deps_key(_locks(tmp_path), "3.13") != base


def test_add_deps_downloads_once_then_copies_the_cached_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects = _locks(tmp_path / "proj")
    cache = tmp_path / "cache"
    monkeypatch.setenv(kv.DEPS_CACHE_ENV, str(cache))
    downloads: list[str] = []

    def wheelhouse(vendor: Path, python_project: Path, python: str) -> None:
        downloads.append("wheel")
        made = kv._fresh(vendor / "wheelhouse")
        (made / "a-1.0-py3-none-any.whl").write_bytes(b"wheel")

    def npm_cache(vendor: Path, npm_project: Path, target: Any) -> None:
        downloads.append("npm")
        made = kv._fresh(vendor / "npm-cache")
        (made / "index").write_bytes(b"npm")

    monkeypatch.setattr(kv, "build_wheelhouse", wheelhouse)
    monkeypatch.setattr(kv, "build_npm_cache", npm_cache)

    first = tmp_path / "first"
    kv.add_deps(first, projects, python="3.12")
    second = tmp_path / "second"
    kv.add_deps(second, projects, python="3.12")
    assert downloads == ["wheel", "npm"]  # 두 번째는 받지 않았다
    assert (second / "vendor/wheelhouse/a-1.0-py3-none-any.whl").read_bytes() == b"wheel"
    assert (second / "vendor/npm-cache/index").read_bytes() == b"npm"

    # 잠금이 바뀌면 캐시는 쓰이지 않고 새로 받아 덮어쓴다.
    changed = _locks(tmp_path / "proj", uv="새 잠금")
    kv.add_deps(tmp_path / "third", changed, python="3.12")
    assert downloads == ["wheel", "npm", "wheel", "npm"]
    assert (cache / "key").read_text(encoding="utf-8").strip() == kv.deps_key(changed, "3.12")


def test_add_deps_without_a_cache_folder_downloads_every_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(kv.DEPS_CACHE_ENV, raising=False)
    downloads: list[str] = []
    monkeypatch.setattr(kv, "build_wheelhouse", lambda *a, **k: downloads.append("wheel"))
    monkeypatch.setattr(kv, "build_npm_cache", lambda *a, **k: downloads.append("npm"))
    projects = _locks(tmp_path / "proj")

    kv.add_deps(tmp_path / "a", projects, python="3.12")
    kv.add_deps(tmp_path / "b", projects, python="3.12")

    assert downloads == ["wheel", "npm", "wheel", "npm"]
