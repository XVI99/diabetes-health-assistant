"""Small request-scoped event hook shared by retrieval and answer generation."""


async def publish(callback, event, data):
    if callback is not None:
        await callback(event, data)
