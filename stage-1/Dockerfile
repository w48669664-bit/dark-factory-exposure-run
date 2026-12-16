FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    EXPOSURE_DB=/data/exposure.sqlite3

WORKDIR /app
COPY server.py /app/server.py
RUN mkdir -p /data && chmod 755 /app /data

EXPOSE 8080
VOLUME ["/data"]
CMD ["python3", "/app/server.py"]
