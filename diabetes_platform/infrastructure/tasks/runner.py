"""Per-delivery resource lifecycle, shared by the Linux worker and isolated tests."""

import asyncio


async def process_document(task_id, settings, *, observer=None):
    # Register all ingestion tables before PersonalStore.create_all().
    from diabetes_platform.domain.knowledge.ingestion import IngestionService
    from diabetes_platform.infrastructure.database.ingestion_delivery import (
        DeliveryLeaseLost,
    )
    from diabetes_platform.infrastructure.database.knowledge import KnowledgeRepository
    from diabetes_platform.infrastructure.database.personal import PersonalStore
    from diabetes_platform.infrastructure.documents.blobs import BlobStore
    from diabetes_platform.infrastructure.documents.mineru import (
        MinerUClient,
        RemotePending,
    )
    from diabetes_platform.infrastructure.documents.parser import DocumentParser
    from diabetes_platform.infrastructure.documents.pdf_tools import PDFTools
    from diabetes_platform.infrastructure.llm.ingestion import VisionCaptioner
    from diabetes_platform.infrastructure.observability import Observability
    from diabetes_platform.infrastructure.retrieval.bge_m3 import BgeM3Embedder
    from diabetes_platform.infrastructure.retrieval.managed import (
        EmbeddingClient,
        VectorIndex,
    )

    store = PersonalStore(settings.personal_db)
    repository = KnowledgeRepository(store.engine)
    owns_observer = observer is None
    observer = observer or Observability(settings)
    vectors = service = None
    token = None
    try:
        token = await asyncio.to_thread(repository.acquire_delivery, task_id)
        if token is None:
            return  # Duplicate message, terminal task, or another worker owns it.
        repository.bind_delivery(task_id, token)
        embedder = (
            BgeM3Embedder(settings)
            if settings.embedding_backend == "bge_m3"
            else EmbeddingClient(settings)
        )
        vectors = VectorIndex(settings, embedder)
        parser = DocumentParser(
            MinerUClient(
                settings.mineru_url,
                settings.mineru_api_key,
                settings.mineru_tier,
                total_timeout=settings.mineru_total_timeout,
            ),
            PDFTools(settings),
        )
        service = IngestionService(
            repository,
            parser,
            BlobStore(settings),
            vectors,
            embedder,
            RemotePending,
            VisionCaptioner(settings),
            observer=observer,
            settings=settings,
            worker_mode=True,
        )
        # No start(): workers must never globally mark other workers interrupted,
        # seed guides, start HTTP dispatchers or load the prediction model.
        await service.execute(task_id, claimed=True)
    except BaseException:
        if token is not None:
            try:
                await asyncio.to_thread(
                    repository.finish_running,
                    task_id,
                    status="interrupted",
                    error="Worker中断；核对远端任务后继续",
                )
            except DeliveryLeaseLost:
                pass  # A successor owns recovery; never overwrite its task status.
        raise
    finally:
        if token is not None:
            await asyncio.to_thread(repository.release_delivery, task_id, token)
        if vectors is not None:
            await vectors.close()
        if owns_observer:
            await asyncio.to_thread(observer.close)
        store.close()
