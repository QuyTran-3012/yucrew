FROM node:22-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
COPY deploy/vendor/archify /opt/vendor/archify
COPY deploy/runtime/diagram-render.mjs /opt/runtime/diagram-render.mjs
USER 10001:10001
WORKDIR /tmp
ENTRYPOINT ["node", "/opt/runtime/diagram-render.mjs"]
