# 고객 저장소 루트를 문맥으로 빌드한다: docker compose -f ops/django/compose.yml build
# 키트는 vendor/ 의 휠로만 깐다(vendor/wheelhouse 가 있으면 인터넷 없이 — 폐쇄망).
# 앱은 pyproject.toml 의 dependency group `ops`(gunicorn·psycopg)를 쓴다.

ARG PYTHON_IMAGE=python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

FROM ${PYTHON_IMAGE} AS build
ARG UV_VERSION=0.12.9
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
RUN pip install --no-cache-dir "uv==${UV_VERSION}"
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY vendor ./vendor
RUN uv export --frozen --format requirements-txt --no-emit-project --no-dev --group ops -q -o /tmp/requirements.txt \
    && uv venv -q /opt/venv \
    && if [ -d vendor/wheelhouse ]; then \
         uv pip sync --python /opt/venv/bin/python --offline --no-index \
           --find-links vendor/wheelhouse /tmp/requirements.txt; \
       else \
         uv pip sync --python /opt/venv/bin/python /tmp/requirements.txt; \
       fi

FROM ${PYTHON_IMAGE}
# 문서 PDF(WeasyPrint)가 쓰는 글꼴·라이브러리. libharfbuzz-subset0 이 있으면 글꼴 부분집합을 HarfBuzz 로
# 만든다(없으면 fontTools — 렌더링 한 번 약 0.5초가 더 든다). 비루트 사용자로 돈다.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 \
       fonts-nanum \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --create-home kit \
    && mkdir -p /data/storage /data/ledger /state \
    && chown -R kit /data /state
COPY --from=build /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    DJANGO_SETTINGS_MODULE=config.settings
WORKDIR /app
COPY --chown=kit . /app
RUN rm -rf /app/vendor/wheelhouse
USER kit
EXPOSE 8000
# 기동 검사가 켜진 진입점(`sandcorp_kit.core.wsgi`)을 settings 가 가리키는 `config.wsgi` 가 부른다.
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "3", "--access-logfile", "-", "config.wsgi:application"]
