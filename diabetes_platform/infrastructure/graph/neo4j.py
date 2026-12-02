# 第6阶段实现；对应讲解见 doc/06 阶段教程。
"""Fixed parameterized Cypher only; no public arbitrary-Cypher tool."""

from neo4j import AsyncGraphDatabase, Query

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.graph.identity import entity_id

CONSTRAINTS = [
    "CREATE CONSTRAINT health_entity_id IF NOT EXISTS FOR (e:HealthEntity) REQUIRE e.id IS UNIQUE",
    "CREATE CONSTRAINT health_claim_id IF NOT EXISTS FOR (c:HealthClaim) REQUIRE c.id IS UNIQUE",
]
UPSERT = """MERGE (a:HealthEntity {id:$subject_id}) SET a.name=$subject_name,a.kind=$subject_kind
MERGE (b:HealthEntity {id:$object_id}) SET b.name=$object_name,b.kind=$object_kind
MERGE (c:HealthClaim {id:$id}) SET c.version=$version,c.predicate=$predicate,c.status='published'
MERGE (a)-[:CLAIM_SUBJECT]->(c) MERGE (c)-[:CLAIM_OBJECT]->(b) RETURN c.id AS id"""
SEARCH = """MATCH (a:HealthEntity)-[:CLAIM_SUBJECT]->(c:HealthClaim)-[:CLAIM_OBJECT]->(b:HealthEntity)
WHERE c.status='published' AND c.version IN $versions AND ANY(term IN $terms WHERE toLower(a.name) CONTAINS term OR toLower(b.name) CONTAINS term)
RETURN c.id AS id ORDER BY c.id LIMIT 20"""


class Neo4jGraph:
    def __init__(self, settings, driver=None):
        self.database = settings.neo4j_database
        self.enabled = bool(settings.neo4j_uri or driver is not None)
        self.driver = (
            driver
            if driver is not None
            else AsyncGraphDatabase.driver(
                settings.neo4j_uri,
                auth=(settings.neo4j_user, settings.neo4j_password),
                connection_timeout=5,
                max_connection_pool_size=4,
                max_transaction_retry_time=0,
            )
            if settings.neo4j_uri
            else None
        )

    async def execute(self, cypher, parameters=None, read=False):
        if self.driver is None:
            raise AppError("Neo4j未配置；候选可审核，但不能冒充图数据库已发布", 503)
        try:
            records, _, _ = await self.driver.execute_query(
                Query(cypher, timeout=5),
                parameters_=parameters or {},
                database_=self.database,
                routing_="r" if read else "w",
            )
            return [dict(record) for record in records]
        except Exception as error:
            raise AppError("图谱服务暂时不可用，未返回连接凭据或驱动细节", 503) from error

    async def start(self):
        if not self.enabled:
            return
        rows = await self.execute(
            "SHOW CONSTRAINTS YIELD name WHERE name IN ['health_entity_id','health_claim_id'] RETURN name", read=True
        )
        if {row["name"] for row in rows} != {"health_entity_id", "health_claim_id"}:
            raise AppError("先运行受控图谱初始化命令建立唯一约束", 503)

    async def publish(self, record):
        payload = record["payload"]
        subject = payload["subject"]
        target = payload["object"]
        await self.execute(
            UPSERT,
            {
                "id": record["id"],
                "version": record["version_id"],
                "predicate": payload["predicate"],
                "subject_id": entity_id(subject),
                "subject_name": subject["name"],
                "subject_kind": subject["kind"],
                "object_id": entity_id(target),
                "object_name": target["name"],
                "object_kind": target["kind"],
            },
        )

    async def retire(self, identifier):
        await self.execute(
            "MATCH (c:HealthClaim {id:$id}) SET c.status='retired' RETURN c.id AS id", {"id": identifier}
        )

    async def search(self, terms, versions):
        if not terms or not versions:
            return []
        rows = await self.execute(SEARCH, {"terms": terms[:12], "versions": sorted(versions)}, read=True)
        return [row["id"] for row in rows]

    async def close(self):
        if self.driver is not None:
            await self.driver.close()
