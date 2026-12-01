"""가져오기 오류 좌표 벡터 파일(`spec/vectors/sheets/import/*.xlsx`)을 다시 만든다.

    cd django && uv run python ../tools/make_sheet_vectors.py

파일은 커밋한다(다른 언어 구현도 같은 바이트를 읽는다). 기대 오류는 `import-files.json`.
"""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook

OUT = Path(__file__).resolve().parent.parent / "spec" / "vectors" / "sheets" / "import"
HEADERS = ["이름", "연락처", "상태", "수강료", "시작일", "등록", "이메일"]
FORMULA = object()  # 수식 칸 표시
TEXT_FORMULA = "=1+1"  # 문자열 칸(수식 아님)

ROWS: list[list[object]] = [
    ["가상 학생 1", "01000001234", "신청", "1,000원", 46086, "예", "student1@example.com"],
    [None, "abc", "확정", 2000, "2026-03-05", "아니오", None],
    ["가상 학생 3", "010-0000-0003", "보류", FORMULA, None, None, None],
    [TEXT_FORMULA, "010-0000-1234", None, None, None, None, None],
    ["가상 학생 5", "010-0000-0005", None, None, "2026-13-01", "몰라", "nope"],
    [None, None, None, None, None, None, None],
    ["@SUM(A1)", "02-1234-5678", "requested", 0, None, True, None],
]


def errors_file(path: Path) -> None:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "수강생"
    sheet.append(HEADERS)
    for values in ROWS:
        sheet.append([None if v is FORMULA else v for v in values])
        row = sheet.max_row
        for index, value in enumerate(values, start=1):
            cell = sheet.cell(row=row, column=index)
            if value is FORMULA:
                cell.value = "=1+1"  # 수식 칸(data_type f)
            elif isinstance(value, str) and value.startswith(("=", "@")):
                cell.data_type = "s"  # 글자 칸 — 수식이 아니다
    book.save(path)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    errors_file(OUT / "errors.xlsx")
