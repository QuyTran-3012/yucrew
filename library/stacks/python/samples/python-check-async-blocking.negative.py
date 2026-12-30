# library-expected: ASYNC251
import asyncio
import time

async def poll():
    time.sleep(1)
    return "ready"


def status(value):
    return value == "ready"
