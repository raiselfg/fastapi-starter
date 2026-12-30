import io
from unittest.mock import Mock, patch

from app.db.s3 import S3Client, create_s3
from tests.fakes import make_settings


def test_create_s3_uses_settings():
    settings = make_settings(
        s3_endpoint_url="http://s3.internal:9000",
        s3_region="us-east-1",
        s3_access_key="access-key",
        s3_secret_key="secret-key",
    )
    raw = Mock()
    raw_health = Mock()
    with patch("app.db.s3.boto3.Session") as session_cls:
        session_cls.return_value.client.side_effect = [raw, raw_health]
        wrapper = create_s3(settings)

    assert isinstance(wrapper, S3Client)
    assert wrapper._client is raw
    assert wrapper._health_client is raw_health
    session_cls.assert_called_once_with()
    assert session_cls.return_value.client.call_count == 2
    main_call, health_call = session_cls.return_value.client.call_args_list
    for call in (main_call, health_call):
        assert call.args == ("s3",)
        assert call.kwargs["endpoint_url"] == "http://s3.internal:9000"
        assert call.kwargs["region_name"] == "us-east-1"
        assert call.kwargs["aws_access_key_id"] == "access-key"
        assert call.kwargs["aws_secret_access_key"] == "secret-key"
        assert call.kwargs["config"].signature_version == "s3v4"
        assert call.kwargs["config"].s3 == {"addressing_style": "path"}
    main_config = main_call.kwargs["config"]
    assert main_config.max_pool_connections == 32
    assert main_config.connect_timeout == 5
    assert main_config.read_timeout == 30
    assert main_config.retries == {"mode": "standard", "total_max_attempts": 3}
    health_config = health_call.kwargs["config"]
    assert health_config.max_pool_connections == 4
    assert health_config.connect_timeout == 2
    assert health_config.read_timeout == 2
    assert health_config.retries == {"mode": "standard", "total_max_attempts": 1}


async def test_upload_delete_head_bucket_and_close():
    raw = Mock()
    raw_health = Mock()
    client = S3Client(raw, raw_health)
    source = io.BytesIO(b"data")

    await client.upload(source, "b", "k.webp", extra_args={"ContentType": "image/webp"})
    raw.upload_fileobj.assert_called_once_with(
        source,
        "b",
        "k.webp",
        ExtraArgs={"ContentType": "image/webp"},
    )

    raw.upload_fileobj.reset_mock()
    await client.upload(source, "b", "k.pdf")
    raw.upload_fileobj.assert_called_once_with(source, "b", "k.pdf", ExtraArgs=None)

    await client.delete("b", "k")
    raw.delete_object.assert_called_once_with(Bucket="b", Key="k")
    raw_health.upload_fileobj.assert_not_called()
    raw_health.delete_object.assert_not_called()

    await client.head_bucket("b")
    raw_health.head_bucket.assert_called_once_with(Bucket="b")
    raw.head_bucket.assert_not_called()

    client.close()
    raw.close.assert_called_once_with()
    raw_health.close.assert_called_once_with()
