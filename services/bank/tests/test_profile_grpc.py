from __future__ import annotations

import asyncio

import grpc

from app.profile_grpc.client import ProfileGrpcClient
from app.profile_grpc.generated import profile_identity_pb2, profile_identity_pb2_grpc


class FakeProfileIdentityServicer(profile_identity_pb2_grpc.ProfileIdentityServicer):
    async def ResolveBankUser(self, request, context):
        del request
        metadata = {entry.key: entry.value for entry in context.invocation_metadata()}
        assert metadata["authorization"] == "Bearer integration-token"
        assert metadata["x-request-id"] == "integration-request"
        return profile_identity_pb2.BankUserContext(
            user_id="kc-subject",
            username="demo-user",
            bank_client_id=2000000020,
            bank_user_id=30700047,
            position_id=1100000025,
            roles=["CLIENT_ACCOUNTANT"],
            sign_limit="5000.00",
            signature_level="FIRST",
            can_sign=True,
            phone="+375291112233",
        )


def test_bank_resolves_identity_from_profile_service_over_grpc() -> None:
    async def run() -> None:
        server = grpc.aio.server()
        profile_identity_pb2_grpc.add_ProfileIdentityServicer_to_server(
            FakeProfileIdentityServicer(), server
        )
        port = server.add_insecure_port("127.0.0.1:0")
        await server.start()
        client = ProfileGrpcClient(f"127.0.0.1:{port}")
        try:
            identity = await client.resolve_user(
                "integration-token",
                "integration-request",
            )
        finally:
            await client.close()
            await server.stop(grace=0)

        assert identity.user_id == "kc-subject"
        assert identity.bank_client_id == 2000000020
        assert identity.bank_user_id == 30700047
        assert identity.position_id == 1100000025
        assert identity.roles == frozenset({"CLIENT_ACCOUNTANT"})
        assert identity.can_sign is True
        assert identity.phone == "+375291112233"

    asyncio.run(run())
