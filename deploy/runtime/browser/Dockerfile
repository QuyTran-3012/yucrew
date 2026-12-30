ARG BASE_IMAGE
FROM ${BASE_IMAGE}
COPY loader/ld-linux-x86-64.so.2 /lib64/ld-linux-x86-64.so.2
COPY hostlib /hostlib
COPY chrome /opt/google/chrome
COPY node /usr/local/bin/node
COPY playwright /opt/playwright
COPY axe /opt/axe
COPY fonts /fonts
COPY fonts.conf /etc/fonts/fonts.conf
COPY capture.cjs /opt/browser/capture.cjs
COPY compare.cjs /opt/browser/compare.cjs
ENV LD_LIBRARY_PATH=/hostlib FONTCONFIG_FILE=/etc/fonts/fonts.conf FONTCONFIG_PATH=/etc/fonts HOME=/tmp TMPDIR=/tmp PLAYWRIGHT_BROWSERS_PATH=/opt/google
USER 10001:10001
WORKDIR /tmp
