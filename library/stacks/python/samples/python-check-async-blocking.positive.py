import asyncio

async def poll():
    await asyncio.sleep(1)
    return "ready"


def status(value):
    return value == "ready"

