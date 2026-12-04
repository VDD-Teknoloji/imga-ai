import threading
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from imga_api.routes import public_trial_trendyol as trial
from imga_api.services import trendyol_connector as connector
from imga_api.services.source_record import SourceRecord
from imga_api.services.trendyol_connector import TrendyolError, TrendyolResult

PATH = "/public/trial/trendyol/fetch"
HEADERS = {"Authorization": "Bearer local-fixture-token"}
BODY = {"seller_id": "12345", "api_key": "dummy-test-key", "api_secret": "dummy-test-secret"}


@pytest.fixture
def demo() -> Iterator[TestClient]:
    app = FastAPI()
    app.state.settings = SimpleNamespace(imga_api_trial_key="local-fixture-token")
    app.include_router(trial.router)
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong-test-token"}])
def test_bearer_blocks_fetch(
    demo: TestClient,
    headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetch = AsyncMock()
    monkeypatch.setattr(trial, "fetch_trendyol", fetch)
    assert demo.post(PATH, json=BODY, headers=headers).status_code == 401
    fetch.assert_not_awaited()


def test_fetch_contract(demo: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    product = "Kupa"
    timestamp = datetime(2026, 12, 1, tzinfo=UTC)
    record = SourceRecord("questions", "q:1", "Mavi mi?", timestamp, "Trendyol Soru", product)
    fetch = AsyncMock(return_value=TrendyolResult([record], truncated=True))
    monkeypatch.setattr(trial, "fetch_trendyol", fetch)
    response = demo.post(PATH, json=BODY, headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == {
        "texts": ["Mavi mi?"],
        "details": [
            {
                "text": "Mavi mi?",
                "kind": "questions",
                "product": product,
                "date": "2026-12-01T00:00:00Z",
                "url": None,
            }
        ],
        "counts": {"questions": 1, "claims": 0},
        "truncated": True,
    }
    assert fetch.await_args is not None
    assert fetch.await_args.args[1:] == (["questions", "claims"], 30)
    assert fetch.await_args.kwargs == {"max_items": 100}


@pytest.mark.parametrize(
    "payload",
    [
        {"api_secret": BODY["api_secret"], "api_key": BODY["api_key"]},
        {**BODY, "api_secret": {"value": BODY["api_secret"]}},
        {**BODY, "max_items": 101},
        {**BODY, "lookback_days": 91},
        {**BODY, "kinds": []},
    ],
)
def test_invalid_body_never_echoes_secrets(
    demo: TestClient,
    payload: dict[str, object],
    caplog: pytest.LogCaptureFixture,
) -> None:
    response = demo.post(PATH, json=payload, headers=HEADERS)
    assert response.status_code == 422
    assert response.json() == {"code": "invalid_request"}
    for name in ("api_key", "api_secret"):
        assert BODY[name] not in response.text + caplog.text


def test_provider_error_contains_only_code(
    demo: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        trial, "fetch_trendyol", AsyncMock(side_effect=TrendyolError("trendyol_auth_failed"))
    )
    response = demo.post(PATH, json=BODY, headers=HEADERS)
    assert response.status_code == 422
    assert response.json() == {"code": "trendyol_auth_failed"}
    assert BODY["api_secret"] not in caplog.text and BODY["api_key"] not in caplog.text


def test_demo_shares_capacity_with_connection_probe(
    demo: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connector, "_INTERACTIVE_SLOTS", threading.BoundedSemaphore(1))
    fetch = AsyncMock()
    monkeypatch.setattr(trial, "fetch_trendyol", fetch)
    with connector.interactive_slot():
        response = demo.post(PATH, json=BODY, headers=HEADERS)
    assert response.status_code == 422 and response.json() == {"code": "trendyol_rate_limited"}
    fetch.assert_not_called()


def test_demo_deduplicates_and_redacts_provider_fields(
    demo: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connector, "_pace", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        ids = [1] if page == 0 else [1, 2]
        items = [
            {
                "id": i,
                "customerId": 9876,
                "userName": "ornek_user",
                "text": f"9876 ornek_user için model {i}",
                "productName": "Kupa 9876",
            }
            for i in ids
        ]
        return httpx.Response(200, json={"content": items, "totalPages": 2})

    async def fetch(
        creds: connector.TrendyolCredentials,
        kinds: Sequence[str],
        days: int,
        *,
        max_items: int,
    ) -> TrendyolResult:
        return await connector.fetch_trendyol(
            creds, kinds, days, max_items=max_items, transport=httpx.MockTransport(handler)
        )

    monkeypatch.setattr(trial, "fetch_trendyol", fetch)
    response = demo.post(
        PATH,
        json={**BODY, "kinds": ["questions"], "lookback_days": 1, "max_items": 2},
        headers=HEADERS,
    )
    assert response.status_code == 200
    assert response.json()["counts"] == {"questions": 2, "claims": 0}
    assert response.json()["truncated"] is False
    assert len(set(response.json()["texts"])) == 2
    assert "9876" not in response.text and "ornek_user" not in response.text
