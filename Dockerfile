FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/tmp \
    MORROW_INSTANCE_PATH=/var/lib/morrow

WORKDIR /opt/morrow
COPY requirements.txt .
RUN pip install --no-compile -r requirements.txt \
    && install -d -m 0775 -o 0 -g 0 /var/lib/morrow

COPY app/ app/
COPY migrations/ migrations/
COPY serve.py wsgi.py ./

USER 10001:0
EXPOSE 8080
CMD ["python", "serve.py"]
