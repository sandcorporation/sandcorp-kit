"""문서 PDF(spec/modules/documents.md) — 견적서·정산서를 번호를 매겨 PDF 로 발행한다.

이 패키지를 import 해도 WeasyPrint 는 적재되지 않는다. 렌더러는 별도 프로세스
(`render_child.py`)에서만 import 한다 — extras 없는 최소 설치에서도 키트가 적재된다.
"""
