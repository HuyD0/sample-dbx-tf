# Build from the service folder:  docker build -t ai-gateway service/
# (the build context is service/, so nothing else in the repo enters the image)
#
# python:3.12-slim, pinned by the digest of its multi-platform index as
# resolved on 2026-12-25. To move it, look up the new digest and replace it.
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --requirement /app/requirements.txt

# The code is imported as the package "service".
COPY *.py apple_app_attest_root.pem /app/service/

# Run as a user with no login and no home, not as root.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin gateway
USER 10001

# The commit, given by tools/deploy.sh. Last, so that a new commit does not rebuild the layers above.
ARG BUILD=""
ENV GATEWAY_BUILD=$BUILD

EXPOSE 8080

# One worker: the container app runs at most one small replica.
# --timeout-graceful-shutdown: Azure ends the container after 30 seconds.
# --no-access-log: the platform already records requests, and this keeps
# paths and query strings out of the application log.
CMD ["uvicorn", "service.app:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-access-log", "--no-server-header", "--timeout-graceful-shutdown", "25"]
