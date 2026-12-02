import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, EmailStr, Field

from app.common.enums.roles import RolesEnum


def _has_digits(value: str) -> str:
    for el in value:
        if el.isdigit():
            raise ValueError

    return value.strip()


def _normalize_phone(value: str) -> str:
    compact = re.sub(r"[\s\-()]", "", value)
    if compact.startswith("80"):
        compact = "+375" + compact[2:]
    elif compact.startswith("375"):
        compact = "+" + compact
    if not re.fullmatch(r"\+375\d{9}", compact):
        raise ValueError("Укажите телефон в формате +375XXXXXXXXX")
    return compact


Username = Annotated[str, Field(min_length=5, max_length=20)]
Name = Annotated[str, Field(min_length=3, max_length=20), AfterValidator(_has_digits)]
Phone = Annotated[str, Field(min_length=9, max_length=20), AfterValidator(_normalize_phone)]


class CreateUserSchema(BaseModel):
    """Схема создания пользователя"""

    username: Username
    email: EmailStr
    phone: Phone
    password: str = Field(min_length=1, max_length=128)
    firstName: Name | None = Field(None, examples=[None])
    lastName: Name | None = Field(None, examples=[None])


class UpdateMeSchema(BaseModel):
    """Схема обновления данных своего аккаунта"""

    username: Username | None = Field(None, examples=[None])
    email: EmailStr | None = Field(None, examples=[None])
    phone: Phone | None = Field(None, examples=[None])
    firstName: Name | None = Field(None, examples=[None])
    lastName: Name | None = Field(None, examples=[None])


class SetPasswordSchema(BaseModel):
    """Схема смены пароля по email"""

    email: EmailStr


class RestoreMeSchema(BaseModel):
    """Схема восстановления аккаунта по credentials"""

    username: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class AssignRealmRoleSchema(BaseModel):
    """Схема по установке realm роли"""

    role: RolesEnum = Field(
        examples=[
            None,
        ]
    )


class RemoveRealmRoleSchema(BaseModel):
    """Схема по удалению realm роли"""

    role: RolesEnum = Field(
        examples=[
            None,
        ]
    )


class QueryParamsSchema(BaseModel):
    """Схема валидации query параметров"""

    offset: int = Field(0, ge=0)
    limit: int = Field(20, ge=1, le=20)
