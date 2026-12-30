FROM ghcr.io/astral-sh/uv:0.6.5-python3.12-bookworm-slim@sha256:cfb37d07d85d4ac9d8d6005fc6f8353695dc52e458f3943d88b69c0b54f7150f
COPY gitleaks /usr/local/bin/gitleaks
COPY git-wrapper /usr/local/bin/git
COPY git /opt/git
COPY sg /opt/semgrep
ENV PATH=/opt/semgrep/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin PYTHONPATH=/opt/semgrep HOME=/tmp TMPDIR=/tmp
RUN chmod 755 /usr/local/bin/gitleaks /usr/local/bin/git /opt/git/git /opt/git/lib/ld-linux-x86-64.so.2 /opt/semgrep/bin/semgrep /opt/semgrep/bin/pysemgrep /opt/semgrep/semgrep/bin/semgrep-core /opt/semgrep/semgrep/bin/libs/*
USER 10001:10001
WORKDIR /workspace
ENTRYPOINT ["/bin/sh"]
