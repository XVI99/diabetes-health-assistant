# 第6阶段实现；对应讲解见 doc/06 阶段教程。
"""Operator-only initialization against explicitly configured Neo4j."""

import asyncio

from diabetes_platform.infrastructure.graph.neo4j import CONSTRAINTS, Neo4jGraph

from diabetes_platform.core.config import Settings


async def main():
    graph = Neo4jGraph(Settings(mode="demo"))
    try:
        for statement in CONSTRAINTS:
            await graph.execute(statement)
        await graph.start()
        print("两项图谱唯一约束已核对；未自动导入或发布任何医学关系。")
    finally:
        await graph.close()


if __name__ == "__main__":
    asyncio.run(main())
