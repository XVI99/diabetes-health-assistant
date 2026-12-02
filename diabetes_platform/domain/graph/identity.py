# 第6阶段实现；对应讲解见 doc/06 阶段教程。
"""Stable entity identity shared by persistence and graph responses."""

from uuid import NAMESPACE_URL, uuid5


def entity_id(entity):
    return str(uuid5(NAMESPACE_URL, entity["kind"] + ":" + entity["name"].casefold()))
