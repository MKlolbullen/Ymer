# Troubleshooting

## The app does not open

- Confirm Docker is running with `docker info` and check `docker compose version`.
- For a release bundle, run `ymerctl status` and `ymerctl logs api`. Inspect setup logs with `ymerctl compose logs setup postgres minio`.
- For development, inspect `docker compose ps --all` and the installer output. The API, collaboration service and Vite frontend use ports 5000, 1234 and 5173 by default.
- Check that the selected HTTP port is not already in use. If you change a bundle port, update both `YMER_HTTP_PORT` and `YMER_PUBLIC_URL`.

## Docker says the CLI works, but Ymer is unreachable

Docker Desktop or the Linux Docker service may not be running. `docker info` must show a **Server** section from the same environment where you run Ymer. In WSL 2, enable Docker Desktop integration for the Linux distribution where the repository is checked out.

## Setup or migrations fail

Check `ymerctl status` and the `setup`, `postgres` and `minio` logs. If reusing an existing deployment, restore the matching `ymer.env` and do not replace database or object-storage passwords while keeping the old volumes.

## The browser's app shell works offline, but content does not

Offline web support requires the production build and HTTPS, or localhost. Only previously opened documents, mind maps and drawings can be edited offline. Databases, comments, uploads, search and AI need the server. Reconnect and wait for pending edits to sync before signing out.

## AI is unavailable

AI may be disabled by the server, lack a configured provider/model or have an invalid key. Confirm the settings in the server's environment and worker configuration. A blank user key can retain the previously saved key; choosing **Server default** switches back to the configured default. Requests may incur provider charges.

## Factory builds do not run real code

Development uses a demo sandbox by default. It checks files but does not run generated code. To execute builds locally, configure `YMER_FACTORY_SANDBOX=docker` and build sandbox images with `make factory-images`. A release bundle may use the hosted Modal sandbox; see [AI and Factory](AI-and-Factory.md) and the [development guide](https://github.com/MKlolbullen/Ymer/blob/main/DEVELOPMENT.md).

## Expected one-shot container behavior

In the development Compose stack, some Docker Compose versions report an error when the one-shot `minio-init` container exits after successfully initializing storage. Check `docker compose ps`; if the services are healthy, continue with `make migrate`.

## Need more detail?

- [Full installation and startup troubleshooting](https://github.com/MKlolbullen/Ymer/blob/main/INSTALLATION.MD#if-startup-fails)
- [Production operations](https://github.com/MKlolbullen/Ymer/blob/main/docs/production.md)
- [Report an issue](https://github.com/MKlolbullen/Ymer/issues)
