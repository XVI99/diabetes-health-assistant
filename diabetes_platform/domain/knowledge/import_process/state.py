"""节点共享的数据契约。total=False允许节点逐步补充字段，不代表免除运行时校验。"""

from typing import TypedDict

NODE_LABELS = {
    "validate": "输入校验",
    "parse": "文档解析",
    "images": "图片关联",
    "chunk": "章节切分",
    "topics": "健康主题标注",
    "embed": "向量生成",
    "index": "索引写入",
    "quality": "质量检查",
    "persist": "保存待审核版本",
}


class ImportState(TypedDict, total=False):
    task_id: str
    version_id: str
    request: dict
    remote: dict | None
    pages: list[dict]
    images: list[dict]  # 仅内存中的原始字节；产物序列化时只输出清单。
    assets: list[dict]
    chunks: list[dict]
    topics: dict
    prepared: list[dict]  # 模型向量只在内存传递，不作为页面文本或日志输出。
    index: dict
    warnings: list[str]
    quality: dict
    report: dict
    pdf: dict
