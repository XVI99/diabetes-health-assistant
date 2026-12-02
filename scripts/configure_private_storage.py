"""Provision only the two selected buckets; never drop or publish legacy objects."""

from dotenv import set_key
from minio import Minio

from diabetes_platform.core.config import ROOT, Settings


def main():
    settings = Settings()
    if not settings.minio_endpoint:
        raise SystemExit("请先配置MinIO；离线测试可使用本地加密存储，无需运行此脚本")
    client = Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=settings.minio_secure,
    )
    buckets = ("public-knowledge", "private-health-data")
    for name in buckets:
        if not client.bucket_exists(name):
            client.make_bucket(name)
        # These are dedicated application buckets, not anonymous file hosting.
        client.delete_bucket_policy(name)
    # Keep the old configured public bucket as read-only fallback for existing asset IDs.
    env = ROOT / ".env"
    if settings.minio_bucket not in buckets:
        set_key(env, "MINIO_LEGACY_BUCKET", settings.minio_bucket)
    set_key(env, "MINIO_BUCKET", buckets[0])
    set_key(env, "MINIO_PRIVATE_BUCKET", buckets[1])
    if not settings.private_key_service_url:
        set_key(env, "PRIVATE_KEY_SERVICE_URL", "http://127.0.0.1:18120")
    print("双桶已创建并移除匿名桶策略；旧对象未移动或删除。重启应用后生效。")
    print("密钥服务需另外启动；生产部署应分配仅能访问各自桶的存储账号。")


if __name__ == "__main__":
    main()
