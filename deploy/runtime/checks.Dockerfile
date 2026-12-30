FROM ghcr.io/astral-sh/uv:0.6.5-python3.12-bookworm-slim@sha256:cfb37d07d85d4ac9d8d6005fc6f8353695dc52e458f3943d88b69c0b54f7150f
COPY --from=node@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070 /usr/local/bin/node /usr/local/bin/node
RUN mkdir -p /workspace /build && chown 10001:10001 /workspace /build
USER 10001:10001
WORKDIR /workspace
CMD ["python", "-I", "-c", "import os,signal,time\ndef reap(*_):\n while True:\n  try:\n   if os.waitpid(-1,os.WNOHANG)[0]==0: break\n  except ChildProcessError: break\nsignal.signal(signal.SIGCHLD,reap)\nwhile True: time.sleep(1)"]
