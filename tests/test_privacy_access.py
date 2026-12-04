import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


USERNAME = "demo-operator"
PASSWORD = "example-test-password-123456789"
PROXY = ("192.0.2.10", 23456)
ORIGIN = "https://review.example"


@pytest.fixture
def shared_environment(monkeypatch):
    for key, value in {
        "PACS_SHARED_MODE": "true",
        "PACS_SHARED_ORIGIN": ORIGIN,
        "PACS_SHARED_USER": USERNAME,
        "PACS_SHARED_PASSWORD": PASSWORD,
        "PACS_TRUSTED_PROXY_IPS": PROXY[0],
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("PACS_SHARED_PASSWORD_FILE", raising=False)


def access_app():
    from backend.app.access import DeploymentAccessMiddleware, load_shared_access

    app = FastAPI()
    app.add_middleware(DeploymentAccessMiddleware, shared=load_shared_access())

    @app.api_route("/preview", methods=["GET", "POST"])
    def preview():
        return {"preview": True}

    return app


def test_local_access_is_loopback_and_same_origin(monkeypatch):
    monkeypatch.delenv("PACS_SHARED_MODE", raising=False)
    app = access_app()
    client = TestClient(app, base_url="http://127.0.0.1:3890")

    response = client.post("/preview", headers={"Origin": "http://127.0.0.1:3890"})
    assert response.json() == {"preview": True}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "same-origin"
    foreign_origin = client.get("/preview", headers={"Origin": "https://other.example"})
    assert foreign_origin.status_code == 403
    assert "access-control-allow-origin" not in foreign_origin.headers
    assert client.get("/preview", headers={"Host": "attacker.example"}).status_code == 400
    assert client.post("/preview", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert TestClient(app, base_url="http://[::1]:3890").get("/preview").status_code == 200


@pytest.mark.parametrize(
    "key,value",
    [
        ("PACS_SHARED_MODE", "treu"),
        ("PACS_SHARED_ORIGIN", "http://review.example"),
        ("PACS_SHARED_ORIGIN", "https://review.example/app"),
        ("PACS_SHARED_USER", ""),
        ("PACS_SHARED_PASSWORD", "short"),
        ("PACS_TRUSTED_PROXY_IPS", ""),
        ("PACS_TRUSTED_PROXY_IPS", "0.0.0.0/0"),
    ],
)
def test_bad_shared_configuration_fails_closed(shared_environment, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match=key):
        access_app()


def test_shared_access_requires_proxy_tls_and_authentication(shared_environment):
    app = access_app()
    client = TestClient(app, base_url="http://review.example", client=PROXY)

    for path in ("/preview", "/openapi.json", "/docs", "/made-up"):
        response = client.get(path, headers={"X-Forwarded-Proto": "https"})
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Basic ")
        assert response.headers["cache-control"] == "no-store"

    headers = {"X-Forwarded-Proto": "https"}
    assert client.get("/preview", headers=headers, auth=(USERNAME, PASSWORD)).status_code == 200
    assert client.get("/preview", headers=headers, auth=(USERNAME, "incorrect")).status_code == 401
    assert client.get("/preview", auth=(USERNAME, PASSWORD)).status_code == 403
    assert client.get("/preview", headers={**headers, "Host": "other.example"}).status_code == 400
    assert client.get("/preview", headers={"X-Forwarded-Proto": "https, http"}).status_code == 403

    direct = TestClient(app, base_url="https://review.example", client=("198.51.100.1", 23456))
    denied = direct.get(
        "/preview", auth=(USERNAME, PASSWORD),
        headers={**headers, "X-Forwarded-For": PROXY[0]},
    )
    assert denied.status_code == 403
    assert "www-authenticate" not in denied.headers


def test_shared_browser_writes_are_same_origin(shared_environment):
    client = TestClient(access_app(), base_url="http://review.example", client=PROXY)

    for origin in ("null", "http://review.example", "https://other.example", "https://review.example:8443"):
        blocked = client.post(
            "/preview", auth=(USERNAME, PASSWORD),
            headers={"X-Forwarded-Proto": "https", "Origin": origin},
        )
        assert blocked.status_code == 403
    allowed = client.post(
        "/preview", auth=(USERNAME, PASSWORD),
        headers={"X-Forwarded-Proto": "https", "Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"},
    )
    assert allowed.status_code == 200


def test_shared_password_file_and_loopback_probe(shared_environment, monkeypatch, tmp_path):
    password_file = tmp_path / "demo-secret"
    password_file.write_text(PASSWORD + "\n", encoding="utf-8")
    monkeypatch.delenv("PACS_SHARED_PASSWORD")
    monkeypatch.setenv("PACS_SHARED_PASSWORD_FILE", str(password_file))
    app = access_app()
    client = TestClient(app, base_url="http://review.example", client=PROXY)
    assert client.get("/preview", auth=(USERNAME, PASSWORD), headers={"X-Forwarded-Proto": "https"}).status_code == 200
    assert client.get("/health/live", headers={"X-Forwarded-Proto": "https"}).status_code == 401
    assert client.get("/health/live", headers={"Host": "127.0.0.1"}).status_code == 400
    probe = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 12345))
    assert probe.get("/health/live").status_code == 204
    assert probe.get("/preview").status_code == 400


def test_low_confidence_log_uses_numbers_without_raw_ocr(caplog):
    from backend.app.ocr.rules import should_mask_text

    marker = "SYNTHETIC PRIVATE OCR MARKER"
    with caplog.at_level(logging.DEBUG, logger="backend.app.ocr.rules"):
        assert should_mask_text(marker, 0.1, {}, {}) == (False, None)
    assert "low confidence" in caplog.text
    assert marker not in caplog.text
