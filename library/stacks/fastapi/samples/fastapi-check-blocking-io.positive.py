import httpx
from fastapi import FastAPI

app = FastAPI()


@app.get("/status")
async def status():
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get("https://example.test/status")
        response.raise_for_status()
        return {"status": response.text}
