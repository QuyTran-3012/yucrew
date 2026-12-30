# library-expected: RUF006
import asyncio

async def refresh():
    return "ready"

async def start():
    asyncio.create_task(refresh())


def status(value):
    return value == "ready"
