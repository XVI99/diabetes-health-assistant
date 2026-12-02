"""Factory avoids reading local credentials when imported by tests or CLI help."""


def make_celery(settings):
    from celery import Celery

    app = Celery("diabetes_documents", broker=settings.ingestion_broker_url)
    app.conf.update(
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        task_ignore_result=True,
        task_store_errors_even_if_ignored=False,
        task_default_queue=settings.ingestion_queue,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        worker_pool="prefork",
        task_soft_time_limit=840,
        task_time_limit=900,
        broker_connection_retry_on_startup=True,
        broker_connection_timeout=3,
        broker_transport_options={
            "visibility_timeout": 1500,
            "socket_timeout": 3,
            "socket_connect_timeout": 3,
        },
        task_publish_retry=False,
        task_send_sent_event=False,
        worker_send_task_events=False,
        worker_hijack_root_logger=False,
        task_routes={"diabetes.ingest_document": {"queue": settings.ingestion_queue}},
    )
    return app


class CeleryPublisher:
    def __init__(self, settings):
        self.app = make_celery(settings)
        self.queue = settings.ingestion_queue

    def publish(self, task_id):
        # Neither PDF bytes nor paths, passwords, owners or prompts enter Redis.
        self.app.send_task(
            "diabetes.ingest_document",
            args=[task_id],
            queue=self.queue,
            task_id=task_id,
            retry=False,
        )

    def close(self):
        self.app.close()
