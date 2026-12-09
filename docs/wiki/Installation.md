# Installation

Ymer is a server application. Install a server yourself, or connect a desktop/phone client to a server someone else hosts. For release assets, use the [GitHub Releases page](https://github.com/MKlolbullen/Ymer/releases). Choose the server installer or bundle asset, not the automatically generated source-code archive.

## Choose an installation

| Goal | Option |
|---|---|
| Windows PC server | `Ymer-Setup-<version>.exe` with Docker Desktop and WSL 2 |
| Debian/Ubuntu server managed by systemd | `ymer_<version>_all.deb` |
| Portable server on Linux or Windows | `ymer-server-<version>.tar.gz` or `.zip`, with Docker |
| Fresh Debian/Ubuntu VM | `install-ymer.sh` from the release assets |
| Develop Ymer from source | Git checkout and `./install.sh` |
| Connect a client to an existing server | Desktop or phone client; provide the server URL on first launch |

The server release runs the same API, collaboration and web images alongside PostgreSQL, Redis and MinIO/S3-compatible storage. The bundled web service exposes the app on port **8080** by default. A first start downloads about 1 GB of images.

## Quick install: portable bundle

Install Docker Engine with Docker Compose on Linux, or Docker Desktop on Windows. Download and unpack the server bundle from a release.

**Linux**

```bash
tar -xzf ymer-server-*.tar.gz
cd ymer-server-*/
./ymerctl start
./ymerctl status
./ymerctl url
```

**Windows PowerShell** (from the extracted directory)

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\ymerctl.ps1 start
powershell -NoProfile -ExecutionPolicy Bypass -File .\ymerctl.ps1 status
```

Open `http://localhost:8080`, register, and create a workspace. The readiness check is `http://localhost:8080/api/health/ready`.

Useful bundle commands:

| Task | Linux |
|---|---|
| Create settings before starting | `./ymerctl init` |
| View service status | `./ymerctl status` |
| Follow API logs | `./ymerctl logs api` |
| Stop while keeping data | `./ymerctl stop` |
| Start after configuration changes | `./ymerctl restart` |
| Back up data | `./ymerctl backup` |
| Update the installed images | `./ymerctl update` |

For Windows, use `ymerctl.ps1` for the supported lifecycle, status, logs and update commands. Backups and the production commands `restore`, `https` and `check` require the Linux `ymerctl` through WSL with Docker Desktop integration enabled; run `./ymerctl backup` there before updating, because the PowerShell update command does not create a safety backup. For the Debian package, use `sudo ymerctl` and `systemctl`.

## Windows installer

1. Install Docker Desktop, select the WSL 2 engine and Linux containers, and start Docker Desktop.
2. Confirm `docker info` has a **Server** section and check `docker compose version`.
3. Run `Ymer-Setup-<version>.exe`.
4. From the Start menu, choose **Ymer → Start Ymer**, then open `http://localhost:8080`.

Use **Stop Ymer** to stop the stack without deleting data and **Ymer settings** to edit configuration. Restart after changing settings.

## Debian or Ubuntu package

Install Docker Engine and its Compose plugin, download the `.deb` to an empty directory, then run:

```bash
sudo systemctl enable --now docker
sudo apt install ./ymer_*_all.deb
sudo systemctl status ymer --no-pager
sudo ymerctl status
sudo ymerctl url
```

The package enables and starts `ymer.service`. Settings are in `/etc/ymer/ymer.env`; restart with `sudo systemctl restart ymer`. The package binds on all interfaces by default; review network exposure and use HTTPS before making a server publicly reachable.

## Fresh VM installer

The repository provides `packaging/vm/install-ymer.sh` for fresh Debian/Ubuntu VMs. It can install Docker, a firewall, swap on small machines, automatic security updates, Ymer and backups, then configure HTTPS.

```bash
curl -fsSLO https://raw.githubusercontent.com/MKlolbullen/Ymer/main/packaging/vm/install-ymer.sh

# Public server: configure DNS for the VM first.
sudo bash install-ymer.sh --domain ymer.example.com --email you@example.com --no-signups

# Private server reachable through your Tailscale network.
sudo bash install-ymer.sh --tailscale --no-signups
```

Read `bash install-ymer.sh --help` and the [production guide](https://github.com/MKlolbullen/Ymer/blob/main/docs/production.md) before using it. Treat the script as a host-level installer and run it only on a fresh machine you control.

## Development setup

Use a Linux shell or WSL 2 distribution with Git, Bash, Python 3.12+, uv 0.13.12, Node.js 22.18+, npm, curl and Docker Compose v2. GNU Make is needed for local Docker Factory sandboxes.

```bash
git clone https://github.com/MKlolbullen/Ymer.git
cd Ymer
export COMPOSE_PROJECT_NAME=ymer-dev
./install.sh
```

Open `http://localhost:5173` after the installer reports readiness. The installer prepares the Python and Node environments, starts PostgreSQL, Redis and MinIO, applies migrations and starts the app processes. Press Ctrl+C to stop the app; use `docker compose stop` to stop the infrastructure. Use `./install.sh --install-only` to prepare dependencies without starting the app.

## Private access, HTTPS and data

- For private deployments, set `YMER_REGISTRATION_ENABLED=false` and provision named accounts using the documented `flask --app wsgi create-user` command.
- Configure `YMER_PUBLIC_URL` to the address clients use. When changing the local port, change both `YMER_HTTP_PORT` and `YMER_PUBLIC_URL`.
- Use HTTPS for public deployments. The repository's production guide covers TLS, reverse proxies, backups, monitoring and `ymerctl check`.
- Bundle secrets and persistent data are stored separately: keep the matching `ymer.env` and Docker volumes when upgrading. `ymerctl backup` includes the database and stored files; keep encrypted off-host backups for important deployments.
- **Do not run `docker compose down -v` for normal shutdown:** it deletes the project's named volumes.

For exact platform-specific steps, upgrades, private Tailscale deployments and troubleshooting, see the [full installation guide](https://github.com/MKlolbullen/Ymer/blob/main/INSTALLATION.MD).
