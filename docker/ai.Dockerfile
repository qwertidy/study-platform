# Text recognition. PaddleOCR downloads its two models on the first start and keeps them in a volume.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY ai_service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Plain HTTP for the models: the Xet transfer of Hugging Face can nearly stop without an error.
ENV HF_HUB_DISABLE_XET=1
COPY ai_service ai_service
RUN useradd --create-home app && mkdir /home/app/.paddlex && chown app /home/app/.paddlex
USER app
EXPOSE 8002
CMD ["uvicorn", "ai_service.main:app", "--host", "0.0.0.0", "--port", "8002", "--log-level", "warning"]
