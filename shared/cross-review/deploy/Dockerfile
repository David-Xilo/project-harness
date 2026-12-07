# Deployable container for running the cross-model PR review watcher on any cloud host.
# Build from the project-harness repository root:
#   docker build -f shared/cross-review/deploy/Dockerfile -t cross-review-watch .
#
# Run (mount your private watch-repos.json and pass headless auth env vars):
#   docker run -d --name cross-review-watch --restart unless-stopped \
#     -v /path/to/watch-repos.json:/config/watch-repos.json:ro \
#     -v /path/to/prompts:/config/prompts:ro \
#     -e GH_TOKEN=... \
#     -e CLAUDE_CODE_OAUTH_TOKEN=... \
#     cross-review-watch
#
# Install your reviewer CLIs (`claude`, `agy`) in a derived image or mount them into /usr/local/bin.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git gnupg \
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
       -o /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && chmod go+r /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
       > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends gh \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --shell /bin/bash reviewer \
    && mkdir -p /app /config /work \
    && chown -R reviewer:reviewer /app /config /work

WORKDIR /app
COPY --chown=reviewer:reviewer shared/cross-review/crossreview.py /app/shared/cross-review/crossreview.py
COPY --chown=reviewer:reviewer shared/cross-review/state.py /app/shared/cross-review/state.py
COPY --chown=reviewer:reviewer shared/cross-review/watch.py /app/shared/cross-review/watch.py
COPY --chown=reviewer:reviewer desk/skills/cross-review/SKILL.md /app/desk/skills/cross-review/SKILL.md
COPY --chown=reviewer:reviewer desk/skills/address-review/SKILL.md /app/desk/skills/address-review/SKILL.md

USER reviewer
ENV CROSS_REVIEW_CONFIG=/config/watch-repos.json
ENV CROSS_REVIEW_WORK_DIR=/work
ENV CROSS_REVIEW_INTERVAL=20
ENV CROSS_REVIEW_IDLE_INTERVAL=60

ENTRYPOINT ["python3", "-I", "/app/shared/cross-review/watch.py", "--daemon"]
