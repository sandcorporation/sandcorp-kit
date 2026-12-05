"""`kit_reverse` — API 네임스페이스 아래에 붙은 `kit-*` URL 이름 되짚기. ninja 를 쓰지 않는다.

규약은 spec/modules/core.md 「HTTP(django-ninja)」의 URL 되짚기.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from django.urls import NoReverseMatch, URLResolver, get_resolver, get_urlconf, reverse

from sandcorp_kit.core.conf import kit_settings


def kit_reverse(
    name: str,
    args: Sequence[object] | None = None,
    kwargs: Mapping[str, object] | None = None,
    request: HttpRequest | None = None,
    namespace: str | None = None,
) -> str:
    """`reverse` 와 같되 네임스페이스를 고른다. 위에서부터:

    1. `namespace`. 2. 요청이 지난 네임스페이스(이름이 거기 있을 때).
    3. `SANDCORP_KIT["URL_NAMESPACE"]`(중첩이면 `outer:api-1.0.0`).
    4. 이름이 있는 네임스페이스가 하나뿐이면 그것.

    1·3 의 네임스페이스에 이름이 없으면 `NoReverseMatch`. 후보가 여럿이면 `ImproperlyConfigured`.
    """
    if namespace is None:
        namespace = _pick(name, request)
    full = f"{namespace}:{name}" if namespace else name
    return reverse(full, args=args, kwargs=None if kwargs is None else dict(kwargs))


def kit_namespaces(name: str) -> list[str]:
    """URL 이름 `name` 이 있는 네임스페이스들(뿌리는 빈 문자열)."""
    return sorted({ns for ns, found in _walk(get_resolver(get_urlconf()), "") if found == name})


def _pick(name: str, request: HttpRequest | None) -> str:
    found = kit_namespaces(name)
    match = None if request is None else request.resolver_match
    if match is not None and match.namespace in found:
        return match.namespace
    configured = kit_settings().get("URL_NAMESPACE")
    if configured is not None:
        return str(configured)
    if not found:
        raise NoReverseMatch(f"URL 이름 {name!r} 이 어느 네임스페이스에도 없다")
    if len(found) > 1:
        raise ImproperlyConfigured(
            f"URL 이름 {name!r} 이 여러 네임스페이스에 있다 {found} — "
            "SANDCORP_KIT['URL_NAMESPACE'] 로 고른다"
        )
    return found[0]


def _walk(resolver: URLResolver, namespace: str) -> Iterator[tuple[str, str]]:
    for pattern in resolver.url_patterns:
        if isinstance(pattern, URLResolver):
            inner = pattern.namespace
            joined = f"{namespace}:{inner}" if namespace and inner else inner or namespace
            yield from _walk(pattern, joined)
        elif pattern.name:
            yield namespace, pattern.name
