import asyncio

async def refresh():
    return "ready"

async def start():
    task = asyncio.create_task(refresh())
    return await task


def status(value):
    return value == "ready"
