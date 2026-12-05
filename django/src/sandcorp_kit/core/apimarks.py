"""ninja 길의 표지. ninja 를 import 하지 않아 시스템 점검(`core.checks`)이 함께 읽는다."""

# `install(api)` 를 받은 `NinjaAPI` 에 붙는 속성.
KIT_INSTALLED = "kit_installed"
# 키트 길의 URL 콜백에 붙는 속성 — 값은 그 길의 `KitPathView`.
KIT_PATH_VIEW = "kit_path_view"
# 키트 길로 들어온 요청에 붙는 속성. 오류 처리기가 앱 길을 건드리지 않게 본다.
KIT_REQUEST = "kit_route"
