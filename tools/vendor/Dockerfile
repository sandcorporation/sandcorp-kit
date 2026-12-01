# 납품 묶음 시험 기계: 깨끗한 Ubuntu 24.04 + Python 3.12 + Node + Playwright 브라우저 + uv.
# 도구만 든다 — 키트·의존성은 시험 때 고객 저장소(vendor/·잠금 파일)에서 온다.
FROM mcr.microsoft.com/playwright:v1.65.0-noble
COPY --from=ghcr.io/astral-sh/uv:0.12.9 /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=python3 \
    UV_CACHE_DIR=/tmp/uv-cache \
    NEXT_TELEMETRY_DISABLED=1 \
    CI=1
