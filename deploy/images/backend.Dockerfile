FROM postgres:17@sha256:b60e90042aa6b8dbecd58e224b3e36114dbf8ad754465264c2476ad58a86e45c AS postgres

FROM ghcr.io/astral-sh/uv:0.6.5-python3.12-bookworm-slim@sha256:cfb37d07d85d4ac9d8d6005fc6f8353695dc52e458f3943d88b69c0b54f7150f AS docker-cli
ARG INSTALL_ID
LABEL aegisflow.install=$INSTALL_ID aegisflow.role=worker-build
ADD https://download.docker.com/linux/static/stable/x86_64/docker-28.0.4.tgz /docker.tgz
RUN echo '6b130fa5fb13516620d5ece0b63f63a495cede428bb2f9e24449022e9d72e0cb  /docker.tgz' | sha256sum -c - \
    && tar -xzf /docker.tgz -C / docker/docker

FROM ghcr.io/astral-sh/uv:0.6.5-python3.12-bookworm-slim@sha256:cfb37d07d85d4ac9d8d6005fc6f8353695dc52e458f3943d88b69c0b54f7150f AS backend
ARG INSTALL_ID
LABEL aegisflow.install=$INSTALL_ID aegisflow.role=worker-image
RUN test -n "$INSTALL_ID" \
    && apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s /usr/local/bin/python3 /usr/bin/python3
COPY --from=docker-cli /docker/docker /usr/bin/docker
COPY --from=postgres /usr/lib/x86_64-linux-gnu /opt/postgres/lib
COPY --from=postgres /usr/lib/postgresql/17/bin/pg_dump /opt/postgres/bin/pg_dump
COPY --from=postgres /usr/lib/postgresql/17/bin/pg_restore /opt/postgres/bin/pg_restore
COPY --from=postgres /usr/lib/postgresql/17/bin/psql /opt/postgres/bin/psql
# PostgreSQL dùng glibc riêng vì image nguồn mới hơn Bookworm.
RUN for command in pg_dump pg_restore psql; do \
      printf '#!/bin/sh\nexec /opt/postgres/lib/ld-linux-x86-64.so.2 --library-path /opt/postgres/lib /opt/postgres/bin/%s "$@"\n' "$command" > "/usr/local/bin/$command"; \
      chmod 755 "/usr/local/bin/$command"; \
    done
WORKDIR /opt/aegisflow
COPY backend/pyproject.toml backend/uv.lock backend/
RUN uv sync --project backend --locked --no-dev --no-install-project --no-cache
COPY backend/aegisflow backend/aegisflow
COPY workflows workflows
COPY config config
COPY prompts/stages prompts/stages
COPY skills/builtin skills/builtin
COPY library library
COPY evals evals
COPY tools/library/python_tools.py tools/library/python_tools.py
COPY tools/library/loader.mjs tools/library/loader.mjs
COPY deploy/runtime deploy/runtime
COPY deploy/vendor deploy/vendor
COPY deploy/images/home-admin.py deploy/home-admin.py
# Quyền file trên máy dựng (umask 077, file 0600) không được làm image không đọc nổi.
RUN chmod -R a+rX backend/aegisflow workflows config prompts skills library deploy evals tools
ENV PATH="/opt/aegisflow/backend/.venv/bin:/usr/local/bin:/usr/bin:/bin" \
    PYTHONPATH="/opt/aegisflow/backend" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
STOPSIGNAL SIGTERM
ENTRYPOINT ["python", "-m", "aegisflow.runtime.worker_container", "--inside"]

# Bộ chứng nhận riêng, không nằm trong image phục vụ.
FROM backend AS certify
USER root
RUN uv sync --project backend --locked --no-install-project --no-cache
COPY --from=conformance / /opt/aegisflow/backend/tests/
USER 10001:10001

FROM backend AS runtime
