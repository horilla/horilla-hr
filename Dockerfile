# Build stage - for compiling dependencies
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install build dependencies
#
# `upgrade` before `install`: the base image is pulled by tag, not digest, so
# a build can land on a python:3.12-slim layer that predates a Debian security
# patch. `perl-base` is not something we ask for -- it is pulled in as an
# essential package -- so it would otherwise sit at whatever version shipped
# with that day's base image until something else bumped it. This is what
# Docker CI's Trivy gate (--ignore-unfixed, CRITICAL) caught: a fixed
# perl-base existed in Debian's repos and was not in the image.
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
        build-essential \
        libpq-dev \
        libjpeg-dev \
        zlib1g-dev \
        libcairo2-dev \
        libpango1.0-dev \
        libgdk-pixbuf-xlib-2.0-dev \
        libxml2-dev \
        libxslt1-dev \
        libffi-dev \
        pkg-config \
        gcc \
        g++ \
    && rm -rf /var/lib/apt/lists/*

# Create virtual environment
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Install Python dependencies
COPY requirements.txt .

# The spaCy model wheel is fetched from a GitHub release rather than PyPI, so
# pip has no name-based integrity check for it. Assert the installed version
# after the fact instead of using --hash in requirements.txt: one --hash there
# flips pip into --require-hashes mode and then all 50 requirements need one.
ARG SPACY_MODEL_VERSION=3.8.0

# gunicorn and psycopg2-binary are pinned in requirements.txt -- do not repeat
# them here, an unpinned CLI copy silently overrides the pin.
RUN pip install --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# Separate step on purpose: chaining this onto the install with || would report
# a failed pip run as a version mismatch and send the next person the wrong way.
RUN pip show en_core_web_sm | grep -qx "Version: ${SPACY_MODEL_VERSION}" \
    || { echo "ERROR: expected en_core_web_sm ${SPACY_MODEL_VERSION}, got:"; \
         pip show en_core_web_sm | grep -i version; exit 1; }

# Production stage - minimal runtime image
FROM python:3.12-slim AS production

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

# Install only runtime dependencies
#
# `upgrade` first -- see the builder stage's comment. This is the stage
# Trivy actually scans, so it is the one the CI gate needs.
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
        libpq5 \
        libjpeg62-turbo \
        zlib1g \
        libcairo2 \
        libpango-1.0-0 \
        libgdk-pixbuf-xlib-2.0-0 \
        libxml2 \
        libxslt1.1 \
        libffi8 \
        curl \
        netcat-openbsd \
        gettext \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

# The base image ships its own setuptools (and pip's vendored msgpack) in
# /usr/local/lib/python3.12/site-packages, outside the /opt/venv this app
# runs from. Pinning them in requirements.txt only fixes the venv copy, so
# the image scan kept failing on the system copy: setuptools 70.3.0
# (CVE-2025-47273, path traversal) and msgpack 1.1.2
# (GHSA-6v7p-g79w-8964, out-of-bounds read). Nothing in the app imports
# them from there, but they are in the image, so they are the image's
# problem.
# /usr/local/bin/python explicitly: ENV PATH above already points at
# /opt/venv/bin, which does not exist yet at this layer.
RUN /usr/local/bin/python -m pip install --no-cache-dir --upgrade \
        "setuptools>=78.1.1" "msgpack>=1.2.1"

# Create non-root user FIRST
RUN useradd --create-home --uid 1000 appuser

# Copy virtual environment from builder stage WITH correct ownership
COPY --from=builder --chown=appuser:appuser /opt/venv /opt/venv

WORKDIR /app

# Face matching models (YuNet detector, SFace recogniser; OpenCV Zoo, Apache-2.0).
# The server-side face check (facedetection app) cannot run without them: with
# face detection switched on, every mobile punch and enrolment is refused until
# they exist. They are not in git (facedetection/model_files/ is ignored), so
# they are fetched here, from ONE pinned upstream commit rather than a branch,
# and each file is checked against its SHA-256 so a changed upstream file can
# never silently change the image. Before the code COPY so the 39 MB layer is
# cached across code changes. To move to newer models, change all three ARGs
# and the file names in facedetection/engine.py together (a test checks them).
ARG FACE_MODELS_COMMIT=f12e12798e8314f7c074a6656816c048dcc95b7a
ARG YUNET_SHA256=8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4
ARG SFACE_SHA256=0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79
RUN mkdir -p /app/facedetection/model_files \
    && cd /app/facedetection/model_files \
    && curl -fsSL --retry 5 --retry-all-errors --retry-delay 3 \
        -o face_detection_yunet_2023mar.onnx \
        "https://github.com/opencv/opencv_zoo/raw/${FACE_MODELS_COMMIT}/models/face_detection_yunet/face_detection_yunet_2023mar.onnx" \
    && curl -fsSL --retry 5 --retry-all-errors --retry-delay 3 \
        -o face_recognition_sface_2021dec.onnx \
        "https://github.com/opencv/opencv_zoo/raw/${FACE_MODELS_COMMIT}/models/face_recognition_sface/face_recognition_sface_2021dec.onnx" \
    && echo "${YUNET_SHA256}  face_detection_yunet_2023mar.onnx" | sha256sum -c - \
    && echo "${SFACE_SHA256}  face_recognition_sface_2021dec.onnx" | sha256sum -c - \
    && chown -R appuser:appuser /app/facedetection

# Copy application code
COPY --chown=appuser:appuser . .

# Compile gettext catalogs (.po -> .mo): nothing in the repo or the runtime
# compiles them, so without this every non-English locale silently renders
# English. Plain msgfmt, so no Django settings/DB are needed at build time.
RUN find . -name '*.po' -execdir sh -c 'msgfmt "$1" -o "${1%.po}.mo"' _ {} \;

# Copy entrypoint script
COPY --chown=appuser:appuser docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Both COPYs above already set --chown, so only the new dirs need ownership;
# a recursive chown over /app would duplicate a whole layer for no gain.
RUN mkdir -p staticfiles media /var/lib/horilla/secrets \
    && chown appuser:appuser staticfiles media /var/lib/horilla/secrets \
    && chmod 700 /var/lib/horilla/secrets

# Generated secrets go here when a volume is mounted on it, otherwise they go to
# the media volume (horilla/startup_secrets.py).
ENV HORILLA_SECRETS_DIR=/var/lib/horilla/secrets

USER appuser

# Build metadata. VERSION should match horilla/__version__.py and the release
# tag; the publish workflow passes all three and fails if they disagree.
ARG VERSION=dev
ARG VCS_REF=unknown
ARG BUILD_DATE=unknown
LABEL org.opencontainers.image.title="Horilla HR" \
      org.opencontainers.image.description="Free and open source HR software" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.created="${BUILD_DATE}" \
      org.opencontainers.image.source="https://github.com/horilla/horilla-hr" \
      org.opencontainers.image.url="https://www.horilla.com" \
      org.opencontainers.image.documentation="https://docs.horilla.com" \
      org.opencontainers.image.vendor="Horilla" \
      org.opencontainers.image.licenses="LGPL-2.1"

EXPOSE 8000

# The start period must outlast the first boot: the entrypoint applies every
# migration and runs collectstatic before gunicorn binds (about 5 minutes on an
# empty database). Checks that fail inside the window do not count, and the
# first pass marks the container healthy at once, so normal starts are not slower.
HEALTHCHECK --interval=30s --timeout=30s --start-period=10m --retries=3 \
    CMD curl -f http://localhost:8000/health/ || exit 1

ENTRYPOINT ["/entrypoint.sh"]
CMD ["gunicorn", "horilla.wsgi:application", "--config", "docker/gunicorn.conf.py"]
