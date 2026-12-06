# Written by Ymer Factory. Build with: docker build -t app .
# Stage 1 builds the front end; stage 2 serves the API and the built files.
FROM node:22-slim AS frontend
WORKDIR /frontend
COPY frontend/ .
RUN if [ -f package.json ]; then npm install && npm run build; fi; mkdir -p dist

FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir flask==3.0.3 sqlalchemy==2.0.36 gunicorn==23.0.0
COPY backend/ .
COPY --from=frontend /frontend/dist ./static
EXPOSE 8000
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "app:create_app()"]
