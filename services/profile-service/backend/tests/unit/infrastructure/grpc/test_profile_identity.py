from __future__ import annotations

# pyright: reportArgumentType=false,reportAttributeAccessIssue=false
from dataclasses import dataclass
from typing import Any

import grpc
import pytest
from keycloak import KeycloakConnectionError, KeycloakGetError

from app.infrastructure.grpc.generated.profile_identity_pb2 import (
    ResolveBankUserRequest,
)
from app.infrastructure.grpc.profile_identity import ProfileIdentityServicer


class FakeOpenID:
    def __init__(self, claims_by_token: dict[str, dict[str, Any]] | None = None) -> None:
        self._claims_by_token = claims_by_token or {
            "valid-token": {
                "sub": "keycloak-user-1",
                "preferred_username": "accountant",
                "realm_access": {"roles": ["CLIENT_USER", "CLIENT_ACCOUNTANT"]},
            }
        }

    async def a_decode_token(self, token: str) -> dict[str, Any]:
        if token == "kc-down-token":
            raise KeycloakConnectionError("Keycloak unreachable")
        if token not in self._claims_by_token:
            raise ValueError("invalid token")
        return self._claims_by_token[token]


class FakeKeycloakAdmin:
    def __init__(self, users_by_id: dict[str, dict[str, Any]] | None = None) -> None:
        self._users_by_id = users_by_id or {
            "keycloak-user-1": {
                "enabled": True,
                "username": "accountant",
                "attributes": {
                    "phone": ["+375291112233"],
                    "bank_client_id": ["2000000020"],
                    "bank_user_id": ["30700047"],
                    "position_id": ["1100000025"],
                    "sign_limit": ["5000.00"],
                    "signature_level": ["FIRST"],
                },
            }
        }

    async def a_get_user(self, user_id: str) -> dict[str, Any]:
        if user_id not in self._users_by_id:
            raise KeycloakGetError("not found")
        return self._users_by_id[user_id]


@dataclass
class RpcAbort(Exception):
    status: grpc.StatusCode
    details: str


