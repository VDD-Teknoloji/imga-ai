FROM node:22-bookworm-slim AS node

FROM python:3.12-slim-bookworm
ARG CLAUDE_CODE_VERSION=2.1.332
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl git unzip iproute2 iptables libcap2-bin util-linux tini libatomic1 \
        fonts-liberation fonts-noto-core fonts-noto-color-emoji fonts-dejavu-core \
    && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
    && npm cache clean --force \
    && pip install --no-cache-dir playwright pillow \
    && playwright install --with-deps chromium \
    && chmod -R a+rX /opt/pw-browsers \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd -g 10002 claude \
    && useradd -m -u 10002 -g claude -s /bin/bash claude \
    && install -d -m 0700 -o claude -g claude /mnt/user-data/outputs \
    && install -d -m 0700 /opt/audit-runner /var/lib/audit-runner \
    && install -d -m 0755 /opt/audit-skill /run/lock /var/tmp

WORKDIR /opt/audit-runner
COPY packages/imga-audit-runner/pyproject.toml ./build/
COPY packages/imga-audit-runner/src ./build/src
RUN pip install --no-cache-dir --target . ./build && rm -rf ./build
COPY --chmod=0700 packages/imga-audit-runner/docker/entrypoint.sh /usr/local/bin/entrypoint.sh
COPY --chmod=0555 packages/imga-audit-runner/docker/isolation_check.py /usr/local/bin/isolation_check.py
RUN sed -i 's/\r$//' /usr/local/bin/entrypoint.sh

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD ["python", "-c", "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.getenv('AUDIT_CONTROL_PORT','8700')+'/healthz',timeout=3).close()"]
ENTRYPOINT ["/usr/bin/tini","--","/usr/local/bin/entrypoint.sh"]
