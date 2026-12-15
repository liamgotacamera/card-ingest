FROM python:3.12-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends libimage-exiftool-perl \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY app/ /app/
ENV PYTHONUNBUFFERED=1
EXPOSE 8090
CMD ["python", "-m", "ingest.server"]
