# Images of the Python services (Phase 1 plan §5.17; ADR 0033).
#
#   docker build -f deploy/images/Dockerfile --target app     -t ocricr-app .
#   docker build -f deploy/images/Dockerfile --target decoder -t ocricr-decoder .
#
# Runtime base: distroless cc (glibc, libgcc, libstdc++, CA certificates; no shell, no package
# manager), plus the standalone CPython 3.13.14 that uv installs, with the modules whose licences
# we do not ship removed: _dbm (Berkeley DB 6, AGPL-3.0), tkinter/Tcl/Tk, and pip/ensurepip.
# Both images run as UID 65532 and expect a read-only root filesystem with a tmpfs for /tmp.
#
# Behind a TLS-inspecting proxy, pass its CA as a build secret:
#   docker build --secret id=build_ca,src=/path/to/ca.pem ...
# HTTP(S)_PROXY build arguments are honoured as usual. Neither ends up in an image layer.

ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.32-trixie-slim@sha256:2ca2efaa86a255e74efecce3e256f3d90891e4175a7f0bd83963cff6cd4c5e92
ARG RUNTIME_IMAGE=gcr.io/distroless/cc-debian13:nonroot@sha256:29ee70762214fe8190cea04ef1c0a84a8365879e047ce8f911ae5a5ab2355fa2
ARG PYTHON_VERSION=3.13.14

# ---------------------------------------------------------------- Python, pruned
FROM ${UV_IMAGE} AS python
ARG PYTHON_VERSION
ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export SSL_CERT_FILE=/run/secrets/build_ca; fi \
 && uv python install "${PYTHON_VERSION}" \
 && mv /opt/uv-python/cpython-"${PYTHON_VERSION}"-linux-x86_64-gnu /opt/python \
 && cd /opt/python/lib/python3.13 \
 # Berkeley DB 6 (AGPL-3.0) is linked into _dbm; Tcl/Tk only serve tkinter (ADR 0033).
 && rm -f lib-dynload/_dbm.*.so lib-dynload/_tkinter.*.so \
 && rm -rf tkinter idlelib turtledemo turtle.py ensurepip test site-packages/pip* \
 && rm -rf /opt/python/lib/tcl* /opt/python/lib/tk* /opt/python/lib/itcl* \
           /opt/python/lib/thread* /opt/python/lib/libtcl* /opt/python/lib/libtk* \
 && rm -f /opt/python/bin/idle* /opt/python/bin/pip* /opt/python/bin/2to3* \
 && /opt/python/bin/python3 -I -c "import importlib.util as u, sys; \
bad=[m for m in ('_dbm','_tkinter','pip','tkinter') if u.find_spec(m)]; \
sys.exit(f'not removed: {bad}' if bad else 0)"

# ---------------------------------------------------------------- the application, from the lock
FROM python AS build
ENV UV_PYTHON=/opt/python/bin/python3.13 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
# Every workspace member's pyproject.toml: uv checks the lock against the whole workspace.
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/
COPY tools/synthgen/pyproject.toml tools/synthgen/
COPY tools/evalharness/pyproject.toml tools/evalharness/
COPY tools/perfbench/pyproject.toml tools/perfbench/
COPY tools/labeling/pyproject.toml tools/labeling/
COPY tools/anonymize/pyproject.toml tools/anonymize/
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export SSL_CERT_FILE=/run/secrets/build_ca; fi \
 && uv sync --frozen --no-dev --no-install-workspace --package ocricr \
 && uv export --frozen --no-dev --package ocricr --no-emit-workspace -o /tmp/locked.txt
COPY backend/src backend/src
# The package itself is copied, not built: a wheel build would fetch an unpinned build backend.
# Its only entry point, ocricr-admin, runs as ``python -m ocricr.admin.cli``.
RUN cp -r backend/src/ocricr /opt/venv/lib/python3.13/site-packages/ocricr \
 && /opt/venv/bin/python -I -m compileall -q /opt/venv/lib/python3.13/site-packages/ocricr \
 && /opt/venv/bin/python -I -c "import ocricr.api.main, ocricr.worker.main, ocricr.admin.cli" \
 && rm -rf /opt/venv/bin/activate* /opt/venv/lib/python3.13/site-packages/pip*

# The decoder gets only what decoding needs, at the locked versions and hashes (ADR 0022).
FROM build AS decoder-build
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export SSL_CERT_FILE=/run/secrets/build_ca; fi \
 && /opt/python/bin/python3 -I -c "import re, sys; \
keep={'numpy','pillow','pypdfium2','pydantic','pydantic-core','annotated-types','typing-extensions','typing-inspection'}; \
blocks=re.split(r'\n(?=[a-z0-9])', open('/tmp/locked.txt').read()); \
out=[b for b in blocks if b.split('==')[0].strip() in keep]; \
missing=keep-{b.split('==')[0].strip() for b in out}; \
sys.exit(f'missing from the lock: {missing}') if missing else open('/tmp/decoder.txt','w').write('\n'.join(out)+'\n')" \
 && uv venv /opt/decoder \
 && uv pip install --python /opt/decoder/bin/python --require-hashes --no-deps -r /tmp/decoder.txt \
 && cp -r backend/src/ocricr /opt/decoder/lib/python3.13/site-packages/ocricr \
 && /opt/decoder/bin/python -I -m compileall -q /opt/decoder/lib/python3.13/site-packages/ocricr \
 && /opt/decoder/bin/python -I -c "import ocricr.ingestion.decoder_service, ocricr.ingestion.decoder_child" \
 && rm -rf /opt/decoder/bin/activate*

# ---------------------------------------------------------------- runtime images
FROM ${RUNTIME_IMAGE} AS runtime
COPY --from=python /opt/python /opt/python
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONSAFEPATH=1 LANG=C.UTF-8
USER 65532:65532
WORKDIR /opt/ocricr

FROM runtime AS app
ARG REVISION=unknown
LABEL org.opencontainers.image.title="ocricr-app" \
      org.opencontainers.image.description="OCR/ICR data capture: API and worker" \
      org.opencontainers.image.revision="${REVISION}"
COPY --from=build /opt/venv /opt/venv
COPY backend/alembic.ini /opt/ocricr/alembic.ini
COPY backend/migrations /opt/ocricr/migrations
ENV PATH=/opt/venv/bin:/opt/python/bin
ENTRYPOINT ["/opt/venv/bin/python", "-m"]
CMD ["ocricr.api"]

FROM runtime AS decoder
ARG REVISION=unknown
LABEL org.opencontainers.image.title="ocricr-decoder" \
      org.opencontainers.image.description="OCR/ICR data capture: sandboxed file decoder (no network)" \
      org.opencontainers.image.revision="${REVISION}"
COPY --from=decoder-build /opt/decoder /opt/decoder
ENV PATH=/opt/decoder/bin:/opt/python/bin
ENTRYPOINT ["/opt/decoder/bin/python", "-m", "ocricr.ingestion.decoder_service"]
CMD ["/run/ocricr/decoder/decoder.sock"]
