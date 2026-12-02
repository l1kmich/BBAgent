import time
from dataclasses import dataclass

from app.common.decorators.logger import logfunc
from app.common.exceptions.users.exceptions import (
    RestoreUserError,
    SetPasswordError,
)
from app.modules.users.ports.show import (
    ShowRowUserPort,
    ShowRowUsersPort,
    ShowUsersPort,
)
from app.modules.users.ports.update import (
    CloseCurrentPort,
    RestoreCurrentPort,
    UpdateCurrentPort,
)


@dataclass(slots=True)
class CloseMeCase:
    """Кейс по закрытию своего аккаунта"""

    _show_row_user_port: ShowRowUserPort
    _close_current_port: CloseCurrentPort

    @logfunc
    async def execute(self, user_id: str) -> str | None:
        user = await self._show_row_user_port.execute(user_id)

        attributes = user.get("attributes", {})
        attributes["account_closed_at"] = [str(int(time.time()))]
        email = user.get("email")
        payload = {
            "username": user.get("username"),
            "email": email,
            "firstName": user.get("firstName"),
            "lastName": user.get("lastName"),
            "enabled": False,
            "attributes": attributes,
        }

        await self._close_current_port.execute(user_id, payload)

        return email


@dataclass(slots=True, kw_only=True)
class RestoreMeCase:
    """Кейс по восстановлению аккаунта"""

    _show_row_users_port: ShowRowUsersPort
    _update_current_port: UpdateCurrentPort
    _restore_current_port: RestoreCurrentPort

    @logfunc
    async def execute(self, username: str, password: str) -> str | None:
        query = {"username": username, "exact": "true"}

        users = await self._show_row_users_port.execute(query)

        if not users:
            raise RestoreUserError(description="Invalid credentials", status_code=401)

        if users[0].get("enabled") is True:
            raise RestoreUserError(
                description="Account is already active", status_code=409
            )

        user_id = users[0].get("id", "")
        email = users[0].get("email")
        attributes = users[0].get("attributes", {})
        attributes.pop("account_closed_at", None)
        payload = {
            "username": users[0].get("username"),
            "email": email,
            "firstName": users[0].get("firstName"),
            "lastName": users[0].get("lastName"),
            "enabled": True,
            "attributes": attributes,
        }

        await self._update_current_port.execute(user_id, payload)

        payload["enabled"] = False

        await self._restore_current_port.execute(username, password, user_id, payload)

        return email


@dataclass(slots=True)
class UpdateMeCase:
    """Кейс по обновлению данных своего аккаунта"""

    _show_row_user_port: ShowRowUserPort
    _update_current_port: UpdateCurrentPort

    @logfunc
    async def execute(self, user_id: str, new_payload: dict) -> None:
        user = await self._show_row_user_port.execute(user_id)

        phone = new_payload.pop("phone", None)
        fields_name = ("username", "email", "firstName", "lastName", "attributes")
        for field_name in fields_name:
            if field_name not in new_payload:
                if field_name == "attributes":
                    new_payload[field_name] = user.get(field_name, {})
                else:
                    new_payload[field_name] = user.get(field_name, None)
        if phone is not None:
            attributes = dict(new_payload.get("attributes") or {})
            attributes["phone"] = [phone]
            new_payload["attributes"] = attributes

        await self._update_current_port.execute(user_id, new_payload)


@dataclass(slots=True)
class SetPasswordCase:
    """Кейс по смене пароля пользователя"""

    _show_users_port: ShowUsersPort

    @logfunc
    async def execute(self, email: str) -> str:
        query = {"email": email, "exact": True}

        users = await self._show_users_port.execute(query)

        if not users:
            raise SetPasswordError(description="Invalid credentials", status_code=401)

        return users[0].id
