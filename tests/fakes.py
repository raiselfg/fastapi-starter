import json

from app.core.config import Settings


def make_settings(**overrides) -> Settings:
    values = dict(
        app_env="development",
        postgres_host="localhost",
        postgres_port=5432,
        postgres_user="test",
        postgres_password="test",
        postgres_db="test",
        redis_host="127.0.0.1",
        redis_port=6379,
        redis_password="test",
        s3_access_key="test-access-key",
        s3_secret_key="test-secret-key",
        s3_region="eu-central-1",
        s3_bucket="test-bucket",
        s3_endpoint_url="http://127.0.0.1:9000",
        allowed_origins=["https://app.example.com"],
        allowed_hosts=["api.example.com", "localhost", "127.0.0.1"],
        allow_insecure_cookies=False,
        session_ttl_seconds=2592000,
        is_registration_disabled=False,
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


def settings_to_env(settings: Settings) -> dict[str, str]:
    env: dict[str, str] = {}
    for name in Settings.model_fields:
        value = getattr(settings, name)
        if isinstance(value, bool):
            env[name.upper()] = str(value).lower()
        elif isinstance(value, list):
            env[name.upper()] = json.dumps(value)
        else:
            env[name.upper()] = str(value)
    return env
