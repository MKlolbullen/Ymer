# Written by Ymer Factory. Build with: docker build -t app .
FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.115.6 sqlalchemy==2.0.36 uvicorn==0.32.1
COPY . .
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
