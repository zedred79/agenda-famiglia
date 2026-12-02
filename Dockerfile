FROM python:3.15-slim

ARG APP_VERSION=dev
LABEL org.opencontainers.image.title="Agenda Famiglia" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.source="https://github.com/zedred79/agenda-famiglia"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATABASE_URL=sqlite:////data/agenda.db \
    TZ=Europe/Rome \
    APP_VERSION=${APP_VERSION} \
    FORWARDED_ALLOW_IPS=127.0.0.1,172.16.0.0/12,10.0.0.0/8

# upgrade: correzioni di sicurezza Debian uscite dopo l'ultima immagine base
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends sqlite3 tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 agenda \
    && mkdir -p /data && chown agenda:agenda /data

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=agenda:agenda . .

USER agenda
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"

# /data montata da una cartella del server creata da root: meglio dirlo chiaro che un traceback di SQLite
# X-Forwarded-For vale solo se arriva dalle reti docker (SWAG): da internet non si può fingere un IP di casa
CMD ["sh", "-c", "if [ ! -w /data ]; then echo \"ERRORE: /data non è scrivibile dall'utente $(id -u) (proprietario attuale: $(stat -c %u:%g /data)). Sul server, nella cartella del docker-compose: sudo chown -R 1000:1000 data\" >&2; exit 1; fi; alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers"]
