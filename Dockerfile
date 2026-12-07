FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    SENTINELA_DB=/data/condominio.db

# libglib2.0-0: sem ela o módulo mixer do pygame nem carrega e o server.py (que só trata
# pygame.error) perde a tarefa do som. Dentro do container não há placa de som: o lulu.mp3 não
# toca, o servidor registra o erro do ALSA e segue; o alerta vai ao painel e ao WhatsApp.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --uid 1000 --create-home app \
    && mkdir /data /app \
    && chown app:app /data /app

WORKDIR /app

COPY requirements-docker.txt .
RUN pip install -r requirements-docker.txt

COPY --chown=app:app . .

USER app
VOLUME /data
EXPOSE 5000

# criarBD.py cria as tabelas que faltam (não mexe nas existentes). Com o eventlet, o Flask-SocketIO
# exige exatamente 1 worker (mesmo comando que está no server.py, sob "NAO APAGUE").
CMD ["sh", "-c", "python criarBD.py && exec gunicorn --worker-class eventlet -w 1 --bind 0.0.0.0:5000 --access-logfile - server:app"]
