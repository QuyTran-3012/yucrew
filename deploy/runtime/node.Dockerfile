FROM node:22-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
RUN mkdir -p /workspace /build && chown 10001:10001 /workspace /build
ENV HOME=/tmp
USER 10001:10001
WORKDIR /workspace
