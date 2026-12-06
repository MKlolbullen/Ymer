```sh
python -m venv .venv && . .venv/bin/activate
pip install . pytest
python -m app.cli --help
python -m pytest
```

Or as a container: `docker build -t app . && docker run --rm app --help`.
