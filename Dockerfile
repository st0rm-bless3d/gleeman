FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends tini && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /app/
RUN pip install --no-cache-dir --no-compile --require-hashes -r /app/requirements.txt
COPY gleeman /app/gleeman
RUN install -d -o 1000 -g 1000 /data
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 1000:1000
EXPOSE 8270
HEALTHCHECK --interval=1m --timeout=5s --start-period=20s \
    CMD ["python", "-ISc", "import os, urllib.request as r; r.urlopen('http://127.0.0.1:' + os.environ.get('GLEEMAN_PORT', '8270') + '/health', timeout=4)"]
ENTRYPOINT ["tini", "--", "python", "-m", "gleeman"]
