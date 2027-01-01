FROM ghcr.io/astral-sh/uv:0.6.5-python3.12-bookworm-slim@sha256:cfb37d07d85d4ac9d8d6005fc6f8353695dc52e458f3943d88b69c0b54f7150f
COPY deploy/runtime/graph-requirements.txt /tmp/graph-requirements.txt
RUN apt-get update && apt-get install -y --no-install-recommends ripgrep=13.0.0-4+b2 && rm -rf /var/lib/apt/lists/* \
    && uv pip install --system --require-hashes --only-binary :all: -r /tmp/graph-requirements.txt \
    && rm /tmp/graph-requirements.txt \
    && mkdir -p /output && chown 10001:10001 /output
ENV GRAPHIFY_BACKEND=none GRAPHIFY_QUERY_LOG_DISABLE=1 HOME=/tmp PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
WORKDIR /output
ENTRYPOINT ["graphify"]
