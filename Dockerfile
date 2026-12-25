FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TOMBOLA_HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app

# Utente non-root per sicurezza in produzione
RUN useradd --create-home --shell /usr/sbin/nologin appuser

COPY server.py game.py smorfia.py ./
COPY static/ ./static/

RUN chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

CMD ["python3", "server.py"]
