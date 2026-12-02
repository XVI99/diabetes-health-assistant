# 模块说明：二进制大对象（Blob）存储——上传文档的本地/远端双模式存取。
# 配置了 MinIO 就存对象存储，否则退化为本地磁盘目录；上层（入库流水线）不感知差异，只拿到/传入一个 key。

import asyncio  # 标准库：to_thread 把同步 IO 放线程池，不阻塞 FastAPI 事件循环
import io  # 标准库：BytesIO 把字节包装成文件对象供 MinIO SDK 读取
from uuid import uuid4  # 标准库：生成全局唯一对象 key

from diabetes_platform.core.errors import (
    AppError,  # 项目自定义应用异常（携带 HTTP 状态码）
)


class BlobStore:  # 对象存储门面：put 存 / get 取，本地磁盘与 MinIO 二选一
    def __init__(self, settings):  # settings：核心配置（upload_dir 与 minio_* 系列）
        self.legacy_root = (
            settings.upload_dir
        )  # 兼容早期未分桶的公共资料目录，只读回退。
        self.root = (
            settings.upload_dir / settings.minio_bucket
        )  # 本地模式同样按桶隔离。
        self.root.mkdir(parents=True, exist_ok=True)  # 确保目录存在（首次运行自动建）
        self.bucket = settings.minio_bucket  # 公共资料桶（默认 public-knowledge）
        self.legacy_bucket = settings.minio_legacy_bucket
        self.remote = None  # 远端客户端：None 表示走本地磁盘模式
        if settings.minio_endpoint:  # 配置了 MinIO 地址才启用远端模式
            from minio import (
                Minio,  # 函数内延迟导入：没装 minio 也不影响本地模式使用本模块
            )

            self.remote = Minio(  # 创建 MinIO 客户端
                settings.minio_endpoint,  # 服务地址 host:port
                access_key=settings.minio_access_key,  # 访问密钥
                secret_key=settings.minio_secret_key,  # 秘密密钥
                secure=settings.minio_secure,  # 是否 TLS
            )

    async def put(
        self, content, media_type="application/octet-stream"
    ):  # 存入一段字节，返回对象 key
        key = uuid4().hex  # key = UUID 的 32 位十六进制（无连字符）——不可猜测、无冲突
        if self.remote is not None:  # 远端模式

            def upload():  # 同步上传函数（放线程池执行）
                if not self.remote.bucket_exists(self.bucket):  # 桶不存在则先建桶
                    self.remote.make_bucket(self.bucket)  # 创建桶（仅首次需要）
                # put_object 要求文件对象+长度：BytesIO 包住字节，content_type 记录 MIME 类型
                self.remote.put_object(
                    self.bucket,
                    key,
                    io.BytesIO(content),
                    len(content),
                    content_type=media_type,
                )

            await asyncio.to_thread(upload)  # 阻塞网络 IO 放线程池
        else:  # 本地模式：直接写文件，同样放线程池（磁盘 IO 也不该阻塞事件循环）
            await asyncio.to_thread(
                (self.root / key).write_bytes, content
            )  # 路径 = root/key
        return key  # 返回 key 给调用方存进任务/版本记录（后续凭 key 取回）

    async def get(self, key):  # 凭 key 取回字节内容
        # key 严格白名单校验：必须恰好 32 个小写十六进制字符——防路径穿越（../）、防注入桶名之外的怪异 key
        if len(key) != 32 or any(char not in "0123456789abcdef" for char in key):
            raise AppError(
                "非法对象标识", 422
            )  # 不合格 key 直接 422，绝不拿去拼路径/调远端
        if self.remote is not None:  # 远端模式

            def download():  # 同步下载函数（放线程池执行）
                from minio.error import S3Error

                try:
                    response = self.remote.get_object(self.bucket, key)
                except S3Error as error:
                    # 已有公共资料只读兼容；绝不回退到个人资料桶。
                    if (
                        error.code not in {"NoSuchKey", "NoSuchBucket"}
                        or not self.legacy_bucket
                        or self.legacy_bucket == self.bucket
                    ):
                        raise
                    response = self.remote.get_object(self.legacy_bucket, key)
                try:
                    return response.read(
                        8 * 1024 * 1024 + 1
                    )  # 多读 1 字节：若真读到 8MB+1 说明超限，配合下方检查
                finally:
                    response.close()  # 关闭数据流
                    response.release_conn()  # 归还 HTTP 连接（MinIO SDK 要求显式释放，否则连接泄漏）

            value = await asyncio.to_thread(download)  # 线程池执行下载
        else:  # 本地模式：读文件（key 已校验，拼接路径安全）
            path = self.root / key
            if not path.is_file():
                path = self.legacy_root / key
            value = await asyncio.to_thread(path.read_bytes)  # 线程池执行磁盘 IO
        if (
            len(value) > 8 * 1024 * 1024
        ):  # 尺寸硬限制：8MB（与上面"多读 1 字节"配合精确判定超限）
            raise AppError("对象大小超出限制", 413)  # 413 Payload Too Large
        return value  # 返回对象字节内容
