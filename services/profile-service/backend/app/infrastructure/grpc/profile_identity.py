from __future__ import annotations

# pyright: reportAttributeAccessIssue=false
from decimal import Decimal, InvalidOperation
from typing import Any

from jwcrypto.common import JWException
from jwcrypto.jwt import JWTExpired
from keycloak import (
    KeycloakAdmin,
    KeycloakAuthenticationError,
    KeycloakConnectionError,
    KeycloakError,
    KeycloakGetError,
    KeycloakInvalidTokenError,
    KeycloakOpenID,
)
from loguru import logger
from pydantic import ValidationError

import grpc
from app.common.configs.application import application_config
from app.common.configs.keycloak import keycloak_config
from app.infrastructure.grpc.generated import (
    profile_identity_pb2,
    profile_identity_pb2_grpc,
)
from app.infrastructure.security.dtos import TokenInfoDTO


def _attribute(attributes: dict[str, Any], key: str) -> str | None:
    value = attributes.get(key)
    if isinstance(value, list):
        value = value[0] if value else None
    if value is None:
        return None
    return str(value)


def _integer_attribute(attributes: dict[str, Any], key: str) -> int | None:
    value = _attribute(attributes, key)
    if value is None or value == "":
        return None
    try:
        return int(value)
    except ValueError:
        return None


class ProfileIdentityServicer(profile_identity_pb2_grpc.ProfileIdentityServicer):
    """Validates Keycloak access tokens and resolves bank scope from Keycloak attributes."""

    def __init__(
        self,
        keycloak_openid: KeycloakOpenID,
        keycloak_admin: KeycloakAdmin,
    ) -> None:
        self._keycloak_openid = keycloak_openid
        self._keycloak_admin = keycloak_admin

    async def ResolveBankUser(
        self,
        request: profile_identity_pb2.ResolveBankUserRequest,
        context: grpc.aio.ServicerContext,
    ) -> profile_identity_pb2.BankUserContext:
        del request
        invocation_metadata = context.invocation_metadata() or ()
        metadata = {
            item.key.lower(): item.value
            for item in invocation_metadata
            if isinstance(item.value, str)
        }
        request_id = metadata.get("x-request-id", "unknown")
        authorization = metadata.get("authorization", "")
        scheme, separator, access_token = authorization.partition(" ")
        access_token = access_token.strip()
        if not separator or scheme.lower() != "bearer" or not access_token:
            logger.warning("gRPC ResolveBankUser rejected missing bearer token | request_id={}", request_id)
            await context.abort(
                grpc.StatusCode.UNAUTHENTICATED,
                "Bearer access token is required",
            )

        try:
            claims = await self._keycloak_openid.a_decode_token(access_token)
            token = TokenInfoDTO.model_validate(claims)
        except (
            JWTExpired,
            KeycloakInvalidTokenError,
            JWException,
            ValueError,
            ValidationError,
        ):
            logger.warning("gRPC ResolveBankUser rejected invalid/expired token | request_id={}", request_id)
            await context.abort(
                grpc.StatusCode.UNAUTHENTICATED,
                "Access token is invalid or expired",
            )
        except (KeycloakAuthenticationError, KeycloakConnectionError, KeycloakError):
            logger.exception("Keycloak token validation failed | request_id={}", request_id)
            await context.abort(
                grpc.StatusCode.UNAVAILABLE,
                "Identity provider is unavailable",
            )

        try:
            user = await self._keycloak_admin.a_get_user(token.sub)
        except KeycloakGetError:
            logger.warning(
                "gRPC ResolveBankUser user not found | request_id={} | sub={}",
                request_id,
                token.sub,
            )
            await context.abort(
                grpc.StatusCode.UNAUTHENTICATED,
                "Keycloak user does not exist",
            )
        except KeycloakError:
            logger.exception(
                "Failed to load Keycloak user profile | request_id={} | sub={}",
                request_id,
                token.sub,
            )
            await context.abort(
                grpc.StatusCode.UNAVAILABLE,
                "Identity profile is unavailable",
            )

        if not user.get("enabled", False):
            logger.warning(
                "gRPC ResolveBankUser disabled user | request_id={} | sub={}",
                request_id,
                token.sub,
            )
            await context.abort(
                grpc.StatusCode.PERMISSION_DENIED, "User account is disabled"
            )

        attributes = user.get("attributes") or {}
        bank_client_id = _integer_attribute(attributes, "bank_client_id")
        bank_user_id = _integer_attribute(attributes, "bank_user_id")
        position_id = _integer_attribute(attributes, "position_id")
        roles = list(token.realm_access.roles)
        can_sign = bool({"CLIENT_ACCOUNTANT", "CLIENT_ADMIN"} & set(roles))

        if bank_client_id is not None and bank_client_id <= 0:
            await context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "User has an invalid bank_client_id profile attribute",
            )
        if bank_user_id is not None and bank_user_id <= 0:
            await context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "User has an invalid bank_user_id profile attribute",
            )
        if position_id is not None and position_id <= 0:
            await context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "User has an invalid position_id profile attribute",
            )

        # A platform admin may call mock controls without being mapped to a bank client.
        if bank_client_id is None and not ({"admin", "BANK_ADMIN"} & set(roles)):
            await context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "User is not assigned to a bank client",
            )
        if can_sign and bank_user_id is None:
            await context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "Signer is missing the bank_user_id profile attribute",
            )
        if can_sign and position_id is None:
            await context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "Signer is missing the position_id profile attribute",
            )
        phone = _attribute(attributes, "phone") or ""
        if can_sign and not phone:
            await context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "Signer is missing the phone profile attribute",
            )
        sign_limit = _attribute(attributes, "sign_limit") or ""
        if can_sign and not sign_limit:
            await context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "Signer is missing the sign_limit profile attribute",
            )
        if sign_limit:
            try:
                configured_limit = Decimal(sign_limit)
                if not configured_limit.is_finite() or configured_limit <= 0:
                    raise InvalidOperation
            except InvalidOperation:
                await context.abort(
                    grpc.StatusCode.PERMISSION_DENIED,
                    "Signer has an invalid sign_limit profile attribute",
                )

        logger.info(
            "gRPC ResolveBankUser resolved | request_id={} | sub={} | bank_client_id={} | can_sign={}",
            request_id,
            token.sub,
            bank_client_id or 0,
            can_sign,
        )

        return profile_identity_pb2.BankUserContext(
            user_id=token.sub,
            username=token.preferred_username or user.get("username", ""),
            bank_client_id=bank_client_id or 0,
            bank_user_id=bank_user_id or 0,
            position_id=position_id or 0,
            roles=roles,
            sign_limit=sign_limit,
            signature_level=_attribute(attributes, "signature_level") or "",
            can_sign=can_sign,
            phone=phone,
        )


