FROM python:3.14-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data BIND=0.0.0.0
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.txt \
    && mkdir -p /data && chown 10001:10001 /data && chmod 700 /data
COPY bmstumail/ ./bmstumail/
USER 10001:10001
CMD ["python", "-m", "bmstumail"]
