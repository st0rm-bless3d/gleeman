FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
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
