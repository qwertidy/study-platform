# The website. Build and start everything with: docker compose --profile full up -d --build
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY manage.py ./
COPY config config
COPY planner planner
COPY templates templates
RUN useradd --create-home app && mkdir media private && chown app media private
USER app
EXPOSE 8001
CMD ["sh", "-c", "python manage.py migrate -v 0 && exec python manage.py runserver 0.0.0.0:8001 --noreload --insecure"]
