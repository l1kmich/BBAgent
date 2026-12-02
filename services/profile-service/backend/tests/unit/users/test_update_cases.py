import pytest

from app.common.dtos.users.dtos import AdminFullUserInfoDTO
from app.common.exceptions.users.exceptions import RestoreUserError, SetPasswordError


class TestCloseMeCase:
    """Тесты закрытия собственного аккаунта."""

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_close_me_builds_payload(
        self,
        mock_show_row_user_port,
        mock_close_current_port,
        close_me_case,
        user_row,
    ):
        mock_show_row_user_port.execute.return_value = user_row

        result = await close_me_case.execute("user-id")

        assert result == "user@example.com"
        user_id, payload = mock_close_current_port.execute.await_args.args
        assert user_id == "user-id"
        assert payload["enabled"] is False
        assert "account_closed_at" in payload["attributes"]


class TestRestoreMeCase:
    """Тесты восстановления закрытого аккаунта."""

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_restore_me_enables_then_checks_credentials(
        self,
        mock_show_row_users_port,
        mock_update_current_port,
        mock_restore_current_port,
        restore_me_case,
        user_row,
    ):
        closed_row = {
            **user_row,
            "enabled": False,
            "attributes": {"account_closed_at": ["123"]},
        }
        mock_show_row_users_port.execute.return_value = [closed_row]

        update_calls: list[dict] = []

        async def capture_update(user_id: str, payload: dict) -> None:
            update_calls.append({"user_id": user_id, "payload": dict(payload)})

        mock_update_current_port.execute.side_effect = capture_update

        result = await restore_me_case.execute("user", "ValidPass123!")

        assert result == "user@example.com"

        assert update_calls[0]["user_id"] == "user-id"
        assert update_calls[0]["payload"]["enabled"] is True
        assert "account_closed_at" not in update_calls[0]["payload"]["attributes"]

        restore_args = mock_restore_current_port.execute.await_args.args
        assert restore_args[0] == "user"
        assert restore_args[1] == "ValidPass123!"
        assert restore_args[2] == "user-id"
        assert restore_args[3]["enabled"] is False

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_restore_me_rejects_active_account(
        self,
        mock_show_row_users_port,
        restore_me_case,
        user_row,
    ):
        mock_show_row_users_port.execute.return_value = [user_row]

        with pytest.raises(RestoreUserError) as exc_info:
            await restore_me_case.execute("user", "ValidPass123!")

        assert exc_info.value.status_code == 409


class TestUpdateMeCase:
    """Тесты обновления собственного профиля."""

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_update_me_fills_missing_fields(
        self,
        mock_show_row_user_port,
        mock_update_current_port,
        update_me_case,
        user_row,
    ):
        mock_show_row_user_port.execute.return_value = user_row

        await update_me_case.execute("user-id", {"firstName": "New"})

        user_id, payload = mock_update_current_port.execute.await_args.args
        assert user_id == "user-id"
        assert payload["firstName"] == "New"
        assert payload["username"] == "user"
        assert payload["email"] == "user@example.com"
        assert payload["attributes"] == {}

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_update_me_stores_phone_in_attributes(
        self,
        mock_show_row_user_port,
        mock_update_current_port,
        update_me_case,
        user_row,
    ):
        mock_show_row_user_port.execute.return_value = user_row

        await update_me_case.execute("user-id", {"phone": "+375291112233"})

        user_id, payload = mock_update_current_port.execute.await_args.args
        assert user_id == "user-id"
        assert payload["attributes"] == {"phone": ["+375291112233"]}

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_update_me_changes_email_without_verification(
        self,
        mock_show_row_user_port,
        mock_update_current_port,
        update_me_case,
        user_row,
    ):
        mock_show_row_user_port.execute.return_value = user_row

        await update_me_case.execute(
            "user-id",
            {"email": "new@example.com"},
        )

        _, payload = mock_update_current_port.execute.await_args.args
        assert payload["email"] == "new@example.com"
        assert "emailVerified" not in payload
        assert "email_set_at" not in payload["attributes"]


class TestSetPasswordCase:
    """Тесты поиска пользователя для смены пароля."""

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_set_password_returns_user_id(
        self,
        mock_show_users_port,
        set_password_case,
        admin_user_dto: AdminFullUserInfoDTO,
    ):
        mock_show_users_port.execute.return_value = [admin_user_dto]

        result = await set_password_case.execute("user@example.com")

        assert result == "user-id"
        mock_show_users_port.execute.assert_awaited_once_with(
            {"email": "user@example.com", "exact": True}
        )

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_set_password_rejects_unknown_email(
        self,
        mock_show_users_port,
        set_password_case,
    ):
        mock_show_users_port.execute.return_value = []

        with pytest.raises(SetPasswordError) as exc_info:
            await set_password_case.execute("unknown@example.com")

        assert exc_info.value.status_code == 401
