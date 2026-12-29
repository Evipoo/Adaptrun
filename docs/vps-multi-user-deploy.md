# Deploying RunBug on a VPS (Multi-Person, Auto-HTTPS & Android PWA)

Run one isolated RunBug container per person behind Caddy on a single cheap or free Linux VPS. Each person gets:

- Their own HTTPS URL (`https://evan.run.yourdomain.com`, `https://alex.run.yourdomain.com`)
- A dedicated SQLite database, timezone (`TZ`), Intervals.icu credentials, and morning auto-sync schedule
- A built-in `/login` page with a 30-day `HttpOnly; Secure` session cookie that works with Android Chrome's password manager and fingerprint autofill
- Installable Android Chrome PWA ("Add to Home Screen") — no Termux, no Tailscale, no port forwarding

---

## 1. Pick a VPS & Point DNS

RunBug uses ~80 MB RAM per container. Five isolated instances run comfortably on the smallest VPS tier:

- **Hetzner Cloud CAX11** (ARM, 2 vCPU, 4 GB RAM, 40 GB SSD): ~€4/month
- **Oracle Cloud Always Free** (ARM Ampere A1): \$0/month
- **DigitalOcean / Vultr** (1–2 GB RAM): \$5–\$6/month

### DNS (one-time wildcard record)

Create a single **wildcard A record** at your DNS provider (Cloudflare, Namecheap, Porkbun, etc.):

| Type | Host | Value |
| --- | --- | --- |
| `A` | `*.run` | `<YOUR_VPS_PUBLIC_IP>` |

