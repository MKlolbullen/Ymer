Needs Go 1.27.

```sh
go test ./...                      # the tests
go run ./cmd/server                # serves on http://localhost:8080 (PORT to change it)
DATA_FILE=data.json go run ./cmd/server   # keeps the data in data.json between runs
go build -o server ./cmd/server    # one static binary for this computer
```

`GOOS=windows go build ./cmd/server` (or `darwin`, `linux`) builds for another system.
As a container: `docker build -t app . && docker run --rm -p 8080:8080 app`.
