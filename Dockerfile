# Флудилка.su — Docker-образ
FROM python:3.12-slim

WORKDIR /app

# Системные зависимости для Pillow и bcrypt
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libjpeg62-turbo \
    zlib1g \
    libxml2 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY templates ./templates
COPY static ./static

# Секрет сессии и credentials создаются при запуске, не коммитим их в образ
ENV FLUDILKA_DISABLE_BACKUP=0
ENV FLUDILKA_BACKUP_HOURS=24
ENV FLUDILKA_BACKUP_KEEP=14

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
