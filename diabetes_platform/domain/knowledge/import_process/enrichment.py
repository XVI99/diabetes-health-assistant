"""图片关联与可审查的健康术语富化。

这里只处理传入的数据，不读取图片路径、不下载远程图片，也不推断医学关系。
图片字节交给对象存储，工作流后续阶段仅传递受控资源标识和文本元数据。
"""

import mimetypes
import posixpath
import re
from urllib.parse import unquote, urlsplit

# 普通内联图片和引用式图片分别解析；不会把普通网页链接当成图片。
_INLINE = re.compile(
    r"!\[(?P<alt>[^\]\n]*)\]\(\s*(?:<(?P<angle>[^>]+)>|(?P<path>(?:[^\s()]|\([^()]*\))+))(?:\s+[\"'][^\n]*?[\"'])?\s*\)"
)
_REFERENCE = re.compile(r"!\[(?P<alt>[^\]\n]*)\]\[(?P<label>[^\]\n]*)\]")
_SHORTCUT = re.compile(r"!\[(?P<alt>[^\]\n]*)\](?![\[(])")
_DEFINITION = re.compile(r"^\s*\[([^\]]+)\]:\s*(?:<([^>]+)>|(\S+))", re.MULTILINE)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+)$", re.MULTILINE)
_HTML_IMAGE = re.compile(r"<img\b(?P<attributes>[^>]*)>", re.IGNORECASE)


def _mask_code(text):
    """保留字符位置，屏蔽代码围栏和行内代码中的图片示例。"""
    result, opened = [], None
    for line in text.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        if opened:
            result.append(re.sub(r"[^\r\n]", " ", line))
            if (
                marker
                and marker[1][0] == opened[0]
                and len(marker[1]) >= len(opened)
                and not marker[2].strip()
            ):
                opened = None
        elif marker:
            opened = marker[1]
            result.append(re.sub(r"[^\r\n]", " ", line))
        else:
            result.append(line)
    visible = "".join(result)
    return re.sub(
        r"(?<!`)(`+)(?!`)[\s\S]*?(?<!`)\1(?!`)",
        lambda match: re.sub(r"[^\r\n]", " ", match[0]),
        visible,
    )


def _local_path(value):
    """只规范路径字符串；不访问磁盘，也不跟随 URL。"""
    value = unquote(str(value or "")).replace("\\", "/")
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc or value.startswith(("//", "#")):
        return None
    return posixpath.normpath(parsed.path).removeprefix("./")


def _context(text, offset):
    """附近标题与约 200 字正文帮助理解图片；这些内容不代替视觉分析。"""
    headings = list(_HEADING.finditer(text, 0, offset))
    title = headings[-1].group(1).strip() if headings else ""
    body = re.sub(r"\s+", " ", text[max(0, offset - 100) : offset + 100]).strip()
    return (f"章节：{title}\n附近正文：{body}" if title else body)[:240]


def _references(text):
    text = _mask_code(text)
    definitions = {
        match.group(1).strip().casefold(): match.group(2) or match.group(3)
        for match in _DEFINITION.finditer(text)
    }
    found = [
        (
            match.start(),
            match.end(),
            match.group("alt"),
            match.group("angle") or match.group("path"),
        )
        for match in _INLINE.finditer(text)
    ]
    for match in _REFERENCE.finditer(text):
        label = (match.group("label") or match.group("alt")).strip().casefold()
        found.append(
            (match.start(), match.end(), match.group("alt"), definitions.get(label, ""))
        )
    for match in _SHORTCUT.finditer(text):
        label = match.group("alt").strip().casefold()
        if label in definitions:
            found.append(
                (match.start(), match.end(), match.group("alt"), definitions[label])
            )
    for match in _HTML_IMAGE.finditer(text):
        attributes = match.group("attributes")

        def attribute(name, current_attributes=attributes):
            value = re.search(
                rf"(?:^|\s){name}\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
                current_attributes,
                re.IGNORECASE,
            )
            return (
                next((part for part in value.groups() if part is not None), "")
                if value
                else ""
            )

        found.append((match.start(), match.end(), attribute("alt"), attribute("src")))
    return sorted(found)


def inspect_local_image_references(text):
    """返回真实正文中的本地图片目标；空串表示未定义引用，远程图片不计入。"""
    return [
        target
        for _, _, _, target in _references(text)
        if _local_path(target) is not None
    ]


def _safe_alt(text):
    return str(text).replace("[", "（").replace("]", "）").replace("\n", " ").strip()


def _caption_text(text):
    # 视觉模型输出作为普通文本引用，不能生成新的图片引用、HTML或代码围栏。
    table = str.maketrans({"[": "［", "]": "］", "<": "＜", ">": "＞", "`": "｀"})
    return re.sub(r"\s+", " ", text.translate(table)).strip()


