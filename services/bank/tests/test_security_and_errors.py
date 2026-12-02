from __future__ import annotations

import json

import grpc
import psycopg
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.api import create_app
from app.errors import BankError
from app.profile_grpc.models import BankUser
from app.store import BankStore

REQUEST_ID = "7bc0d13f-4911-4aeb-894e-83c258c628c1"
CLIENT_ID = 2000000020


class _FakeProfileClient:
    def __init__(self, *, ready_flag: bool = True, fail_with: Exception | None = None) -> None:
        self._ready_flag = ready_flag
        self._fail_with = fail_with

    async def resolve_user(self, access_token: str, request_id: str) -> BankUser:
        del request_id
        if self._fail_with is not None:
            raise self._fail_with
        if access_token == "admin-token":
            return BankUser(
                user_id="admin-sub",
                username="bank-admin",
                bank_client_id=0,
                bank_user_id=0,
                position_id=0,
                roles=frozenset({"BANK_ADMIN"}),
                sign_limit="",
                signature_level="",
                can_sign=False,
            )
        if access_token == "user-token":
            return BankUser(
                user_id="user-sub",
                username="demo-user",
                bank_client_id=CLIENT_ID,
                bank_user_id=30700047,
                position_id=1100000025,
                roles=frozenset({"CLIENT_ACCOUNTANT"}),
                sign_limit="5000.00",
                signature_level="FIRST",
                can_sign=True,
                phone="+375291112233",
            )
        raise BankError(401, "INVALID_ACCESS_TOKEN", "Invalid token")

    async def ready(self, timeout_seconds: float = 1.0) -> bool:
        del timeout_seconds
        return self._ready_flag

    async def close(self) -> None:
        return None


def test_slowapi_rate_limit_returns_429_json_and_headers(bank_store: BankStore) -> None:
    store = bank_store
    app = create_app(store, _FakeProfileClient(), rate_limit="2/minute")
    try:
        with TestClient(app) as test_client:
            h = {"X-Request-ID": REQUEST_ID, "Authorization": "Bearer user-token"}
            r1 = test_client.get(f"/api/v1/clients/{CLIENT_ID}", headers=h)
            r2 = test_client.get(f"/api/v1/clients/{CLIENT_ID}", headers=h)
            r3 = test_client.get(f"/api/v1/clients/{CLIENT_ID}", headers=h)

        assert r1.status_code == 200
        assert "X-RateLimit-Limit" in r1.headers
        assert r2.status_code == 200
        assert r3.status_code == 429
        assert r3.json()["code"] == "RATE_LIMIT_EXCEEDED"
        assert r3.json()["requestId"] == REQUEST_ID
        assert r3.headers["X-Request-ID"] == REQUEST_ID
    finally:
        store.close()


def test_readiness_returns_503_when_profile_grpc_unavailable(bank_store: BankStore) -> None:
    store = bank_store
    app = create_app(store, _FakeProfileClient(ready_flag=False))
    try:
        with TestClient(app) as test_client:
            res = test_client.get("/health/ready", headers={"Authorization": "Bearer user-token"})
        assert res.status_code == 503
        assert res.json()["code"] == "PROFILE_SERVICE_UNAVAILABLE"
    finally:
        store.close()


def test_custom_exception_handlers_cover_all_error_types_without_leaking_secrets(
    bank_store: BankStore,
) -> None:
    store = bank_store
    app: FastAPI = create_app(store, _FakeProfileClient())

    class _DummyModel(BaseModel):
        count: int

    @app.get("/_test/database")
    def _raise_database() -> None:
        raise psycopg.OperationalError("secret_table_sql_leak")

    @app.get("/_test/json")
    def _raise_json() -> None:
        json.loads("{bad json")

    @app.get("/_test/value")
    def _raise_value() -> None:
        raise ValueError("secret-token-value")

    @app.get("/_test/pydantic")
    def _raise_pydantic() -> None:
        _DummyModel(count="not-an-int")  # type: ignore[arg-type]

    @app.get("/_test/grpc")
    def _raise_grpc() -> None:
        raise grpc.RpcError("secret grpc detail")

    @app.get("/_test/unexpected")
    def _raise_unexpected() -> None:
        raise RuntimeError("super_secret_password_12345")

    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            r_sql = test_client.get("/_test/database")
            assert r_sql.status_code == 503
            assert r_sql.json()["code"] == "DATABASE_ERROR"
            assert "secret_table_sql_leak" not in r_sql.text

            r_json = test_client.get("/_test/json")
            assert r_json.status_code == 400
            assert r_json.json()["code"] == "INVALID_JSON"

            r_val = test_client.get("/_test/value")
            assert r_val.status_code == 400
            assert r_val.json()["code"] == "INVALID_VALUE"
            assert "secret-token-value" not in r_val.text

            r_pyd = test_client.get("/_test/pydantic")
            assert r_pyd.status_code == 422
            assert r_pyd.json()["code"] == "INVALID_REQUEST"

            r_grpc = test_client.get("/_test/grpc")
            assert r_grpc.status_code == 502
            assert r_grpc.json()["code"] == "PROFILE_SERVICE_ERROR"
            assert "secret grpc detail" not in r_grpc.text

            r_unexp = test_client.get("/_test/unexpected")
            assert r_unexp.status_code == 500
            assert r_unexp.json()["code"] == "INTERNAL_ERROR"
            assert "super_secret_password_12345" not in r_unexp.text
            assert "Traceback" not in r_unexp.text

            r_404 = test_client.get("/_test/missing-route")
            assert r_404.status_code == 404
            assert r_404.json()["code"] == "HTTP_404"
    finally:
        store.close()
