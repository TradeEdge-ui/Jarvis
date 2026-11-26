# Deployment

JARVIS is one container (or one Python process) plus a database. It must run on a host that **never sleeps**: the
agents work in the background, and free tiers that idle-stop instances would stop them. It also needs **HTTPS** to be
used from a phone: service workers, push notifications and microphone access only work in a secure context.

Run **one instance**. A database lease makes a second instance serve the API read-only instead of running a second set
of agents, so a rolling deploy is safe, but scaling out adds nothing.

Sizing: a 1 vCPU / 1 GB machine is plenty (measurements are in [STATUS.md](STATUS.md)). Outbound HTTPS to the
data providers is required; inbound only 80/443 (Compose) or nothing at all (Tailscale).

| Option | Database | TLS | Verified here |
|---|---|---|---|
| [A. Docker Compose on a VPS](#a-docker-compose-on-a-vps-recommended) (recommended) | PostgreSQL 16 | Caddy + Let's Encrypt | Yes: the same image, PostgreSQL 16 and Caddy were run in production mode and the browser E2E passed against it (with Caddy's internal CA, since there is no public domain here) |
| [B. Fly.io](#b-flyio) | SQLite on a volume | Fly | Configuration only (needs your account) |
| [C. Render](#c-render) | SQLite on a disk | Render | Configuration only (needs your account) |
| [D. systemd on a VPS](#d-systemd-without-docker) | SQLite or PostgreSQL | your reverse proxy | Configuration only |
| [E. Private access with Tailscale](#e-private-access-with-tailscale-no-public-exposure) | any | Tailscale | Not run here |

## A. Docker Compose on a VPS (recommended)

Any VPS with Docker (Ubuntu 24.04, 1 vCPU, 1 GB RAM, 10 GB disk). Point a DNS `A`/`AAAA` record at it and allow inbound
TCP 80 and 443.

```bash
git clone <this repository> jarvis && cd jarvis/trading
cp .env.example .env
```

Edit `.env`: set `JARVIS_DOMAIN`, `JARVIS_PUBLIC_URL=https://<domain>`, `JARVIS_SECRET_KEY` and `POSTGRES_PASSWORD`
(generate each with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`), `JARVIS_TIMEZONE`, and either
`JARVIS_ADMIN_PASSWORD` or leave it empty to use the setup token. Optional keys go in the same file
([CONFIGURATION.md](CONFIGURATION.md)).

```bash
docker compose up -d --build
docker compose logs -f jarvis
```

Caddy obtains the certificate on first start. Open `https://<domain>` and sign in (or enter the setup token from the
log / `docker compose exec jarvis cat /data/setup-token.txt`). Then check everything the platform depends on:

```bash
docker compose exec jarvis jarvis doctor
```

Compose refuses to start with an empty `POSTGRES_PASSWORD`, and JARVIS refuses to start in production with a missing
or weak secret or a non-HTTPS public URL. The database is not published outside the Compose network.

**Update** (migrations run automatically at start-up):

```bash
git pull && docker compose up -d --build
```

**Back up** the database (positions, orders, decisions, settings, audit log, agent memory):

```bash
docker compose exec -T db pg_dump -U jarvis -Fc jarvis > jarvis-$(date +%F).dump
```

Restore: `docker compose stop jarvis`, then
`docker compose exec -T db pg_restore -U jarvis -d jarvis --clean --if-exists < jarvis-….dump`, then
`docker compose start jarvis`.
Keep `JARVIS_SECRET_KEY` with your backups: stored TOTP seeds and push keys cannot be decrypted without it.

## B. Fly.io

From `trading/`, with [`flyctl`](https://fly.io/docs/flyctl/) installed and the `app` name in
[`deploy/fly.toml`](../deploy/fly.toml) changed to a unique name:

```bash
fly apps create <app>
fly volumes create jarvis_data --size 3 --region sin -a <app>
fly secrets set -a <app> JARVIS_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" JARVIS_PUBLIC_URL=https://<app>.fly.dev JARVIS_ADMIN_USERNAME=owner JARVIS_ADMIN_PASSWORD='<12+ characters>'
fly deploy --config deploy/fly.toml
```

`fly.toml` keeps one machine always running (`auto_stop_machines = "off"`, `min_machines_running = 1`) with the SQLite
database on the volume. Change `primary_region` to the region nearest to you. For PostgreSQL, set `JARVIS_DATABASE_URL`
as a secret.

## C. Render

Dashboard → **New → Blueprint** → this repository, blueprint path `trading/deploy/render.yaml`. Fill in
`JARVIS_PUBLIC_URL` (`https://<service>.onrender.com` or your domain) and the admin credentials when prompted;
`JARVIS_SECRET_KEY` is generated. The blueprint uses the paid **Starter** plan with a persistent disk. Free instances
sleep and have no disk, so the agents would stop and data would be lost.

## D. systemd without Docker

The install steps are at the top of [`deploy/jarvis.service`](../deploy/jarvis.service): build the UI into the package,
install into a root-owned virtualenv, write `/etc/jarvis.env` (mode 600) from `.env.example`, enable the unit. The unit
runs as an unprivileged `jarvis` user with a read-only system, `/var/lib/jarvis` as the only writable path, and
restarts on failure. Put a TLS reverse proxy in front, e.g. Caddy:

```text
jarvis.example.com {
	encode zstd gzip
	reverse_proxy 127.0.0.1:8000
}
```

Keep `JARVIS_HOST=127.0.0.1` and the default `JARVIS_TRUSTED_PROXIES=127.0.0.1` so only the local proxy is trusted.

## E. Private access with Tailscale (no public exposure)

To reach JARVIS only from your own devices, run it on a machine in your tailnet (any option above without the public
proxy, `JARVIS_HOST=127.0.0.1`) and let Tailscale provide HTTPS:

```bash
tailscale serve --bg 8000
```

Set `JARVIS_PUBLIC_URL` to the `https://<machine>.<tailnet>.ts.net` address it prints, install Tailscale on your phone,
and open that address. Nothing is exposed to the internet.

## Set up your phone

1. Open `https://<your-domain>` and sign in.
2. Install the app. **iPhone / iPad**: Safari → Share → **Add to Home Screen**. Push notifications on iOS require
   iOS/iPadOS 16.4 or later *and* opening JARVIS from the home-screen icon. **Android**: Chrome → menu → **Install app**
   (or **Add to Home screen**).
3. In the installed app: **Settings → Security → Enable push on this device**, then **Approvals → Send test** to confirm
   delivery. Choose which categories reach you under **Settings → Notifications**.
4. Strongly recommended: **Settings → Security → Set up 2FA** (any authenticator app).
5. Voice: tap the microphone and allow access. Speech recognition uses the browser's Web Speech API (Chrome, Edge,
   Safari). Where it is unavailable (e.g. Firefox) the assistant panel accepts typed commands. Spoken replies use the
   device's speech synthesis.

## Operating it

| Task | Command / place |
|---|---|
| Health (unauthenticated, minimal) | `GET /api/health` → `{"status":"ok",…}`; full status in **System** |
| Logs | `docker compose logs -f jarvis` · `journalctl -u jarvis -f` · `fly logs` |
| Check data sources and configuration | `jarvis doctor` |
| Verify the audit log has not been altered | `jarvis verify-audit`, or **System → Audit log → Verify chain** (admin) |
| Forgotten password | `jarvis set-password <user>` (revokes that user's sessions) |
| Stop all trading now | **Emergency** button (trader or admin), or say "emergency stop" and confirm |
| Start over with a fresh paper account | **Settings → Paper account** (admin password required) |

Inside Compose, prefix commands with `docker compose exec jarvis`; on Fly, `fly ssh console -C "<command>"`.