async def process_images(pages, images, version_id, blobs, vision=None):
    """存图、生成可选视觉描述、替换引用，返回页、资源清单、警告。

    完整相对路径优先匹配；仅当同名候选唯一时才回退到文件名。
    图片处理可降级，但降级原因必须留给后续审核人员查看。
    """
    output = [dict(page) for page in pages]
    warnings, assets, indexed = [], [], []
    for image in images:
        name = str(
            image.get("name")
            or posixpath.basename(str(image.get("path", "")))
            or "image"
        )
        source_path = _local_path(image.get("path") or name)
        content = image.get("content")
        if not isinstance(content, bytes) or not content:
            warnings.append(f"图片 {name} 缺少有效字节，未保存；请核对原文。")
            continue
        media_type = (
            image.get("media_type")
            or mimetypes.guess_type(name)[0]
            or "application/octet-stream"
        )
        try:
            key = await blobs.put(content, media_type)
        except Exception:  # noqa: BLE001 - 对象存储适配器失败必须转为无凭据的审核警告。
            # 不把存储 SDK 异常暴露给工作流产物，避免其中携带凭据或远端地址。
            warnings.append(f"图片 {name} 保存失败；该图片不可用于发布。")
            continue
        asset = {
            "kind": "image",
            "key": key,
            "name": name,
            "page": image.get("page"),
            "media_type": media_type,
            "source_path": source_path,
            "url": f"/api/knowledge/versions/{version_id}/assets/{key}",
            "caption": "",
            "caption_status": "not_configured",
            "context": "",
            "referenced": False,
            "bbox": image.get("bbox"),
            "source_block_id": image.get("source_block_id"),
            "original_caption": image.get("original_caption", ""),
            "role": image.get("role", "figure"),
        }
        assets.append(asset)
        # 字节只在本方法局部保留，不写入返回值或共享状态。
        indexed.append((asset, content))

    references = []
    for page_index, page in enumerate(output):
        text = str(page.get("text") or "")
        for start, end, alt, target in _references(text):
            path = _local_path(target)
            if path is None:
                continue  # 远程图片保持原链接，绝不自动抓取。
            if not target:
                warnings.append(
                    f"第 {page.get('page') or page_index + 1} 页存在未定义的图片引用。"
                )
                continue
            exact = [entry for entry in indexed if entry[0]["source_path"] == path]
            # PDF 的同名资源可由明确页号进一步区分；同页仍不唯一就拒绝关联。
            if len(exact) > 1 and page.get("page") is not None:
                exact = [entry for entry in exact if entry[0]["page"] == page["page"]]
            candidates = exact or [
                entry
                for entry in indexed
                if posixpath.basename(entry[0]["source_path"] or "")
                == posixpath.basename(path)
            ]
            if len(candidates) != 1:
                reason = (
                    "有多个同名候选，未自动关联"
                    if candidates
                    else "没有随文提供，未自动下载"
                )
                warnings.append(f"图片引用 {target} {reason}；请核对原文。")
                continue
            asset, _ = candidates[0]
            asset["referenced"] = True
            if not asset["context"]:
                asset["context"] = _context(text, start)
            references.append((page_index, start, end, alt, asset))

    # pypdf只能提供“该页包含这张图”，无法提供Markdown中的准确插入位置。
    appended = []
    for asset, _ in indexed:
        if asset["referenced"]:
            continue
        matches = [
            (index, page)
            for index, page in enumerate(output)
            if page.get("parser") == "pypdf"
            and page.get("page") == asset["page"]
            and asset["page"] is not None
        ]
        if len(matches) == 1:
            page_index, page = matches[0]
            asset["context"] = _context(
                str(page.get("text") or ""), len(str(page.get("text") or ""))
            )
            asset["referenced"] = True
            appended.append((page_index, asset))
            warnings.append(
                f"图片 {asset['name']} 仅能定位到第 {asset['page']} 页，附图位置不精确，发布前须核对。"
            )
        else:
            warnings.append(
                f"图片 {asset['name']} 未能与正文引用关联，已保存但不会自动加入正文。"
            )

    enabled = vision is not None and getattr(vision, "enabled", True)
    for asset, content in indexed:
        if not enabled:
            warnings.append(
                f"图片 {asset['name']} 未配置视觉模型，未生成图片语义描述；OCR文字不视为图片描述。"
            )
            continue
        try:
            caption = await vision.describe(
                content, asset["media_type"], asset["context"]
            )
            if (
                not isinstance(caption, str)
                or not caption.strip()
                or len(caption) > 1200
            ):
                raise ValueError("图片描述格式不合格")
            asset["caption"] = caption.strip()
            asset["caption_status"] = "generated"
        except Exception:  # noqa: BLE001 - 第三方视觉适配器失败允许降级，保留明确状态供审核。
            asset["caption_status"] = "failed"
            warnings.append(
                f"图片 {asset['name']} 视觉描述失败；图片已保存，请人工核对。"
            )

    # 从右往左替换，前面引用的位置不会因后面替换而变化。
    for page_index, start, end, alt, asset in sorted(
        references, key=lambda entry: (entry[0], entry[1]), reverse=True
    ):
        label = _safe_alt(alt) or _safe_alt(asset["name"])
        replacement = f"![{label}]({asset['url']})"
        if asset["caption"]:
            replacement += f"\n\n> 图片辅助描述（模型生成，待审核）：{_caption_text(asset['caption'])}\n"
        text = str(output[page_index].get("text") or "")
        output[page_index]["text"] = text[:start] + replacement + text[end:]
    for page_index, asset in appended:
        output[page_index]["text"] += (
            f"\n\n附图（仅按页关联，原文位置未恢复）：\n![{_safe_alt(asset['name'])}]({asset['url']})"
        )
        if asset["caption"]:
            output[page_index]["text"] += (
                f"\n\n> 图片辅助描述（模型生成，待审核）：{_caption_text(asset['caption'])}\n"
            )
    return output, assets, list(dict.fromkeys(warnings))


