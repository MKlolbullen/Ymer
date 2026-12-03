# Sandbox image for the "python-api" stack: FastAPI and its test client, preinstalled
# because builds run without network.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
RUN pip install --no-cache-dir fastapi==0.115.6 httpx==0.28.1 sqlalchemy==2.0.36 pytest==8.3.3 ruff==0.8.4
WORKDIR /work
