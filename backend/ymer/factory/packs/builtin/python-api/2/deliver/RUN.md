```sh
python -m venv .venv && . .venv/bin/activate
pip install fastapi sqlalchemy uvicorn httpx pytest
python -m pytest
uvicorn app.main:app --reload
```

The API docs are at http://localhost:8000/docs. As a container: `docker build -t app . && docker run --rm -p 8000:8000 app`.
