FROM python:3.15-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY main.py /app/main.py

RUN addgroup -S app && adduser -S -G app app \
    && mkdir -p /data \
    && chown app:app /data

USER app
VOLUME ["/data"]

CMD ["python", "/app/main.py"]
