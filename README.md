# FastAPI Starter

## Локальный запуск и тесты

1. Создайте `.env` из примера:
   ```bash
   cp .env.example .env
   ```
2. Поднимите PostgreSQL, Redis и RustFS:
   ```bash
   docker compose up -d
   ```
   Затем откройте консоль RustFS на `http://127.0.0.1:9001`, войдите с `S3_ACCESS_KEY` / `S3_SECRET_KEY` и создайте бакет `S3_BUCKET` (подробнее — ниже).
3. Установите зависимости, примените миграции и запустите сервер:
   ```bash
   uv sync
   uv run alembic upgrade head
   uv run uvicorn app.main:app --reload
   ```
4. Проверки и тесты:
   ```bash
   uv run ruff check .
   uv run pytest -q
   ```
   Интеграционные тесты запускаются только против отдельной тестовой БД через `AUTH_TEST_DATABASE_URL` (опционально `AUTH_TEST_REDIS_HOST`, `AUTH_TEST_REDIS_PORT`, `AUTH_TEST_REDIS_PASSWORD`, по умолчанию пароль `auth`):
   ```bash
   AUTH_TEST_DATABASE_URL=postgresql+asyncpg://auth:auth@127.0.0.1:5432/auth_test uv run pytest -q
   ```

## Деплой в Dokploy

### Сборка и контейнер

- **Build Type:** `Dockerfile`
- **Container Port:** `8000`
- **Порты на хост:** не публиковать `8000` наружу — доступ только через Traefik и внутреннюю сеть Docker (`--forwarded-allow-ips='*'` доверяет заголовкам прокси внутри изолированной сети)
- **Healthcheck:** встроен в `Dockerfile` (`GET /health`, каждые `15s`, timeout `5s`, start period `15s`; проверяет PostgreSQL, Redis и доступность бакета S3 — ключи `database`, `redis`, `s3` в `checks`)
- **Миграции:** запускаются автоматически при старте контейнера (`alembic upgrade head`) с транзакционной блокировкой `pg_advisory_xact_lock`

### Переменные окружения

#### Build-time (Build Args)

Не требуются.

#### Runtime (Environment)

Все переменные обязательны — при отсутствии или пустом значении любой из них приложение не запустится.

| Переменная | Обязательна | Пример для production | Примечание |
| --- | --- | --- | --- |
| `APP_ENV` | да | `production` | В `production` отключает `/docs`, `/redoc`, `/openapi.json` |
| `IS_REGISTRATION_DISABLED` | да | `true` | Для создания первого пользователя временно ставьте `false`, затем переключите на `true` |
| `POSTGRES_HOST` | да | `postgres` | Имя сервиса PostgreSQL во внутренней сети Docker |
| `POSTGRES_PORT` | да | `5432` | Порт PostgreSQL (`1..65535`) |
| `POSTGRES_USER` | да | `app` | Пользователь БД |
| `POSTGRES_PASSWORD` | да | `strong-password` | Пароль БД |
| `POSTGRES_DB` | да | `app` | Имя БД |
| `REDIS_HOST` | да | `redis` | Имя сервиса Redis во внутренней сети Docker |
| `REDIS_PORT` | да | `6379` | Порт Redis (`1..65535`) |
| `REDIS_PASSWORD` | да | `strong-password` | Пароль Redis |
| `S3_ACCESS_KEY` | да | `access-key` | Ключ доступа S3-совместимого хранилища (RustFS, MinIO, R2, AWS S3) |
| `S3_SECRET_KEY` | да | `secret-key` | Секретный ключ S3-совместимого хранилища |
| `S3_REGION` | да | `eu-central-1` | Регион бакета |
| `S3_BUCKET` | да | `public` | Имя бакета |
| `S3_ENDPOINT_URL` | да | `http://rustfs:9000` | Внутренний URL S3-хранилища для `boto3` |
| `ALLOWED_ORIGINS` | да | `["https://admin.example.com"]` | JSON-массив доверенных origin (в `production` указывайте реальные домены фронтенда и админки) |
| `ALLOWED_HOSTS` | да | `["api.example.com","api","127.0.0.1"]` | JSON-массив разрешённых `Host`: внешний домен API, внутреннее имя Docker-сервиса и `127.0.0.1` для `HEALTHCHECK` (в `production` не рекомендуется использовать `*`) |
| `SESSION_TTL_SECONDS` | да | `2592000` | Время жизни сессии в секундах (30 дней) |
| `ALLOW_INSECURE_COOKIES` | да | `false` | В `production` ставьте `false` (включает `__Host-session` и `Secure`) |

