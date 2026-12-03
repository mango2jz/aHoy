# The per-step sandbox image (spec/sandbox.md -> Sandbox). Built as `ahoy-sandbox:local`:
#   docker build -t ahoy-sandbox:local runner/
# Both bases are pinned by digest; bump them deliberately.
# Node 26 comes from the official image (the fixture's tests use `node --test`). Only the
# `node` binary is copied, so none of that image's ENV (NODE_VERSION, YARN_VERSION) and no
# npm/yarn/corepack end up in the sandbox.
FROM node:26-trixie-slim@sha256:0266f6c9d930c7e62881a56f737231ea23fc02b0e96703da0784a09032f71389 AS node

FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

# No recommends: git would otherwise pull in less, patch and ssh-client. gnupg is only a
# git "Suggests" and must never be installed: `git log --show-signature` runs `gpg`.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        coreutils findutils grep git ripgrep tree python3 libstdc++6 libatomic1 \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

COPY --from=node /usr/local/bin/node /usr/local/bin/node

# The snapshot is owned by another uid than the sandbox user (65534).
RUN git config --system safe.directory '*' \
    && node --version && python3 --version && rg --version && tree --version && git --version \
    && if command -v gpg || command -v gpg2; then echo "gpg must not be in the image" >&2; exit 1; fi

# No USER here on purpose: the runner always passes --user 65534:65534, and the sandbox
# tests read the container's Config.User, which an image USER would mask.
WORKDIR /repo
CMD ["sleep", "600"]
