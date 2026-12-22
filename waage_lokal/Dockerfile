# Debian-Basis mit glibc: Der exklusive Adapterzugriff ruft bind() direkt in der C-Bibliothek auf.
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt

COPY app /app
WORKDIR /app
CMD ["python", "-u", "/app/main.py"]