### Локальное хранилище S3 (RustFS)

После `docker compose up -d` откройте консоль RustFS на `http://127.0.0.1:9001`, войдите с `S3_ACCESS_KEY` / `S3_SECRET_KEY` и создайте бакет с именем из `S3_BUCKET` — без него `GET /health` будет возвращать `503` (`s3: error`), а `POST /api/v1/media` завершится ошибкой.

### Домены и cookies

- API и админка должны работать по **HTTPS** на **одном корневом домене** (например, `api.example.com` и `admin.example.com`): используются cookie `__Host-session` с `SameSite=Lax`.
- Публичный бакет S3/RustFS (`media.example.com`) выносите на отдельный поддомен, чтобы загруженные файлы не делили origin и cookies с админкой.
- Для SSR-фронта внутри Dokploy задавайте внутренний адрес `http://<service-name>:8000/api/v1` и не забудьте добавить `<service-name>` в `ALLOWED_HOSTS`.

### Настройка Traefik в Dokploy

Ограничения размера тела запроса, rate limiting и HSTS удобно выносить на уровень Traefik (динамическая конфигурация Dokploy или labels сервиса). В самом FastAPI уже включён `GZipMiddleware` (`minimum_size=500`), поэтому добавлять `compress` middleware в Traefik для роутера API не нужно.

Пример динамической конфигурации Traefik (замените `api.example.com` и имя сервиса `api-service` на ваши):

```yaml
http:
  middlewares:
    api-hsts:
      headers:
        stsSeconds: 31536000
        stsIncludeSubdomains: true

    api-rate-limit:
      rateLimit:
        average: 60
        burst: 120
        period: 1m

    api-auth-rate-limit:
      rateLimit:
        average: 5
        burst: 10
        period: 1m

    api-body-default:
      buffering:
        maxRequestBodyBytes: 1048576

    api-body-media:
      buffering:
        maxRequestBodyBytes: 15728640

  routers:
    api-auth:
      rule: "Host(`api.example.com`) && (PathPrefix(`/api/v1/auth/login`) || PathPrefix(`/api/v1/auth/register`))"
      entryPoints:
        - websecure
      tls:
        certResolver: letsencrypt
      middlewares:
        - api-hsts
        - api-auth-rate-limit
        - api-body-default
      service: api-service
      priority: 100

    api-media:
      rule: "Host(`api.example.com`) && PathPrefix(`/api/v1/media`)"
      entryPoints:
        - websecure
      tls:
        certResolver: letsencrypt
      middlewares:
        - api-hsts
        - api-rate-limit
        - api-body-media
      service: api-service
      priority: 90

    api-default:
      rule: "Host(`api.example.com`)"
      entryPoints:
        - websecure
      tls:
        certResolver: letsencrypt
      middlewares:
        - api-hsts
        - api-rate-limit
        - api-body-default
      service: api-service
      priority: 10
```

### Первичная регистрация администратора

1. При первом запуске задайте `IS_REGISTRATION_DISABLED=false`.
2. Создайте учётную запись запросом `POST https://api.example.com/api/v1/auth/register` (пароль от 8 до 128 символов, логин регистрозависимый). В `development` для этого также доступен Swagger (`/docs`), а в `production` он отключён.
3. Переключите `IS_REGISTRATION_DISABLED=true` и перезапустите сервис (Redeploy).
