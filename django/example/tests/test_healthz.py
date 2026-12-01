from django.test import Client


# django_db 표시가 없으므로 DB 를 조회하면 이 시험은 실패한다(healthz 는 프로세스 상태만 본다).
def test_healthz_returns_200(client: Client) -> None:
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_healthz_rejects_post(client: Client) -> None:
    assert client.post("/healthz").status_code == 405
