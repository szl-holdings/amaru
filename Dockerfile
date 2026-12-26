# Rebuilt SZL organ: stdlib-only amaru health service.
# The base image is digest-pinned; the tag records which library image it is.
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
LABEL org.opencontainers.image.source="https://github.com/szl-holdings/amaru"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=7860
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin organ
WORKDIR /app
COPY serve.py szl_dsse.py szl_content_address.py szl_logging.py holo.html /app/
RUN pip install --no-cache-dir cryptography==50.0.2
USER organ
EXPOSE 7860
CMD ["python", "/app/serve.py"]
