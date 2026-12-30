FROM node:22.23-bookworm@sha256:e13726ca604184d7a91fcacab1fc09eefd642dc28e79ac34e85540dd93b78cfb AS build
ARG INSTALL_ID
LABEL aegisflow.install=$INSTALL_ID aegisflow.role=web-build
WORKDIR /opt/aegisflow/web
COPY web/package.json web/package-lock.json ./
RUN test -n "$INSTALL_ID" && npm ci
COPY web/next.config.ts web/postcss.config.mjs web/tsconfig.json ./
COPY web/public ./public
COPY web/src ./src
# Dữ liệu mẫu chỉ phục vụ chế độ fixture, không đưa bộ test vào image.
RUN sed -i '1c\const receipts: import("@/generated/contracts").UsageRecord[] = [];' src/lib/fixture/usage.ts
COPY contracts/schemas /opt/aegisflow/contracts/schemas
ENV YUCREW_DATA_SOURCE=api NEXT_TELEMETRY_DISABLED=1
RUN npm run build && npm prune --omit=dev

FROM node:22-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
ARG INSTALL_ID
LABEL aegisflow.install=$INSTALL_ID aegisflow.role=web-image
WORKDIR /opt/aegisflow/web
COPY --from=build --chown=node:node /opt/aegisflow/web/node_modules ./node_modules
COPY --from=build --chown=node:node /opt/aegisflow/web/.next ./.next
COPY --from=build --chown=node:node /opt/aegisflow/web/public ./public
COPY --from=build --chown=node:node /opt/aegisflow/web/package.json ./package.json
ENV NODE_ENV=production YUCREW_DATA_SOURCE=api NEXT_TELEMETRY_DISABLED=1
USER node
CMD ["./node_modules/.bin/next", "start", "--hostname", "127.0.0.1"]
