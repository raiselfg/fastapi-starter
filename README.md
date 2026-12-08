# Деплой в Dokploy

## Сборка и контейнер

- **Build Type:** `Dockerfile`
- **Container Port:** `8000`
- **Порты на хост:** не публиковать `8000` наружу — доступ только через Traefik и внутреннюю сеть Docker (`--forwarded-allow-ips='*'` доверяет заголовкам прокси внутри изолированной сети)
- **Healthcheck:** встроен в `Dockerfile` (`GET /ready`, каждые `15s`, timeout `5s`, start period `15s`)
- **Миграции:** запускаются автоматически при старте контейнера (`alembic upgrade head`) с блокировкой `pg_advisory_lock`

## Переменные окружения

### Build-time (Build Args)

Не требуются.

### Runtime (Environment)

| Переменная | Обязательна | Пример для production | Примечание |
| --- | --- | --- | --- |
| `APP_ENV` | да | `production` | Отключает `/docs`, `/redoc`, `/openapi.json`, включает JSON-логи и строгую валидацию |
| `IS_REGISTRATION_DISABLED` | да | `true` | Для создания первого пользователя временно ставьте `false`, затем переключите на `true` |
| `POSTGRES_HOST` | да | `postgres` | Имя сервиса PostgreSQL во внутренней сети Docker |
| `POSTGRES_PORT` | да | `5432` | Порт PostgreSQL |
| `POSTGRES_USER` | да | `app` | Пользователь БД |
| `POSTGRES_PASSWORD` | да | `strong-password` | Пароль БД |
| `POSTGRES_DB` | да | `app` | Имя БД |
| `RUSTFS_ACCESS_KEY` | да | `access-key` | Ключ доступа S3 / RustFS |
| `RUSTFS_SECRET_KEY` | да | `secret-key` | Секретный ключ S3 / RustFS |
| `RUSTFS_REGION` | да | `eu-central-1` | Регион бакета |
| `S3_BUCKET` | да | `public` | Имя бакета |
| `S3_ENDPOINT_URL` | да | `http://rustfs:9000` | Внутренний Docker-адрес S3 / RustFS для `boto3` |
| `ALLOWED_ORIGINS` | да | `["https://admin.example.com"]` | JSON-массив доверенных origin админки (не должен быть пустым в `production`) |
| `ALLOWED_HOSTS` | да | `["api.example.com","api","127.0.0.1"]` | JSON-массив разрешённых `Host`: внешний домен API, внутреннее имя Docker-сервиса для Next.js и `127.0.0.1` для `HEALTHCHECK`; `*` в `production` запрещён |
| `SESSION_TTL_SECONDS` | да | `2592000` | Время жизни сессии в секундах (30 дней) |
| `ALLOW_INSECURE_COOKIES` | да | `false` | В `production` обязательно `false` (включает `__Host-session` и `Secure`) |
| `LOG_LEVEL` | нет | `INFO` | `DEBUG`, `INFO`, `WARNING` или `ERROR` (по умолчанию `INFO`) |
| `WEB_REVALIDATE_URL` | нет | `http://site:3000/api/revalidate` | Внутренний Docker URL Next.js для сброса кэша; задаётся только в паре с `WEB_REVALIDATE_SECRET` |
| `WEB_REVALIDATE_SECRET` | нет | `shared-random-secret` | Должен совпадать с `REVALIDATE_SECRET` в сервисе сайта; задаётся только в паре с `WEB_REVALIDATE_URL` |

## Домены и cookies

- API и админка должны работать по **HTTPS** на **одном корневом домене** (например, `api.example.com` и `admin.example.com`): используются cookie `__Host-session` с `SameSite=Lax` и проверка `Sec-Fetch-Site: same-site` + `Origin` в `CsrfMiddleware`.
- Публичный бакет RustFS (`media.example.com`) выносите на отдельный поддомен, чтобы загруженные файлы не делили origin и cookies с админкой.
- Для Next.js внутри Dokploy задавайте внутренний адрес `http://<service-name>:8000/api/v1` и не забудьте добавить `<service-name>` в `ALLOWED_HOSTS`.

## Настройка Traefik в Dokploy

Вынесите ограничения размера тела запроса и rate limiting на уровень Traefik (динамическая конфигурация Dokploy или labels сервиса). В самом FastAPI уже включён `GZipMiddleware` (`minimum_size=500`), поэтому добавлять `compress` middleware в Traefik для роутера API не нужно.

Пример динамической конфигурации Traefik (замените `api.example.com` и имя сервиса `api-service` на ваши):

```yaml
http:
  middlewares:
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
        - api-rate-limit
        - api-body-default
      service: api-service
      priority: 10
```

## Первичная регистрация администратора

1. При первом запуске задайте `IS_REGISTRATION_DISABLED=false`.
2. Создайте учётную запись через `POST https://api.example.com/api/v1/auth/register` (пароль от 8 до 128 символов).
3. Переключите `IS_REGISTRATION_DISABLED=true` и перезапустите сервис (Redeploy).
