FROM python:3.12-alpine

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    BLOQUE_PORT=8099

WORKDIR /app

COPY app/ /app/

EXPOSE 8099

CMD ["python3", "/app/server.py"]
