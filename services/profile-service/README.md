# BBAgent Profile Service

**BBAgent** (**BBA**, **Business Banking Agent**) — платформа бизнес-банкинга.
`profile-service` — микросервис профилей и аутентификации BBAgent.

Сервис отвечает за identity-контур платформы: пользователей, realm-роли,
проверку access-токенов, жизненный цикл аккаунта и административные операции.
Источник истины для пользователей, паролей и ролей — **Keycloak**.
Собственной реляционной БД у сервиса нет.

Банковские домены BBAgent — счета, платежи, транзакции, кредитные продукты,
финансовая аналитика и сценарии AI-агента — развиваются в отдельных сервисах.
`profile-service` не хранит банковские данные и не выполняет банковские
операции.

Текущая версия задаётся переменной `PROJECT_VERSION` (в dev-окружении —
`1.0.0`).

> **OAuth2.0.** Backend не выдаёт access/refresh-токены. Клиент проходит
> OAuth2 Authorization Code flow в Keycloak, а сервис принимает и проверяет
> access-токен. В backend остаётся только logout через Keycloak end-session.

## Содержание

- [Роль сервиса в BBAgent](#роль-сервиса-в-bbagent)
- [Архитектура](#архитектура)
- [Возможности](#возможности)
- [Что не входит в сервис](#что-не-входит-в-сервис)
- [Стек](#стек)
- [Структура проекта](#структура-проекта)
- [Требования и порты](#требования-и-порты)
- [Быстрый запуск](#быстрый-запуск)
- [Настройка Keycloak](#настройка-keycloak)
- [Конфигурация](#конфигурация)
- [Аутентификация и роли](#аутентификация-и-роли)
- [API](#api)
- [GraphQL](#graphql)
- [Celery](#celery)
- [Жизненный цикл аккаунта](#жизненный-цикл-аккаунта)
- [Наблюдаемость](#наблюдаемость)
- [Локальная разработка](#локальная-разработка)
- [Дополнительные профили Compose](#дополнительные-профили-compose)
- [Тесты](#тесты)
- [Проверки](#проверки)
- [Диагностика](#диагностика)
- [Ограничения и production-замечания](#ограничения-и-production-замечания)
- [Архитектурные решения](#архитектурные-решения)
- [Связанные сервисы](#связанные-сервисы)

## Роль сервиса в BBAgent

BBAgent — платформа для бизнес-банкинга, в которой предприниматели и
финансовые команды работают с банковскими продуктами и AI-агентом.
`profile-service` обеспечивает единый вход и управление доступом во всей
экосистеме:

- регистрация пользователей BBAgent в Keycloak;
- единая аутентификация веб-кабинета, мобильного приложения и внутренних
  сервисов через OAuth2/OIDC;
- тарифные роли `free`, `standard`, `ultima` и административная роль `admin`;
- просмотр и изменение профиля, смена пароля, закрытие и восстановление
  аккаунта;
- административное управление ролями и пользователями;
- read-only GraphQL-запросы к пользователям для backoffice;
- фоновые задачи: письма и очистка неактивных аккаунтов.

Сервис является общим identity-контуром. Mock-bank передаёт сюда Bearer token
по gRPC; profile-service проверяет его подпись/срок в Keycloak, проверяет
активность пользователя и возвращает его realm-роли и привязку к банковскому
клиенту из Keycloak attributes. При этом
`profile-service` не принимает решения о выдаче кредитов, не проводит платежи
и не заменяет KYC/AML-контур платформы.

## Архитектура

Сервис построен по принципам **гексагональной архитектуры
(Ports & Adapters)**. Прикладное ядро не зависит от Keycloak, FastAPI и
Celery — оно работает через порты, а инфраструктура реализует эти порты
адаптерами.

```text
                    ┌──────────────────────────────────┐
  BBAgent web ─────>│            Keycloak              │
  BBAgent mobile    │  OAuth2 / OIDC, users, roles     │
       │            └───────────────┬──────────────────┘
       │  Bearer token              │ Admin API
       v                            v
┌──────────────────────────────────────────────────────────────┐
│                  profile-service backend                     │
│  REST /api/v1 · Admin REST · GraphQL · gRPC ResolveBankUser   │
│                         │                                    │
│                  use cases / ports                            │
│                         │                                    │
│       Keycloak Admin/OpenID · SMTP · Celery/RabbitMQ · Redis  │
└─────────────────────────┬────────────────────────────────────┘
                          │ validates access token and resolves
                          │ bank_client_id / roles from Keycloak
         bank ───────┘
```

`bank` передаёт `Authorization: Bearer ...` profile-service через
внутренний gRPC `ResolveBankUser`. Только profile-service валидирует токен и
читает банковскую привязку из Keycloak. Mock-bank не хранит пользователей,
пароли или собственный каталог пользователей.

Ключевые принципы:

- **Прикладное ядро** — `app/modules/users/`:
  - `ports/` — абстракции операций;
  - `service/cases/` — use case’ы;
  - `service/facades.py` — агрегация кейсов для GraphQL.
- **Входящие адаптеры** — `app/infrastructure/users/adapters/output/api/`:
  REST-контроллеры и GraphQL.
- **Исходящие адаптеры** — `app/infrastructure/users/adapters/input/service/`:
  реализации портов через Keycloak Admin/OpenID.
- **Composition root** — `app/container/`: Dishka связывает порты с
  адаптерами.
- **Сборка приложения** — `app/bootstrap/`: FastAPI, admin-приложение,
  mounts, routers, handlers.

> В проекте папки адаптеров названы `input`/`output`. Семантически
> API-контроллеры — входящий адаптер, а Keycloak-реализации — исходящий.
> Это стоит учитывать при навигации по коду.

## Возможности

- регистрация пользователей BBAgent в Keycloak;
- OAuth2/OIDC-аутентификация веб-кабинета, мобильного приложения и
  внутренних сервисов через Keycloak;
- внутренний gRPC `ResolveBankUser` для проверки access token и получения
  банковского контекста пользователя bank;
- проверка access-токена и извлечение пользователя/ролей;
- просмотр и изменение собственного профиля;
- закрытие аккаунта и восстановление в течение 15 дней;
- смена пароля по email;
- назначение и снятие realm-ролей `free`, `standard`, `ultima`, `admin`;
- удаление пользователей администратором;
- read-only GraphQL-запросы к пользователям для администраторов;
- административные интерфейсы Celery и Celery Beat;
- отправка писем через Keycloak action tokens и SMTP;
- периодическая очистка неактивных аккаунтов;
- rate limit, таймауты, request-id и структурные логи;
- healthcheck `/health`, Swagger UI и ReDoc.

## Что не входит в сервис

- выдача и refresh токенов — этим занимается Keycloak;
- хранение пользователей и паролей в локальной БД;
- счета, платежи, транзакции, кредитные продукты, финансовая аналитика и
  сценарии AI-агента — это отдельные сервисы BBAgent;
- KYC/AML, проверка бизнеса и банковских документов — onboarding-контур
  BBAgent;
- REST-список всех пользователей — только GraphQL;
- CORS-middleware — при прямых запросах из браузера нужен gateway или
  дополнительная настройка.

## Стек

| Компонент | Версия / назначение |
|---|---|
| Python | 3.12+ |
| FastAPI | HTTP API, Swagger/ReDoc |
| Keycloak | 26.0, пользователи, роли, OAuth2/OIDC |
| PostgreSQL | БД Keycloak |
| Redis | rate limit и результаты Celery |
| RabbitMQ | брокер Celery |
| Celery / Beat / Flower | фоновые задачи и расписание |
| Dishka | DI-контейнер |
| Strawberry GraphQL | административные запросы |
| SlowAPI | rate limit |
| uv | зависимости и запуск |
| Docker Compose | локальный стенд |

## Структура проекта

```text
profile-service/
├── .env                  # env для интерполяции Compose
├── docker-compose.yaml
├── README.md
└── backend/
    ├── app/
    │   ├── bootstrap/    # сборка FastAPI, admin-приложения, mounts, routers
    │   ├── common/       # конфиги, DTO, ошибки, rate limit, enums, логи
    │   ├── container/    # Dishka-провайдеры
    │   ├── infrastructure/
    │   │   ├── celery/   # задачи и расписание
    │   │   ├── http/     # healthcheck, lifespan, middleware
    │   │   ├── keycloak/ # Keycloak email-операции и исключения
    │   │   ├── grpc/     # внутренняя проверка пользователя для bank
    │   │   ├── security/ # проверка access-токенов и роли
    │   │   ├── smtp/     # SMTP и HTML-шаблоны писем
    │   │   └── users/
    │   │       └── adapters/
    │   │           ├── input/service/   # Keycloak-адаптеры портов
    │   │           └── output/api/      # REST-контроллеры и GraphQL
    │   ├── modules/
    │   │   └── users/
    │   │       ├── ports/               # порты прикладного слоя
    │   │       └── service/
    │   │           ├── cases/           # use case’ы
    │   │           └── facades.py
    │   └── main.py       # app.main:app
    ├── logs/             # app.log и app.json
    ├── tests/
    │   ├── unit/          # use cases с fake-портами
    │   ├── integration/   # FastAPI + Dishka + fake Keycloak
    │   ├── factories/     # тестовые данные
    │   └── fakes/         # fake Keycloak
    ├── .env              # единственный реальный env-файл backend
    ├── .env.example
    ├── Dockerfile
    ├── pyproject.toml
    ├── pytest.ini
    ├── README.md
    └── uv.lock
```

## Требования и порты

- Docker Engine 24+;
- Docker Compose v2.22+;
- Python 3.12+ и uv — для локального запуска;
- свободные порты (значения по умолчанию из `.env.example`):

| Сервис | Порт |
|---|---:|
| Backend снаружи | 8001 |
| Backend внутри контейнера | 8000 |
| Profile identity gRPC (localhost only + Docker network) | 50051 |
| Mock bank HTTP | 8002 |
| Keycloak | 8080 |
| Keycloak health | 9000 |
| PostgreSQL Keycloak | 5433 |
| Redis | 6379 |
| RabbitMQ AMQP | 5672 |
| RabbitMQ management | 15672 |
| Flower (профиль `fl`) | 5555 |
| pgAdmin (профиль `pg`) | 5051 |
| RedisInsight (профиль `ri`) | 5541 |

Порты задаются переменными, поэтому фактические значения могут отличаться.
Если `5433` уже занят, измените `KC_DB_PORT`.

## Быстрый запуск

```bash
cd profile-service
cp backend/.env.example backend/.env
```

Заполните в `backend/.env` секреты:

```dotenv
KC_CLIENT_SECRET=...
KC_ADMIN_SECRET=...
KC_DB_PASS=...
REDIS_PASS=...
RABBITMQ_PASSWORD=...
SMTP_PASSWORD=...
FLOWER_PASSWORD=...
PGADMIN_PASS=...
```

Compose читает `${...}` из `.env` в корне `profile-service` и передаёт этот
же файл сервисам через `env_file`. Поэтому корневой `.env` обязателен.
Создайте его копией или symlink:

```bash
cp backend/.env .env
```

```bash
# Linux/macOS
ln -s backend/.env .env
```

```powershell
# Windows PowerShell
New-Item -ItemType SymbolicLink -Path .env -Target backend/.env
```

Если symlink создать нельзя (например, в Windows без Developer Mode),
используйте копию и синхронизируйте файлы после изменения секретов.

> `docker compose --env-file backend/.env ...` подставляет переменные только
> для интерполяции Compose. Он не заменяет `env_file: .env` у сервисов,
> поэтому без корневого `.env` запуск завершится ошибкой
> `env file ... not found`.

Запуск:

```bash
docker compose up -d --build
docker compose ps
```

После запуска profile-service его Compose создаёт внутреннюю сеть
`bbagent-profile-grpc`. Затем запустите bank отдельным Compose:

```powershell
cd ../bank
Copy-Item .env.example .env
docker compose up -d --build
```

Mock-bank будет доступен на `http://localhost:8002`, а внутри контейнера
вызывает gRPC `backend:50051` по общей Docker-сети. Для локального запуска
bank вне Docker gRPC проброшен только на `127.0.0.1:50051`; на внешние
сетевые интерфейсы он не публикуется.

Проверка backend:

```bash
curl -fsS http://localhost:8001/health
```

Ожидаемый ответ:

```json
{"service": "application", "status": "health"}
```

Health не проверяет Keycloak, Redis и RabbitMQ. Пока realm, клиенты и роли не
созданы, backend будет отвечать, но регистрация и аутентификация будут падать
на Keycloak.

Остановка:

```bash
cd ../bank
docker compose down
cd ../profile-service
docker compose down
```

Удаление контейнеров вместе с данными Keycloak, Redis и RabbitMQ:

```bash
docker compose down -v
```

> `down -v` удаляет БД Keycloak и очереди. Используйте только осознанно.

### После изменения кода

Backend монтирует `./backend` в контейнер и подхватывает изменения после
перезапуска. `celery_worker` и `celery_beat` используют образ и **не**
монтируют код. После изменений в задачах или адаптерах их нужно пересоздать:

```bash
docker compose up -d --build --force-recreate celery_worker celery_beat backend
```

## Настройка Keycloak

Приложение не создаёт realm, клиентов и роли автоматически. После первого
запуска откройте `http://localhost:8080` и войдите под
`KC_ADMIN_USERNAME` / `KC_ADMIN_PASSWORD`.

1. Создайте realm `KC_REALM` (по умолчанию
   `bba-profile-service-realm`).
2. Создайте realm-роли:
   - `free`;
   - `standard`;
   - `ultima`;
   - `admin`;
   - `CLIENT_USER`;
   - `CLIENT_ACCOUNTANT`;
   - `CLIENT_ADMIN`;
   - `BANK_ADMIN`;
   - `AI_AGENT`.
3. Создайте клиент `KC_CLIENT_ID` (`bba-profile-service-client`):
   - OpenID Connect;
   - Client authentication: ON (для Swagger/dev);
   - Standard flow: ON;
   - Direct access grants: ON — только для локальных проверок;
   - Client secret: `KC_CLIENT_SECRET`;
   - Valid redirect URIs: `http://localhost:8001/docs/oauth2-redirect`,
     адреса веб-кабинета и мобильного приложения BBAgent;
   - Web origins: origins клиентов BBAgent и `http://localhost:8001`.
4. Создайте клиент `KC_ADMIN_ID` (`bba-profile-service-admin`):
   - OpenID Connect;
   - Client authentication: ON;
   - Service accounts: ON;
   - Client secret: `KC_ADMIN_SECRET`;
   - Service account roles из `realm-management`: `view-users`,
     `query-users`, `manage-users`, `view-realm`, `manage-realm`;
   - Valid redirect URIs для action-писем смены пароля — адрес веб-кабинета
     BBAgent.
5. Создайте пользователя приложения и назначьте ему realm-роль `admin` — это
   нужно для административного REST, GraphQL и Celery API.
6. Настройте email в realm Keycloak, если нужны письма смены пароля.
7. Убедитесь, что секреты клиентов в Keycloak и `backend/.env` совпадают.

Для банковского пользователя в Keycloak заполните атрибуты профиля:

| Атрибут | Пример | Назначение |
|---|---|---|
| `phone` | `+375291112233` | Телефон для SMS-подтверждения платежа; обязателен для подписанта |
| `bank_client_id` | `2000000020` | ID клиента/tenant в bank |
| `bank_user_id` | `30700047` | Бизнес-ID создателя/подписанта документа |
| `position_id` | `1100000025` | Бизнес-ID должности подписанта |
| `sign_limit` | `5000.00` | Максимальная сумма подписи |
| `signature_level` | `FIRST` | Уровень подписи для аудита |

В текущем MVP атрибуты задаются в Keycloak Admin Console; self-service API для
смены tenant/подписанта нет. Назначайте атрибуты и роли администратором, а не
из запроса пользователя.
`CLIENT_ACCOUNTANT` и `CLIENT_ADMIN` дают право подписи; `CLIENT_USER` может
читать профиль и готовить черновики без подписи. `BANK_ADMIN` открывает
mock-control API. Роль `admin` остаётся администратором profile-service.

gRPC использует service account `KC_ADMIN_ID` для чтения Keycloak-профиля и
проверяет access token с помощью `KC_CLIENT_ID`. Mock-bank сам JWT не декодирует,
а доверяет ответу profile-service по внутренней Docker-сети. Для production
межсервисный gRPC-канал следует защитить TLS/mTLS.

Для production рекомендуется отдельный public SPA-клиент с PKCE, а
`KC_CLIENT_ID` использовать для Swagger/backoffice. Не встраивайте
`KC_CLIENT_SECRET` в браузерное приложение.

После изменения секрета клиента:

```bash
docker compose up -d --force-recreate keycloak backend
```

## Конфигурация

Единственный реальный env-файл backend:

```text
profile-service/backend/.env
```

Compose дополнительно читает корневой `.env` для интерполяции и передаёт его
сервисам. Оба файла должны быть согласованы.

### Приложение

| Переменная | Назначение |
|---|---|
| `ENVIRONMENT` | `dev`, `test` или `prod`; в `test` отключаются SMTP и логирование |
| `PROJECT_NAME` | Машиночитаемое имя для Compose, контейнеров и логов (`bba_profile_service`) |
| `PROJECT_NAME_STR` | Отображаемое имя в OpenAPI (`BBA Profile-Service`) |
| `PROJECT_VERSION` | Версия сервиса (`1.0.0` в dev) |
| `APP_SERVER_PORT` | Внешний порт backend, по умолчанию `8001` |
| `APP_TIMEOUT` | Таймаут HTTP-запроса в секундах, по умолчанию `15` |
| `PROFILE_GRPC_HOST` | Адрес bind identity gRPC (`0.0.0.0` в Compose) |
| `PROFILE_GRPC_PORT` | Порт identity gRPC (`50051`) |

### Keycloak

| Переменная | Назначение |
|---|---|
| `KC_URL` | URL Keycloak для backend; в Docker `http://keycloak:8080`, с хоста `http://localhost:8080` |
| `KC_COMPUTER_URL` | URL Keycloak для браузера; используется в OAuth2-ссылках Swagger и logout |
| `KC_REALM` | Realm сервиса (`bba-profile-service-realm`) |
| `KC_CLIENT_ID` | Клиент для OAuth2/Swagger (`bba-profile-service-client`) |
| `KC_CLIENT_SECRET` | Секрет клиента `KC_CLIENT_ID` |
| `KC_ADMIN_ID` | Клиент service account для Keycloak Admin API (`bba-profile-service-admin`) |
| `KC_ADMIN_SECRET` | Секрет клиента `KC_ADMIN_ID` |
| `KC_ADMIN_USERNAME` | Bootstrap-администратор Keycloak |
| `KC_ADMIN_PASSWORD` | Пароль bootstrap-администратора |
| `KC_PORT` | Внешний порт Keycloak |
| `KC_HEALTH_PORT` | Порт health-проверки Keycloak |

`KC_ADMIN_USERNAME` и `KC_ADMIN_PASSWORD` — доступ к консоли Keycloak, а не
учётная запись пользователя BBAgent. `KC_COMPUTER_URL` должен быть доступен
из браузера, а `KC_URL` — из контейнера backend.

### PostgreSQL Keycloak

`KC_DB_USER`, `KC_DB_PASS`, `KC_DB_HOST`, `KC_DB_PORT`, `KC_DB_NAME`.
Контейнер Keycloak использует внутренний порт `5432`; наружу PostgreSQL
опубликован на `${KC_DB_PORT}` (в dev — `5433`).

### Redis и RabbitMQ

| Переменная | Назначение |
|---|---|
| `REDIS_PASS` | Пароль Redis |
| `REDIS_HOST` | Хост Redis |
| `REDIS_PORT` | Порт Redis |
| `REDIS_APP_DB` | DB приложения |
| `REDIS_RATE_DB` | DB rate limit |
| `REDIS_QUEUE_DB` | DB результатов Celery |
| `RABBITMQ_USER` | Пользователь RabbitMQ |
| `RABBITMQ_PASSWORD` | Пароль RabbitMQ |
| `RABBITMQ_HOST` | Хост RabbitMQ |
| `RABBITMQ_PORT` | AMQP-порт |
| `RABBITMQ_ADMIN_PORT` | Порт management UI |

### SMTP и инструменты

`SMTP_USER`, `SMTP_PASSWORD`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_TIMEOUT`.
SMTP использует STARTTLS, по умолчанию `smtp.gmail.com:587`.

Дополнительные профили Compose: `PGADMIN_EMAIL`, `PGADMIN_PASS`,
`PGADMIN_PORT`, `RI_PORT`, `FLOWER_USER`, `FLOWER_PASSWORD`, `FLOWER_PORT`.

## Аутентификация и роли

### Как получить access-токен

Backend не имеет `/login` и `/refresh`. Клиент получает токены напрямую в
Keycloak:

```text
GET  {KC_COMPUTER_URL}/realms/{KC_REALM}/protocol/openid-connect/auth
POST {KC_COMPUTER_URL}/realms/{KC_REALM}/protocol/openid-connect/token
GET  {KC_COMPUTER_URL}/realms/{KC_REALM}/protocol/openid-connect/logout
```

Для Swagger UI нажмите **Authorize** — используется OAuth2 Authorization Code
flow с `KC_CLIENT_ID` и `KC_CLIENT_SECRET`.

Для локальной проверки (если в клиенте включён Direct Access Grants):

```bash
TOKEN=$(curl -s -X POST \
  "http://localhost:8080/realms/bba-profile-service-realm/protocol/openid-connect/token" \
  -d "grant_type=password" \
  -d "client_id=bba-profile-service-client" \
  -d "client_secret=$KC_CLIENT_SECRET" \
  -d "username=admin" \
  -d "password=$ADMIN_PASSWORD" \
  -d "scope=openid profile" | jq -r .access_token)
```

Запрос к API:

```bash
curl -H "Authorization: Bearer $TOKEN" \
  http://localhost:8001/api/v1/users/me
```

> Для `/api/v1/users/me` нужен scope `openid`: данные профиля запрашиваются
> через Keycloak userinfo. Без `openid` Keycloak вернёт ошибку.

### Проверка токена

- токен передаётся в `Authorization: Bearer <access_token>`;
- backend декодирует и проверяет подпись через Keycloak OpenID;
- истёкший, некорректный или malformed токен даёт `401`;
- для административных ручек дополнительно проверяется realm-роль `admin`;
- валидный токен без роли `admin` даёт `403`.

### Роли

| Роль | Назначение |
|---|---|
| `free` | базовый уровень доступа BBAgent |
| `standard` | расширенный уровень для малого бизнеса |
| `ultima` | максимальный уровень доступа BBAgent |
| `admin` | доступ к административному REST, GraphQL и Celery API |
| `CLIENT_USER` | банковский клиент: чтение и подготовка черновиков |
| `CLIENT_ACCOUNTANT` | банковский бухгалтер: чтение, черновики и подпись в пределах лимита |
| `CLIENT_ADMIN` | администратор клиента; включает право подписи |
| `BANK_ADMIN` | доступ к bank control API |
| `AI_AGENT` | сервисный субъект агента; без права подписи |

Роли `free`, `standard` и `ultima` — тарифные уровни платформы. Сам
`profile-service` не ограничивает тарифными ролями пользовательские ручки:
он хранит роли и проверяет `admin`. Банковские бизнес-роли и привязка
`bank_client_id` проверяются bank по ответу gRPC profile-service.

Новый пользователь создаётся **без тарифной роли**: после регистрации
администратор назначает `free`, `standard` или `ultima`. Роль `admin`
назначается только доверенным лицам и не снимается через API.

### gRPC identity для bank

`ProfileIdentity.ResolveBankUser` — внутренний gRPC-контракт
(`app/infrastructure/grpc/generated/profile_identity.proto`). Mock-bank вызывает
его для каждого запроса с `authorization: Bearer <access_token>` и
`x-request-id`. Сервис валидирует access token через Keycloak, проверяет
`enabled` и возвращает `sub`, realm roles и банковские атрибуты из Keycloak.

Неизвестный/просроченный токен возвращает gRPC `UNAUTHENTICATED`; пользователь
без `bank_client_id` — `PERMISSION_DENIED`. Сетевой сбой Keycloak/profile
передаётся банку как `UNAVAILABLE`. Порт по умолчанию `50051` слушает Docker
network; Compose публикует его только на loopback `127.0.0.1` для dev.

### Logout

```http
GET  /api/v1/auth/logout
POST /api/v1/auth/logout
```

Обе ручки перенаправляют на Keycloak end-session и не требуют токена. В
текущей реализации `post_logout_redirect_uri` жёстко указывает на
`http://localhost:8001/docs`; для production это нужно вынести в конфигурацию.

## API

Базовый URL: `http://localhost:8001`.

Документация:

| Интерфейс | URL |
|---|---|
| Swagger UI | `http://localhost:8001/docs` |
| ReDoc | `http://localhost:8001/redoc` |
| Административный Swagger | `http://localhost:8001/admin/docs` |
| GraphQL IDE | `http://localhost:8001/admin/api/graphql` |

### Публичные ручки

| Метод | Путь | Успех | Лимит | Назначение |
|---|---|---:|---:|---|
| `GET` | `/health` | `200` | 100/min | Liveness-проверка процесса |
| `GET` | `/api/v1/auth/logout` | `307` | 10/min | Redirect на Keycloak logout |
| `POST` | `/api/v1/auth/logout` | `307` | 10/min | Redirect на Keycloak logout |
| `POST` | `/api/v1/users/create` | `201` | 20/min | Регистрация пользователя |
| `PATCH` | `/api/v1/users/set-password` | `202` | 5/min | Письмо смены пароля по email |
| `PUT` | `/api/v1/users/restore/me` | `204` | 7/min | Восстановление закрытого аккаунта |

### Ручки пользователя

Требуют валидный Bearer-токен. Роль не проверяется — достаточно любого
аутентифицированного пользователя BBAgent.

| Метод | Путь | Успех | Лимит | Назначение |
|---|---|---:|---:|---|
| `GET` | `/api/v1/users/me` | `200` | 50/min | Текущий профиль |
| `PUT` | `/api/v1/users/me` | `204` | 10/min | Обновить профиль |
| `PUT` | `/api/v1/users/close/me` | `204` | 7/min | Закрыть аккаунт |

### Административные REST-ручки

Требуют Bearer-токен с realm-ролью `admin`. Смонтированы под `/admin`.

| Метод | Путь | Успех | Лимит | Назначение |
|---|---|---:|---:|---|
| `POST` | `/admin/api/v1/users/{user_id}/roles` | `204` | 20/min | Назначить realm-роль |
| `DELETE` | `/admin/api/v1/users/{user_id}/roles` | `204` | 10/min | Снять realm-роль |
| `DELETE` | `/admin/api/v1/users/{user_id}` | `204` | 20/min | Удалить пользователя |

Тело назначения и снятия роли:

```json
{
  "role": "standard"
}
```

Особенности:

- роль `admin` можно назначить, но нельзя снять через API — вернётся `403`;
- при назначении/снятии роли и удалении пользователя отправляется
  email-уведомление, если у пользователя есть email;
- отдельного REST-списка пользователей нет — используйте GraphQL.

### Создание пользователя

```http
POST /api/v1/users/create
Content-Type: application/json
```

```json
{
  "username": "user",
  "email": "user@example.com",
  "phone": "+375291112233",
  "password": "secret",
  "firstName": "Ivan",
  "lastName": "Ivanov"
}
```

`phone` обязателен и принимается в форматах `+375XXXXXXXXX` или
`80XXXXXXXXX`; сервис нормализует его к `+375XXXXXXXXX` и сохраняет в
Keycloak-атрибуте `phone`. `firstName` и `lastName` необязательны. Валидация:
`username` — 5–20 символов; `firstName`/`lastName` — 3–20 символов без цифр.

Ответ `201`:

```json
{
  "user_id": "b3b0f0f0-..."
}
```

После создания:

- пользователь создаётся с `enabled: true` и `emailVerified: true`;
- тарифная роль не назначается автоматически.

### Профиль

`GET /api/v1/users/me` возвращает данные из Keycloak userinfo:

```json
{
  "sub": "b3b0f0f0-...",
  "email_verified": true,
  "preferred_username": "user",
  "email": "user@example.com",
  "name": "Ivan Ivanov",
  "given_name": "Ivan",
  "family_name": "Ivanov"
}
```

`PUT /api/v1/users/me` принимает только переданные поля:

```json
{
  "username": "new-name",
  "email": "new@example.com",
  "firstName": "Ivan",
  "lastName": "Ivanov"
}
```

Любое из полей можно передать отдельно. При изменении `email` поле
`emailVerified` не сбрасывается.

### Закрытие и восстановление

`PUT /api/v1/users/close/me`:

- ставит `enabled: false`;
- записывает `account_closed_at`;
- завершает все сессии пользователя;
- отправляет письмо о закрытии.

`PUT /api/v1/users/restore/me`:

```json
{
  "username": "user",
  "password": "secret"
}
```

Восстановление доступно только для закрытого аккаунта. Если аккаунт уже
активен — `409`. Если пароль неверный — `401`, аккаунт снова закрывается.

### Смена пароля

```http
PATCH /api/v1/users/set-password
Content-Type: application/json
```

```json
{
  "email": "user@example.com"
}
```

Ответ `202`. Письмо формирует Keycloak через action token
`UPDATE_PASSWORD`. Если email не найден, возвращается `401` — это позволяет
проверять существование аккаунта, поэтому ручку стоит прикрыть rate limit
или gateway.

### Ошибки

Доменные ошибки имеют вид:

```json
{
  "request-id": "6f1c...",
  "path": "/api/v1/users/me",
  "title": "ShowUserError",
  "description": "Invalid access token"
}
```

Основные коды:

| Код | Причина |
|---:|---|
| `401` | нет токена, токен истёк/некорректен, неверные credentials |
| `403` | валидный токен без роли `admin`; попытка снять `admin` |
| `404` | пользователь или роль не найдены |
| `409` | дубликат пользователя; аккаунт уже активен |
| `422` | ошибка валидации тела/параметров |
| `429` | превышен rate limit |
| `500` | ошибка Keycloak/SMTP или внутренняя ошибка |
| `503` | Keycloak недоступен |
| `504` | превышен `APP_TIMEOUT` |

Для `401` в ответе может быть заголовок `WWW-Authenticate: Bearer`.
`403` от проверки роли приходит в стандартном формате FastAPI
(`{"detail": "Forbidden"}`).

### Rate limit

- общий лимит: `100/minute` на пользователя или IP;
- ключ: `user:<sub>`, если пользователь уже извлечён из токена, иначе
  `ip:<host>`;
- хранилище — Redis DB `REDIS_RATE_DB`;
- при недоступности Redis включается in-memory fallback;
- ответ `429` содержит заголовки rate limit.

## GraphQL

URL:

```text
http://localhost:8001/admin/api/graphql
```

GraphiQL открывается без токена. Данные защищены `AdminPermission`: нужен
Bearer-токен пользователя BBAgent с realm-ролью `admin`.

Заголовок:

```text
Authorization: Bearer <access_token>
```

### getUsers

```graphql
query {
  getUsers(offset: 0, limit: 10, isAll: true, isActive: false) {
    totalCount
    hasNextPage
    users {
      id
      username
      email
      emailVerified
      enabled
      firstName
      lastName
    }
  }
}
```

Параметры:

- `offset` — смещение, `>= 0`;
- `limit` — размер страницы, от `1` до `20`, по умолчанию `20`;
- `isAll: true` — все пользователи (значение по умолчанию);
- `isAll: false, isActive: true` — активные (`enabled` и `emailVerified`);
- `isAll: false, isActive: false` — неактивные (закрытые и/или
  неверифицированные).

### getUser

```graphql
query {
  getUser(userId: "USER_ID") {
    id
    username
    email
    emailVerified
    enabled
    firstName
    lastName
  }
}
```

Без admin-токена GraphQL возвращает ошибку доступа, а не данные. Introspection
и IDE при этом доступны без токена. Битый или просроченный токен не ломает
страницу: возвращается `Admin authorization required`.

## Celery

- брокер — RabbitMQ;
- результаты — Redis DB `REDIS_QUEUE_DB`;
- worker и beat — отдельные контейнеры;
- при ошибке — до 3 retry с задержкой 60 секунд, `time_limit=300`.

### Задачи

| Задача | Назначение |
|---|---|
| `celery-send-email-task` | Произвольное HTML-письмо через SMTP |
| `celery-send-set-password-email-task` | Смена пароля через Keycloak action token |
| `celery-delete-disabled-users-task` | Удаление закрытых аккаунтов и уведомления |

### Расписание

| UTC | Задача | Условие |
|---|---|---|
| `02:00` | `celery-delete-disabled-users-task` | аккаунт закрыт более 15 дней |

### Письма

Через Keycloak:

- смена пароля (`UPDATE_PASSWORD`).

Через SMTP:

- назначение роли;
- снятие роли;
- закрытие аккаунта;
- восстановление аккаунта;
- удаление аккаунта администратором;
- удаление закрытого аккаунта по расписанию.

Шаблоны находятся в `backend/app/infrastructure/smtp/templates/`. При
`ENVIRONMENT=test` SMTP-отправка отключается; Keycloak action-письма зависят
от настроек realm и клиента.

### Административные интерфейсы Celery

| Интерфейс | URL |
|---|---|
| Celery tasks | `http://localhost:8001/admin/celery/docs` |
| Celery Beat | `http://localhost:8001/admin/celery-beat/docs` |
| Список задач | `GET /admin/celery/tasks` |
| Результат задачи | `GET /admin/celery/results/{task_id}` |
| Расписание | `GET /admin/celery-beat/schedule` |

Страницы документации открываются без токена, но API-вызовы требуют
admin-токен.

## Жизненный цикл аккаунта

```text
create
  │  enabled=true, emailVerified=true
  ▼
active
  │  admin назначает free/standard/ultima
  │
  ├── close/me ──> enabled=false, account_closed_at=now
  │                  │
  │                  ├── restore/me в течение 15 дней ──> active
  │                  └── 15 дней ──> удаление (02:00 UTC, с письмом)
  │
  └── admin DELETE ──> удаление сразу, с письмом
```

Особенности очистки:

- закрытые удаляются по `account_closed_at`, если он старше 15 дней;
- если атрибута нет, пользователь не удаляется автоматической очисткой;
- закрытые аккаунты без `account_closed_at` также не попадают под очистку.

## Наблюдаемость

- `X-Request-ID` — UUID запроса, возвращается в ответе;
- `X-Process-Time` — время обработки;
- ошибки содержат `request-id` и `path`;
- логи пишутся в stdout, `logs/app.log` и `logs/app.json`;
- в `test` окружении логирование и SMTP отключены;
- healthcheck проверяет только процесс, а не Keycloak/Redis/RabbitMQ.

## Локальная разработка

```bash
cd profile-service/backend
uv sync
```

Для запуска с хоста измените в `backend/.env` адреса контейнеров:

```dotenv
KC_URL=http://localhost:8080
KC_COMPUTER_URL=http://localhost:8080
REDIS_HOST=localhost
RABBITMQ_HOST=localhost
```

API:

```bash
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Celery worker:

```bash
uv run celery -A app.infrastructure.celery.utils:celery_worker worker \
  --loglevel=info --concurrency=2
```

Celery Beat:

```bash
uv run celery -A app.infrastructure.celery.utils:celery_worker beat \
  --loglevel=info
```

Flower:

```bash
uv run celery -A app.infrastructure.celery.utils:celery_worker flower \
  --port=5555
```

Pre-commit:

```bash
uv run pre-commit install
uv run pre-commit run --all-files
```

## Дополнительные профили Compose

```bash
# Flower
docker compose --profile fl up -d celery_flower

# pgAdmin
docker compose --profile pg up -d pgadmin

# RedisInsight
docker compose --profile ri up -d redisinsight
```

Flower использует basic auth из `FLOWER_USER` и `FLOWER_PASSWORD`.
pgAdmin и RedisInsight предназначены для локальной диагностики.

## Тесты

Тесты разделены по маркерам:

| Маркер | Что проверяет | Внешние зависимости |
|---|---|---|
| `unit` | use case’ы с fake-портами | нет |
| `integration` | FastAPI, Dishka, роутеры, GraphQL, Celery mounts с fake Keycloak | нет |

Установка dev-зависимостей:

```bash
cd profile-service/backend
uv sync --group dev
```

Запуск:

```bash
uv run pytest -m unit
uv run pytest -m integration
uv run pytest
```

С покрытием:

```bash
uv run pytest --cov=app --cov-report=term-missing
```

### Как устроены интеграционные тесты

- приложение собирается через `setup_application(container)` с тестовым
  Dishka-контейнером;
- `KeycloakAdmin` и `KeycloakOpenID` заменяются fake-реализациями;
- Celery `send_task` мокается, брокер не нужен;
- rate limit отключается через `app.state.limiter.enabled = False`;
- реальные роутеры, Dishka, use case’ы и адаптеры при этом выполняются.

## Проверки

```bash
cd profile-service
docker compose config
```

```bash
cd profile-service/backend
uv run python -m compileall app
uv run pytest
uv run ruff check app tests
```

```bash
curl -fsS http://localhost:8001/health
```

Smoke-тест:

1. `POST /api/v1/users/create` → `201`;
2. получить access-токен в Keycloak со scope `openid profile`;
3. `GET /api/v1/users/me` с Bearer-токеном → `200`;
4. `PUT /api/v1/users/me` → `204`;
5. `PUT /api/v1/users/close/me` → `204`;
6. `PUT /api/v1/users/restore/me` с username/password → `204`;
7. получить токен пользователя с ролью `admin`;
8. `POST /admin/api/v1/users/{user_id}/roles` → `204`;
9. `DELETE /admin/api/v1/users/{user_id}/roles` → `204`;
10. GraphQL `getUsers` с admin-токеном → данные;
11. `GET /admin/celery/tasks` с admin-токеном → список задач.

## Диагностика

### `ModuleNotFoundError: No module named 'app_'`

В Celery-конфигурации остался старый префикс пакета. Проверьте
`backend/app/infrastructure/celery/utils.py` — в `include` должны быть
модули `app.*`, а не `app_.*`.

### `env file ... not found`

Compose требует корневой `.env`, потому что сервисы используют
`env_file: .env`. Создайте его копией `backend/.env`:

```bash
cp backend/.env .env
```

Флаг `--env-file backend/.env` не заменяет `env_file` и решает только
интерполяцию `${...}` в `docker-compose.yaml`.

### `401` в административном API

Проверьте:

- передан ли `Authorization: Bearer <access_token>`;
- токен не истёк;
- пользователь находится в том же realm, что `KC_REALM`;
- в токене есть realm-роль `admin`.

Страницы `/admin/docs`, `/admin/celery/docs` и
`/admin/celery-beat/docs` открываются без токена, но их API-вызовы защищены.

### `403` при снятии роли

Роль `admin` нельзя снять через API. Снимите её вручную в Keycloak.

### `404` на `/admin/graphql`

Используйте только:

```text
/admin/api/graphql
```

GraphQL смонтирован внутри admin-приложения на `/admin`, его внутренний путь —
`/api/graphql`.

### Ошибка загрузки GraphQL-схемы

Удалите в IDE сохранённый заголовок `Authorization` и загрузите схему заново.
Если introspection работает без токена, а с токеном падает, проверьте формат:

```text
Bearer eyJ...
```

Не должно быть `Bearer Bearer`, кавычек вокруг токена или обрезанного JWT.

### `401` на `/api/v1/users/me`

Проверьте, что токен получен со scope `openid profile`. `/users/me`
использует Keycloak userinfo, которому нужен scope `openid`.

### `invalid_client_credentials` в Keycloak

Проверьте:

```bash
docker compose logs keycloak | grep CLIENT_LOGIN_ERROR
```

Если в логе есть `invalid_client_credentials`, секрет `KC_ADMIN_SECRET` в
`backend/.env` не совпадает с секретом клиента `KC_ADMIN_ID`. Сверьте секрет и
пересоздайте контейнеры:

```bash
docker compose up -d --force-recreate keycloak backend
```

### Keycloak недоступен из backend

В Docker:

```dotenv
KC_URL=http://keycloak:8080
```

С хоста:

```dotenv
KC_URL=http://localhost:8080
```

После изменения `KC_URL` перезапустите backend.

### Письмо не пришло

Проверьте:

- настройки email в realm Keycloak;
- `SMTP_*` в `backend/.env`;
- логи `celery_worker`;
- нужную задачу: `celery-send-set-password-email-task` или
  `celery-send-email-task`;
- что пользователь не был удалён до обработки задачи;
- для action-писем Keycloak — valid redirect URI у клиента.

### `429 Too Many Requests`

Лимит задан на пользователя/IP. Для диагностики используйте
`GET /admin/celery/tasks` или временно измените лимит в конкретной ручке.
Не отключайте rate limit в production.

### Backend unhealthy

```bash
docker compose logs --tail=200 backend
curl -v http://localhost:8001/health
```

Проверьте, что приложение слушает внутренний порт `8000`, а Compose публикует
`${APP_SERVER_PORT}:8000`.

## Ограничения и production-замечания

- Сервис не хранит банковские данные и не выполняет операции по счетам,
  платежам и кредитам. Это ответственность других сервисов BBAgent.
- Сервис не выполняет KYC/AML и проверку бизнеса. Для business banking это
  должен закрывать отдельный onboarding-контур платформы.
- Пользователи хранятся в Keycloak: источник истины — Keycloak, собственной
  реляционной БД у сервиса нет.
- `POST /api/v1/users/create` публичный. Если публичная регистрация BBAgent
  не нужна, закройте ручку авторизацией или gateway.
- `PATCH /api/v1/users/set-password` возвращает `401` для неизвестного email —
  это позволяет перечислять пользователей.
- GraphQL IDE, Swagger UI и страницы документации публичны; данные GraphQL
  защищены admin-токеном.
- Роль `admin` нельзя снять через API, только вручную в Keycloak.
- В Keycloak-клиентах используется `verify=False` — проверка TLS отключена.
  Для production включите проверку сертификатов.
- CORS не настроен. SPA с другого origin не сможет обращаться к API напрямую
  без gateway или дополнительного middleware.
- `GET/POST /api/v1/auth/logout` содержит жёсткий
  `post_logout_redirect_uri=http://localhost:8001/docs`.
- Keycloak запускается в `start-dev`; для production нужен обычный режим,
  внешняя БД и HTTPS.
- Celery worker в dev-контейнере работает под root; для production нужен
  непривилегированный пользователь.
- `celery_beat` не имеет отдельного healthcheck.
- Action-письма Keycloak сейчас используют клиент `KC_ADMIN_ID`. Для
  production лучше использовать отдельный клиент приложения с настроенными
  redirect URI.
- Корневой `.env` содержит секреты и не должен попадать в git. В репозитории
  храните только `.env.example`.
- CI-пайплайн и мониторинг зависимостей не настроены. Перед production
  добавьте автоматический запуск тестов, линтера и проверку уязвимостей.

## Архитектурные решения

- **Keycloak как Identity Provider.** Пользователи, пароли, роли и токены
  хранятся в Keycloak; сервис не дублирует identity-данные в своей БД.
- **Гексагональная архитектура.** Прикладные use case’ы не зависят от
  FastAPI, Keycloak и Celery; интеграции подключаются через порты.
- **OAuth2 Authorization Code и stateless resource server.** Backend не
  выдаёт токены, а проверяет access-токен Keycloak.
- **Realm-роли и административный доступ.** Тарифные роли `free`,
  `standard`, `ultima` и роль `admin` используются как общий контракт
  авторизации BBAgent.
- **REST и GraphQL.** REST покрывает команды и пользовательские сценарии,
  read-only GraphQL — административный просмотр пользователей.
- **Dishka как composition root.** Зависимости собираются в одном контейнере
  и подменяются fake-реализациями в интеграционных тестах.
- **Celery, RabbitMQ и Redis.** Письма и очистка аккаунтов выполняются
  асинхронно; результаты хранятся в Redis.
- **Rate limiting через Redis.** Ограничения применяются на пользователя или
  IP и имеют in-memory fallback.
- **Docker Compose topology.** Backend, Keycloak, PostgreSQL, Redis,
  RabbitMQ, Celery worker/beat и инструменты диагностики запускаются
  отдельными сервисами.
- **Единый формат ошибок.** Доменные ошибки содержат `request-id`, `path`,
  `title` и `description`, что упрощает диагностику в BBAgent.

## Связанные сервисы

- **Keycloak** — источник пользователей, ролей и токенов BBAgent;
- **банковские сервисы BBAgent** — счета, платежи, транзакции, кредитные
  продукты и финансовая аналитика; доверяют access-токенам и ролям;
- **BBAgent web/mobile** — клиенты, которые проходят OAuth2 Authorization
  Code flow и используют API профиля;
- **[backend/README.md](backend/README.md)** — краткая документация backend
  для локальной разработки.
