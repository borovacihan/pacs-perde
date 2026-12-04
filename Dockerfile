FROM ghcr.io/astral-sh/uv:0.11.15 AS uv

FROM python:3.11-slim-bookworm AS dicom-receiver

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/pacs-perde
COPY requirements-dicom.txt requirements.txt ./
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv pip install --system --no-cache -r requirements-dicom.txt
COPY backend/dicom_receiver.py LICENSE ./
USER 10001:10001
CMD ["python", "dicom_receiver.py"]

FROM python:3.11-slim-bookworm AS pacs-perde

ARG TORCH_BACKEND=cpu
ARG REQUIREMENTS_VARIANT=cpu

LABEL org.opencontainers.image.title="PACS Perde" \
      org.opencontainers.image.vendor="BRVsoftware" \
      org.opencontainers.image.authors="Cihan Borova" \
      org.opencontainers.image.url="https://brvsoftware.com" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PACS_DATA_DIR=/var/lib/pacs-perde \
    EASYOCR_MODULE_PATH=/var/lib/pacs-perde/easyocr

WORKDIR /opt/pacs-perde
COPY requirements*.txt ./
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv pip install --system --no-cache --torch-backend "${TORCH_BACKEND}" \
    --requirement "requirements-${REQUIREMENTS_VARIANT}.txt"

COPY scripts/prepare_ocr_models.py ./scripts/
RUN python scripts/prepare_ocr_models.py ./models \
    && chmod 0444 ./models/*.pth \
    && useradd --uid 10001 --user-group --no-create-home --home-dir /var/lib/pacs-perde pacs-perde \
    && install -d -m 0700 -o pacs-perde -g pacs-perde /var/lib/pacs-perde \
    && touch /var/lib/pacs-perde/.initialized \
    && chown pacs-perde:pacs-perde /var/lib/pacs-perde/.initialized

COPY backend ./backend
COPY profiles ./profiles
COPY run_server.py LICENSE ./

USER 10001:10001
CMD ["python", "run_server.py"]