# 这是小型可审查词表，不声称覆盖完整医学术语；别名只归一名称，不推断实体关系。
_TERMS = (
    ("糖尿病", "糖尿病", "disease", "疾病基础"),
    ("2型糖尿病", "2型糖尿病", "disease", "疾病基础"),
    ("糖化血红蛋白", "糖化血红蛋白", "test", "筛查检查"),
    ("HbA1c", "糖化血红蛋白", "test", "筛查检查"),
    ("空腹血糖", "空腹血糖", "test", "筛查检查"),
    ("FPG", "空腹血糖", "test", "筛查检查"),
    ("口服葡萄糖耐量试验", "口服葡萄糖耐量试验", "test", "筛查检查"),
    ("OGTT", "口服葡萄糖耐量试验", "test", "筛查检查"),
    ("筛查", "筛查", "care_process", "筛查检查"),
    ("饮食", "饮食管理", "behavior", "饮食管理"),
    ("膳食", "饮食管理", "behavior", "饮食管理"),
    ("运动", "身体活动", "behavior", "活动管理"),
    ("身体活动", "身体活动", "behavior", "活动管理"),
    ("行走困难", "行走困难", "symptom", "活动管理"),
    ("随访", "随访", "care_process", "随访管理"),
    ("问卷", "问卷", "instrument", "问卷解释"),
    ("BMI", "体质指数", "indicator", "危险因素"),
    ("体质指数", "体质指数", "indicator", "危险因素"),
    ("高血压", "高血压", "condition", "危险因素"),
    ("吸烟", "吸烟", "behavior", "危险因素"),
    ("并发症", "并发症", "condition", "并发症知识"),
    ("视网膜病变", "视网膜病变", "condition", "并发症知识"),
    ("糖尿病足", "糖尿病足", "condition", "并发症知识"),
)


def enrich_topics(chunks, category):
    """逐切片保留原文证据；分类是上传元数据，不会被冒充为抽取出的医学结论。"""
    topics, terms = [], []
    for chunk in chunks:
        text = str(chunk.get("text") or "")
        # 图片生成描述待人工审核，不能反过来冒充“原文出现了某术语”的证据。
        searchable = re.sub(
            r"^> 图片辅助描述（模型生成，待审核）：.*$", "", text, flags=re.MULTILINE
        )
        chunk_topics, chunk_terms = [], []
        for alias, canonical, kind, topic in _TERMS:
            # 英文缩写设单词边界，避免把FPG/HbA1c误匹配进更长英文标识。
            pattern = (
                rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])"
                if alias.isascii()
                else re.escape(alias)
            )
            match = re.search(pattern, searchable, re.IGNORECASE)
            if match is None:
                continue
            evidence = match.group(0)
            term = {
                "name": evidence,
                "canonical": canonical,
                "kind": kind,
                "evidence": evidence,
            }
            chunk_terms.append(term)
            if term not in terms:
                terms.append(term)
            if topic not in chunk_topics:
                chunk_topics.append(topic)
            if topic not in topics:
                topics.append(topic)
        chunk["topics"], chunk["terms"] = chunk_topics, chunk_terms
    return {
        "method": "curated_dictionary",
        "category": category,
        "topics": topics,
        "terms": terms,
    }
