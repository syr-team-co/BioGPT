# Dockerfile
# BioLab worker base image.
# Reuse the local backend image so Worker startup does not depend on external package mirrors.

ARG BACKEND_IMAGE=syrbiogpt-backend:latest
FROM ${BACKEND_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /workspace

CMD ["tail", "-f", "/dev/null"]
