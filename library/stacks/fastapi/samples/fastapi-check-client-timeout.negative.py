# library-expected: S113
import requests
from fastapi import FastAPI

app = FastAPI()


@app.get("/status")
def status():
    response = requests.get("https://example.test/status")
    response.raise_for_status()
    return {"status": response.text}
