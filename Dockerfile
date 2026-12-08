FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY agent ./agent
COPY contacts.example.yaml ./contacts.example.yaml
RUN useradd -m pickup && mkdir -p /data && chown pickup /data
USER pickup
ENV DATABASE_URL=sqlite:////data/pickup.db
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:get_app --factory --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers"]
