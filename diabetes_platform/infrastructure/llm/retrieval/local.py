"""A transparent first-stage lexical retriever, not semantic vector search."""

import json


def tokens(text):
    text = "".join(text.lower().split())
    result = set()
    for index in range(len(text) - 1):
        result.add(text[index : index + 2])
    return result


def relevance(item):
    return item["score"]


class LocalKnowledge:
    def __init__(self, path):
        self.documents = json.loads(path.read_text(encoding="utf-8"))

    def retrieve(self, question, limit=3):
        query_tokens = tokens(question)
        candidates = []
        for document in self.documents:
            document_tokens = tokens(document["title"] + document["text"])
            score = len(query_tokens & document_tokens)
            if score > 0:
                candidates.append({**document, "score": score})
        candidates.sort(key=relevance, reverse=True)
        return candidates[:limit]