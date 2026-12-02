import pytest

from app.common.dtos.users.dtos import CreateUserInfoDTO
from app.common.enums.roles import RolesEnum


class TestCreateUserCase:
    """Тесты кейса создания пользователя."""

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_create_user_builds_keycloak_payload(
        self,
        mock_create_user_port,
        create_user_case,
    ):
        mock_create_user_port.execute.return_value = CreateUserInfoDTO(
            user_id="new-user-id"
        )

        result = await create_user_case.execute(
            username="user",
            email="user@example.com",
            phone="+375291112233",
            password="secret",
            first_name="Ivan",
            last_name="Ivanov",
        )

        assert result.user_id == "new-user-id"

        payload = mock_create_user_port.execute.await_args.args[0]
        assert payload["username"] == "user"
        assert payload["email"] == "user@example.com"
        assert payload["firstName"] == "Ivan"
        assert payload["lastName"] == "Ivanov"
        assert payload["enabled"] is True
        assert payload["emailVerified"] is True
        assert "requiredActions" not in payload
        assert payload["attributes"] == {"phone": ["+375291112233"]}
        assert payload["credentials"] == [
            {"type": "password", "value": "secret", "temporary": False}
        ]


class TestAssignRealmRoleCase:
    """Тесты кейса назначения realm-роли."""

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_assign_role_delegates_to_port(
        self,
        mock_assign_role_port,
        assign_role_case,
    ):
        mock_assign_role_port.execute.return_value = "user@example.com"

        result = await assign_role_case.execute("user-id", RolesEnum.FREE)

        assert result == "user@example.com"
        mock_assign_role_port.execute.assert_awaited_once_with(
            "user-id", RolesEnum.FREE
        )
