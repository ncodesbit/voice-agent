from __future__ import annotations

import httpx


async def test_health(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_error_envelope_carries_the_request_id(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/bookings/NOPE42", headers={"X-Request-ID": "trace-abc.1"})

    assert response.headers["X-Request-ID"] == "trace-abc.1"
    assert response.json() == {
        "error": {
            "code": "booking_not_found",
            "message": "No booking with reference 'NOPE42'.",
            "request_id": "trace-abc.1",
        }
    }


async def test_malformed_inbound_request_id_is_replaced(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz", headers={"X-Request-ID": "bad id\nwith newline"})

    assert response.headers["X-Request-ID"] != "bad id\nwith newline"
    assert len(response.headers["X-Request-ID"]) == 32


async def test_unknown_route_uses_the_envelope(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/nowhere")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_reference_data(client: httpx.AsyncClient) -> None:
    services = (await client.get("/v1/services")).json()
    providers = (await client.get("/v1/providers")).json()
    clinic = (await client.get("/v1/clinic")).json()

    assert [(s["id"], s["duration_minutes"]) for s in services] == [
        ("cleaning", 30),
        ("checkup", 45),
        ("whitening", 60),
    ]
    assert {p["id"]: p["service_ids"] for p in providers}["hale"] == ["checkup", "whitening"]
    assert clinic["timezone"] == "America/Toronto"
    assert {h["weekday_name"] for h in clinic["opening_hours"]} == {
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
    }


async def test_openapi_documents_the_contract(client: httpx.AsyncClient) -> None:
    schema = (await client.get("/openapi.json")).json()

    assert "/v1/bookings/{booking_id}/reschedule" in schema["paths"]
    create = schema["paths"]["/v1/bookings"]["post"]
    assert {"201", "404", "409", "422"} <= set(create["responses"])
    assert any(p["name"] == "Idempotency-Key" for p in create["parameters"])
