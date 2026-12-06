Back end:

```sh
cd backend
python -m venv .venv && . .venv/bin/activate
pip install flask sqlalchemy pytest
python -m pytest
flask --app "app:create_app()" run
```

Front end: `cd frontend && npm install && npm run dev`.

As one container: `docker build -t app . && docker run --rm -p 8000:8000 app`.
