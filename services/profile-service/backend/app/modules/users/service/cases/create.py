from dataclasses import dataclass

from app.common.decorators.logger import logfunc
from app.common.dtos.users.dtos import CreateUserInfoDTO
from app.common.enums.roles import RolesEnum
from app.modules.users.ports.create import AssignUserRolePort, CreateUserPort


@dataclass(slots=True)
class CreateUserCase:
    """Кейс по созданию пользователя"""

    _crete_user_port: CreateUserPort

    @logfunc
    async def execute(
        self,
        username: str,
        email: str,
        phone: str,
        password: str,
        first_name: str | None,
        last_name: str | None,
    ) -> CreateUserInfoDTO:
        payload = {
            "username": username,
            "email": email,
            "firstName": first_name,
            "lastName": last_name,
            "enabled": True,
            "emailVerified": True,
            "attributes": {"phone": [phone]},
            "credentials": [
                {"type": "password", "value": password, "temporary": False}
            ],
        }

        return await self._crete_user_port.execute(payload)


@dataclass(slots=True)
class AssignRealmRoleCase:
    """Кейс установки realm роли пользователю"""

    _assign_user_role_port: AssignUserRolePort

    @logfunc
    async def execute(self, user_id: str, role: RolesEnum) -> str | None:
        return await self._assign_user_role_port.execute(user_id, role)
