FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AMBU_DATA_DIR=/data \
    AMBU_HOST=0.0.0.0 \
    AMBU_PORT=8000 \
    AMBU_COOKIE_SECURE=true \
    AMBU_TRUST_PROXY=true

WORKDIR /app

# Utente non-root per sicurezza container
RUN groupadd -r ambu && useradd -r -g ambu ambu

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py auth.py clinica.py config.py server.py gunicorn.conf.py ./
COPY maschere ./maschere
COPY static ./static
COPY templates ./templates
COPY template_lettere ./template_lettere

RUN mkdir -p /data && chown -R ambu:ambu /app /data

USER ambu

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

CMD ["gunicorn", "-c", "gunicorn.conf.py", "server:application"]
