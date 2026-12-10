# The document extraction image (spec/sources.md -> Sources, T44). Build from the repo root:
#   docker build -f runner/extract.Dockerfile -t ahoy-extract:local .
# Python plus trafilatura and pypdf only, every package pinned by version and hash
# (runner/extract-requirements.txt), wheels only (no build step runs package code).
# The runner runs `python3 -I /opt/extract/main.py` with `--network none`, a read-only root,
# `--user 65534:65534`, `env -i` and only the original document mounted at /in.
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

COPY runner/extract-requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-compile --require-hashes --only-binary :all: \
        -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt \
    && python3 -m compileall -q /usr/local/lib/python3.13/site-packages \
    && pip uninstall -y pip \
    && if command -v curl || command -v gpg || command -v wget; then \
        echo "curl, wget and gpg must not be in the image" >&2; exit 1; fi

COPY backend/src/ahoy/extract/main.py /opt/extract/main.py
RUN python3 -I -c "import trafilatura, pypdf; print(trafilatura.__version__, pypdf.__version__)"

# No USER here on purpose: the runner always passes --user 65534:65534 (like the sandbox).
WORKDIR /
CMD ["python3", "-I", "/opt/extract/main.py"]
