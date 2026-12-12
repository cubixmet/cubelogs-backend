FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p staticfiles media private_media \
    && DJANGO_SECRET_KEY=build-time-only-not-a-runtime-secret-0123456789 \
       ENVIRONMENT=development \
       python manage.py collectstatic --noinput

EXPOSE 8000

# Daphne serves HTTP and WebSockets. Put TLS termination on the reverse proxy.
CMD ["daphne", "-b", "0.0.0.0", "-p", "8000", "cubelogs.asgi:application"]
