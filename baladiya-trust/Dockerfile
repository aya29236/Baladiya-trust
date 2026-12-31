FROM python:3.12.7-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app:/app/backend:/app/protos \
    HOME=/home/app

WORKDIR /app

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home --home-dir /home/app app \
    && mkdir -p /app /home/app/.solcx \
    && chown -R app:app /app /home/app

COPY requirements.lock requirements.txt ./
RUN pip install --no-cache-dir -r requirements.lock

COPY --chown=app:app . .

USER app
RUN python -c "import solcx; solcx.install_solc('0.8.20')"

EXPOSE 8000 50051
CMD ["python", "backend/manage.py", "runserver", "0.0.0.0:8000"]
