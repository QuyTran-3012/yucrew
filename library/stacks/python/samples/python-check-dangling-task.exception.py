import asyncio

async def refresh():
    return "ready"

async def start():
    async with asyncio.TaskGroup() as group:
        group.create_task(refresh())


def status(value):
    return value == "ready"