*(If using Cloudflare DNS, set the proxy toggle to **DNS only / grey cloud** so Caddy provisions Let's Encrypt certificates directly.)*

Because it is a wildcard record, adding a friend later requires **zero DNS changes**.

---

## 2. Initial VPS Setup (Ubuntu / Debian)

```bash
# Install Docker Engine + Compose plugin
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER"
# Log out and back in so docker group takes effect

# Allow only SSH, HTTP (ACME challenge), and HTTPS
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw allow 443/udp
sudo ufw enable

# Clone RunBug
git clone https://github.com/Evipoo/RunBug.git ~/runbug
cd ~/runbug/deploy/vps
```

---

## 3. Configure Domain & Create Your First Instance

```bash
cp .env.example .env
nano .env   # set RUNBUG_DOMAIN=run.yourdomain.com

# Create your personal instance (generates a strong passphrase & .env with chmod 600)
./add-instance.sh evan Europe/Athens
```

Save the printed passphrase into your password manager.

### Optional: Migrate your existing local `runbug.db`

Before starting the container (or anytime via **System → Import DB** in the browser), copy your existing SQLite database from your computer:

```bash
# From your local machine:
scp ./data/runbug.db user@<VPS_IP>:~/runbug/deploy/vps/instances/evan/data/runbug.db
```

*(If running locally without Docker, your DB is `./runbug.db` in the repo root.)*

### Launch

```bash
cd ~/runbug/deploy/vps
docker compose up --build -d
docker compose logs -f caddy   # confirm Let's Encrypt TLS certificate issued
```

Visit `https://evan.run.yourdomain.com`, sign in with your passphrase, and save it in Chrome / your password manager.

---

## 4. Install as an App on Android (Chrome PWA)

1. Open `https://evan.run.yourdomain.com` in **Chrome on Android**.
2. Sign in on the login page (tap **Save** when Chrome offers to save the passphrase).
3. Tap Chrome's **⋮ menu → Add to Home screen → Install**.
4. RunBug now launches full-screen from your home screen like a native app and stays signed in for 30 days.

---

## 5. Adding Friends or Family (60 Seconds)

```bash
cd ~/runbug/deploy/vps
./add-instance.sh alex America/New_York
```

The script creates `./instances/alex/data` and `./instances/alex/.env` with a unique random passphrase and prints:
1. A 6-line service block to append to `deploy/vps/docker-compose.yml`
2. A 4-line site block to append to `deploy/vps/Caddyfile`

Apply without disturbing existing users:

```bash
docker compose up -d
docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile
```

Send your friend their URL (`https://alex.run.yourdomain.com`) and passphrase. They enter their own Intervals.icu Athlete ID & API key inside the **06 System** tab.

---

## 6. Updating All Instances

### Automatic updates on every merge to `main` (recommended)

`.github/workflows/deploy.yml` runs automatically whenever `CI` passes on `main` (or when triggered manually via **Actions -> Deploy VPS -> Run workflow**):

1. GitHub builds a multi-arch image (`linux/amd64`, `linux/arm64`) and pushes it to `ghcr.io/evipoo/runbug:latest`.
2. GitHub connects to your VPS over SSH and runs `docker compose pull && docker compose up -d && docker image prune -f`.

One-time setup:

1. On your VPS, generate a dedicated deploy keypair and authorize it:
   ```bash
   ssh-keygen -t ed25519 -f ~/.ssh/runbug_deploy -N "" -C "github-actions-deploy"
   cat ~/.ssh/runbug_deploy.pub >> ~/.ssh/authorized_keys
   cat ~/.ssh/runbug_deploy   # copy the private key into GitHub Secrets
   ```
2. In your GitHub repo (**Settings -> Secrets and variables -> Actions -> New repository secret**), add:
   - `VPS_HOST`: your VPS public IP (e.g. `84.8.137.0`)
   - `VPS_USER`: SSH username (e.g. `ubuntu`)
   - `VPS_SSH_KEY`: the full private key printed above
   - Optional: `VPS_DEPLOY_DIR` (if `deploy/vps` is not under `~/RunBug`, `~/runbug`, `~/Adaptrun`, or `~/adaptrun`) and `VPS_KNOWN_HOSTS` (output of `ssh-keyscan -H <VPS_HOST>` for strict host-key pinning).
3. After the first workflow run publishes `ghcr.io/evipoo/runbug`, check **Packages -> runbug -> Package settings -> Change visibility** and set it to **Public** so your VPS can pull without a personal access token.

### Manual update

Pull the latest prebuilt image (fast, low RAM):

```bash
cd ~/runbug/deploy/vps
docker compose pull
docker compose up -d
docker image prune -f
```

Or rebuild locally from source on the VPS:

```bash
cd ~/runbug
git pull --ff-only
cd deploy/vps
docker compose up --build -d
```

All `runbug-*` containers share the same image, so one update refreshes every person's instance while keeping every `instances/<name>/data/` volume untouched.

---

## 7. Automated Daily Backups

`backup-instances.sh` takes WAL-safe online SQLite snapshots of every running `runbug-*` container without stopping the app, keeps 14 days locally, and optionally syncs off-box via `rclone` (Cloudflare R2, Backblaze B2, Google Drive, S3):

```bash
# Test manually
./backup-instances.sh

# Schedule daily at 03:30 UTC via crontab -e:
30 3 * * * RCLONE_REMOTE=r2:runbug-backups /home/ubuntu/runbug/deploy/vps/backup-instances.sh >> /var/log/runbug-backup.log 2>&1
```

---

## Security Notes

- RunBug containers are attached only to the private `runbug_net` Docker bridge and publish **no host ports**—all traffic enters through Caddy HTTPS.
- `RUNBUG_TRUST_PROXY_HEADERS=1` tells `entrypoint.py` to pass `--proxy-headers` (restricted to private Docker/loopback CIDRs) so `X-Forwarded-Proto: https` and real client IPs work accurately for CSRF protection, `Secure` cookies, and login rate limiting (10 failed attempts / 15 min per IP).
- Rotating `RUNBUG_AUTH_TOKEN` in an instance's `.env` and restarting that container immediately invalidates all active browser sessions for that instance.
