import pytest
from fastapi import status

from app.common.dtos.users.dtos import CreateUserInfoDTO


class TestCreateUserRouter:
    """Интеграционные тесты POST /api/v1/users/create."""

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_create_user(
        self,
        client,
        fake_keycloak,
    ):
        response = await client.post(
            "/api/v1/users/create",
            json={
                "username": "new-user",
                "email": "new-user@example.com",
                "phone": "+375291112233",
                "password": "secret",
                "firstName": "Ivan",
                "lastName": "Ivanov",
            },
        )

        assert response.status_code == status.HTTP_201_CREATED
        response_data = response.json()
        assert response_data.keys() == CreateUserInfoDTO.model_fields.keys()

        user_id = response_data["user_id"]
        assert user_id in fake_keycloak.users
        assert fake_keycloak.users[user_id]["username"] == "new-user"
        assert fake_keycloak.users[user_id]["email"] == "new-user@example.com"
        assert fake_keycloak.users[user_id]["emailVerified"] is True
        assert fake_keycloak.users[user_id]["attributes"]["phone"] == ["+375291112233"]

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_create_user_without_optional_names(
        self,
        client,
        fake_keycloak,
    ):
        response = await client.post(
            "/api/v1/users/create",
            json={
                "username": "minimal-user",
                "email": "minimal@example.com",
                "phone": "80 29 111-22-33",
                "password": "secret",
            },
        )

        assert response.status_code == status.HTTP_201_CREATED
        user = fake_keycloak.users[response.json()["user_id"]]
        assert user["firstName"] is None
        assert user["lastName"] is None
        assert user["attributes"]["phone"] == ["+375291112233"]

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_create_user_requires_phone(self, client):
        response = await client.post(
            "/api/v1/users/create",
            json={
                "username": "no-phone-user",
                "email": "no-phone@example.com",
                "password": "secret",
            },
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
