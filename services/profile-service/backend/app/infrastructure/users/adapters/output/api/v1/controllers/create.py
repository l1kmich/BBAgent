from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Request, Response, status

from app.common.dtos.context import UserContext
from app.common.dtos.users.dtos import CreateUserInfoDTO
from app.common.limiting.limiter import limiter
from app.infrastructure.celery.utils import celery_worker
from app.infrastructure.smtp.templates.assign_role import (
    assign_role_body,
    assign_role_subject,
)
from app.infrastructure.users.adapters.output.api.schemas import (
    AssignRealmRoleSchema,
    CreateUserSchema,
)
from app.modules.users.service.cases.create import AssignRealmRoleCase, CreateUserCase

create_users_router = APIRouter(prefix="/api/v1/users", tags=["create-users"])
admin_create_users_router = APIRouter(
    prefix="/api/v1/users", tags=["create-admin-users"]
)


@create_users_router.post(
    "/create",
    response_model=CreateUserInfoDTO,
    status_code=status.HTTP_201_CREATED,
    summary="Create user",
    description="Ручка создания стандартных пользователей",
)
@limiter.limit("20/minute")
@inject
async def create_user_endpoint(
    request: Request,
    response: Response,
    case: FromDishka[CreateUserCase],
    schema: CreateUserSchema,
) -> CreateUserInfoDTO:
    data = schema.model_dump()
    result = await case.execute(
        username=data["username"],
        email=data["email"],
        phone=data["phone"],
        password=data["password"],
        first_name=data.get("firstName"),
        last_name=data.get("lastName"),
    )

    request.state.user_context = UserContext(user_id=result.user_id)

    return result


@admin_create_users_router.post(
    "/{user_id}/roles",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Assign realm role",
    description="Ручка по добавлению realm роли",
)
@limiter.limit("20/minute")
@inject
async def assign_realm_role_endpoint(
    request: Request,
    response: Response,
    case: FromDishka[AssignRealmRoleCase],
    user_id: str,
    schema: AssignRealmRoleSchema,
) -> None:
    email = await case.execute(user_id, schema.role)

    if email is not None:
        celery_worker.send_task(
            "celery-send-email-task",
            args=(
                email,
                assign_role_subject(schema.role),
                assign_role_body(schema.role),
            ),
        )
