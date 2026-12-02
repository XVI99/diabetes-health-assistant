"""A transparent first-stage lexical retriever, not semantic vector search."""
# 模块说明：透明的第一阶段"词法检索器"（基于字符匹配打分），不是语义向量检索。
# 优点：无需模型、结果可解释（分数就是命中字符对的数量）；局限：不懂同义词。

import json  # 标准库：读取知识库 JSON 文件


def tokens(text):  # 把文本转成"相邻双字符"（bigram）集合，作为最小匹配单元
    text = "".join(text.lower().split())  # 全部转小写并去掉所有空白，消除大小写与空格干扰
    result = set()  # 用集合去重：同一字符对只算一次
    for index in range(len(text) - 1):  # 从第一个字符遍历到倒数第二个字符
        result.add(text[index : index + 2])  # 截取相邻两个字符组成 bigram（如 "血糖" -> {"血糖"}）
    return result  # 返回该文本的全部 bigram 集合


def relevance(item):  # 排序用的打分函数：取出候选条目的匹配分
    return item["score"]


class LocalKnowledge:  # 本地知识库：加载 JSON 知识条目并按问题检索最相关的若干条
    def __init__(self, path):  # path：知识库文件路径（如 data/knowledge.json）
        self.documents = json.loads(path.read_text(encoding="utf-8"))  # 一次性读入全部知识条目到内存

    def retrieve(self, question, limit=3):  # 检索：返回与 question 最相关的至多 limit 条（默认3条）
        query_tokens = tokens(question)  # 把用户问题转成 bigram 集合
        candidates = []  # 收集有匹配分的候选条目
        for document in self.documents:  # 逐条遍历知识库
            document_tokens = tokens(document["title"] + document["text"])  # 标题与正文拼接后转 bigram 集合
            score = len(query_tokens & document_tokens)  # 交集大小 = 命中的相同 bigram 数，作为相关性分数
            if score > 0:  # 只要至少命中一个字符对，才进入候选
                candidates.append({**document, "score": score})  # 复制原条目并附上分数
        candidates.sort(key=relevance, reverse=True)  # 按分数从高到低排序
        return candidates[:limit]  # 截取前 limit 条返回，供上层（如 LLM 提示词）引用