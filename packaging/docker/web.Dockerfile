# Ymer web front: the built React app behind nginx, which also proxies /api to the API,
# /collab to the collaboration server and /ymer-files/ to object storage, so the
# browser talks to a single origin.
# Build from the repository root: docker build -f packaging/docker/web.Dockerfile .
# Static output: build once on the runner's own platform for every target platform.
FROM --platform=$BUILDPLATFORM node:22-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS build
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend ./
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine@sha256:65e3e85dbaed8ba248841d9d58a899b6197106c23cb0ff1a132b7bfe0547e4c0
COPY packaging/docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/frontend/dist /usr/share/nginx/html
EXPOSE 8080

LABEL org.opencontainers.image.source="https://github.com/MKlolbullen/Ymer" \
      org.opencontainers.image.title="Ymer web front"
