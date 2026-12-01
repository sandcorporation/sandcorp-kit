from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_safe


@require_safe
def healthz(request: HttpRequest) -> JsonResponse:
    """프로세스가 요청을 받는지만 알린다. DB 등 바깥 상태는 보지 않는다."""
    return JsonResponse({"status": "ok"})
