import asyncio

import httpx
from fastapi import FastAPI

app = FastAPI()


@app.get("/events/count")
async def count_events():
    # Stream được phép im lặng lâu; hạn tổng nằm ở asyncio.timeout.
    limits = httpx.Timeout(5, read=None)
    total = 0
    async with asyncio.timeout(60), httpx.AsyncClient(timeout=limits) as client:
        async with client.stream("GET", "https://example.test/events") as response:
            async for _line in response.aiter_lines():
                total += 1
    return {"total": total}