class FakeContext:
    def __init__(self, authorization: str | None) -> None:
        self.authorization = authorization

    def invocation_metadata(self) -> list[Any]:
        if self.authorization is None:
            return []
        return [
            type(
                "Metadata", (), {"key": "authorization", "value": self.authorization}
            )(),
            type("Metadata", (), {"key": "x-request-id", "value": "req-123"})(),
        ]

    async def abort(self, status: grpc.StatusCode, details: str) -> None:
        raise RpcAbort(status, details)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resolve_bank_user_uses_keycloak_identity_and_bank_attributes() -> None:
    servicer = ProfileIdentityServicer(FakeOpenID(), FakeKeycloakAdmin())

    result = await servicer.ResolveBankUser(
        ResolveBankUserRequest(),
        FakeContext("Bearer valid-token"),
    )

    assert result.user_id == "keycloak-user-1"
    assert result.bank_client_id == 2000000020
    assert result.bank_user_id == 30700047
    assert result.position_id == 1100000025
    assert result.roles == ["CLIENT_USER", "CLIENT_ACCOUNTANT"]
    assert result.sign_limit == "5000.00"
    assert result.can_sign is True
    assert result.phone == "+375291112233"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resolve_bank_user_rejects_signer_without_phone() -> None:
    admin = FakeKeycloakAdmin(
        {
            "keycloak-user-1": {
                "enabled": True,
                "username": "accountant",
                "attributes": {
                    "bank_client_id": ["2000000020"],
                    "bank_user_id": ["30700047"],
                    "position_id": ["1100000025"],
                    "sign_limit": ["5000.00"],
                    "signature_level": ["FIRST"],
                },
            }
        }
    )
    servicer = ProfileIdentityServicer(FakeOpenID(), admin)

    with pytest.raises(RpcAbort) as error:
        await servicer.ResolveBankUser(
            ResolveBankUserRequest(),
            FakeContext("Bearer valid-token"),
        )

    assert error.value.status == grpc.StatusCode.PERMISSION_DENIED
    assert "phone" in error.value.details


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("auth_header", [None, "Bearer ", "Bearer   ", "Basic abc"])
async def test_resolve_bank_user_rejects_missing_or_malformed_bearer_token(
    auth_header: str | None,
) -> None:
    servicer = ProfileIdentityServicer(FakeOpenID(), FakeKeycloakAdmin())

    with pytest.raises(RpcAbort) as error:
        await servicer.ResolveBankUser(ResolveBankUserRequest(), FakeContext(auth_header))

    assert error.value.status == grpc.StatusCode.UNAUTHENTICATED


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resolve_bank_user_rejects_invalid_access_token() -> None:
    servicer = ProfileIdentityServicer(FakeOpenID(), FakeKeycloakAdmin())

    with pytest.raises(RpcAbort) as error:
        await servicer.ResolveBankUser(
            ResolveBankUserRequest(),
            FakeContext("Bearer invalid-token"),
        )

    assert error.value.status == grpc.StatusCode.UNAUTHENTICATED


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resolve_bank_user_returns_unavailable_on_keycloak_connection_error() -> None:
    servicer = ProfileIdentityServicer(FakeOpenID(), FakeKeycloakAdmin())

    with pytest.raises(RpcAbort) as error:
        await servicer.ResolveBankUser(
            ResolveBankUserRequest(),
            FakeContext("Bearer kc-down-token"),
        )

    assert error.value.status == grpc.StatusCode.UNAVAILABLE


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resolve_bank_user_allows_bank_admin_without_bank_client_id() -> None:
    openid = FakeOpenID(
        {
            "bank-admin-token": {
                "sub": "bank-admin-1",
                "preferred_username": "bank_admin",
                "realm_access": {"roles": ["BANK_ADMIN", "admin"]},
            }
        }
    )
    admin = FakeKeycloakAdmin(
        {
            "bank-admin-1": {
                "enabled": True,
                "username": "bank_admin",
                "attributes": {},
            }
        }
    )
    servicer = ProfileIdentityServicer(openid, admin)

    result = await servicer.ResolveBankUser(
        ResolveBankUserRequest(),
        FakeContext("Bearer bank-admin-token"),
    )

    assert result.user_id == "bank-admin-1"
    assert result.bank_client_id == 0
    assert result.can_sign is False
    assert result.roles == ["BANK_ADMIN", "admin"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resolve_bank_user_allows_client_user_without_sign_limit() -> None:
    openid = FakeOpenID(
        {
            "viewer-token": {
                "sub": "viewer-1",
                "preferred_username": "viewer",
                "realm_access": {"roles": ["CLIENT_USER"]},
            }
        }
    )
    admin = FakeKeycloakAdmin(
        {
            "viewer-1": {
                "enabled": True,
                "username": "viewer",
                "attributes": {"bank_client_id": ["2000000020"]},
            }
        }
    )
    servicer = ProfileIdentityServicer(openid, admin)

    result = await servicer.ResolveBankUser(
        ResolveBankUserRequest(),
        FakeContext("Bearer viewer-token"),
    )

    assert result.bank_client_id == 2000000020
    assert result.can_sign is False
    assert result.sign_limit == ""


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resolve_bank_user_rejects_disabled_user() -> None:
    admin = FakeKeycloakAdmin(
        {
            "keycloak-user-1": {
                "enabled": False,
                "username": "accountant",
                "attributes": {"bank_client_id": ["2000000020"]},
            }
        }
    )
    servicer = ProfileIdentityServicer(FakeOpenID(), admin)

    with pytest.raises(RpcAbort) as error:
        await servicer.ResolveBankUser(
            ResolveBankUserRequest(),
            FakeContext("Bearer valid-token"),
        )

    assert error.value.status == grpc.StatusCode.PERMISSION_DENIED


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "attributes",
    [
        {},
        {"phone": ["+375291112233"], "bank_client_id": ["0"], "bank_user_id": ["1"], "position_id": ["1"], "sign_limit": ["100"]},
        {"phone": ["+375291112233"], "bank_client_id": ["2000000020"], "position_id": ["1"], "sign_limit": ["100"]},
        {"phone": ["+375291112233"], "bank_client_id": ["2000000020"], "bank_user_id": ["1"], "sign_limit": ["100"]},
        {"phone": ["+375291112233"], "bank_client_id": ["2000000020"], "bank_user_id": ["1"], "position_id": ["1"]},
        {"phone": ["+375291112233"], "bank_client_id": ["2000000020"], "bank_user_id": ["1"], "position_id": ["1"], "sign_limit": ["0"]},
        {"phone": ["+375291112233"], "bank_client_id": ["2000000020"], "bank_user_id": ["1"], "position_id": ["1"], "sign_limit": ["-10"]},
        {"phone": ["+375291112233"], "bank_client_id": ["2000000020"], "bank_user_id": ["1"], "position_id": ["1"], "sign_limit": ["NaN"]},
    ],
)
async def test_resolve_bank_user_rejects_invalid_signer_attributes(
    attributes: dict[str, list[str]],
) -> None:
    admin = FakeKeycloakAdmin(
        {
            "keycloak-user-1": {
                "enabled": True,
                "username": "accountant",
                "attributes": attributes,
            }
        }
    )
    servicer = ProfileIdentityServicer(FakeOpenID(), admin)

    with pytest.raises(RpcAbort) as error:
        await servicer.ResolveBankUser(
            ResolveBankUserRequest(),
            FakeContext("Bearer valid-token"),
        )

    assert error.value.status == grpc.StatusCode.PERMISSION_DENIED


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resolve_bank_user_rejects_missing_keycloak_user() -> None:
    servicer = ProfileIdentityServicer(FakeOpenID(), FakeKeycloakAdmin({"other": {}}))

    with pytest.raises(RpcAbort) as error:
        await servicer.ResolveBankUser(
            ResolveBankUserRequest(),
            FakeContext("Bearer valid-token"),
        )

    assert error.value.status == grpc.StatusCode.UNAUTHENTICATED
