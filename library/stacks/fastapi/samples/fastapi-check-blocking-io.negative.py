# library-expected: ASYNC210
import requests
from fastapi import FastAPI

app = FastAPI()


@app.get("/status")
async def status():
    response = requests.get("https://example.test/status", timeout=5)
    response.raise_for_status()
    return {"status": response.text}
