FROM ghcr.io/astral-sh/uv:0.6.5-python3.12-bookworm-slim@sha256:cfb37d07d85d4ac9d8d6005fc6f8353695dc52e458f3943d88b69c0b54f7150f
COPY supervisor.py spool.py /opt/aegisflow/
ENTRYPOINT ["python", "-I", "/opt/aegisflow/supervisor.py"]
