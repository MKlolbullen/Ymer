Needs Node 22.

```sh
npm install
npm run dev          # http://localhost:3000, reloads as you edit
npm test             # the tests (Vitest)
npm run build && npm start   # the production build
```

The data is in `data/app.db` (SQLite) unless `DATABASE_PATH` says otherwise. As a
container: `docker build -t app . && docker run --rm -p 3000:3000 -v app-data:/data app`.