async def start_profile_grpc_server() -> grpc.aio.Server:
    keycloak_openid = KeycloakOpenID(
        keycloak_config.KC_URL,
        keycloak_config.KC_REALM,
        keycloak_config.KC_CLIENT_ID,
        keycloak_config.KC_CLIENT_SECRET,
        verify=keycloak_config.KC_VERIFY_SSL,
        timeout=10,
        max_retries=3,
    )
    keycloak_admin = KeycloakAdmin(
        server_url=keycloak_config.KC_URL,
        realm_name=keycloak_config.KC_REALM,
        client_id=keycloak_config.KC_ADMIN_ID,
        client_secret_key=keycloak_config.KC_ADMIN_SECRET,
        verify=keycloak_config.KC_VERIFY_SSL,
        timeout=10,
        max_retries=3,
    )
    server = grpc.aio.server()
    profile_identity_pb2_grpc.add_ProfileIdentityServicer_to_server(
        ProfileIdentityServicer(keycloak_openid, keycloak_admin),
        server,
    )
    address = (
        f"{application_config.PROFILE_GRPC_HOST}:{application_config.PROFILE_GRPC_PORT}"
    )
    if server.add_insecure_port(address) == 0:
        raise RuntimeError(f"Could not bind profile gRPC server to {address}")
    await server.start()
    logger.info("Profile identity gRPC server started on {}", address)
    return server
