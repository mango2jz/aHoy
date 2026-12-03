# aHoy home server: Debian on a Dell Inspiron 7537

This guide turns a Dell Inspiron 7537 (i5 4th gen, 8 GB DDR3, 128 GB SATA SSD) into one headless server that runs all of aHoy: PostgreSQL 16, the FastAPI backend, the sandbox runner (Docker + gVisor), the built frontend behind Caddy, and a GitHub Actions self-hosted runner that deploys every green push to `main`.

It covers everything from writing the installer USB to the first automatic deploy. Commands are run on the laptop over SSH unless a step says **(Mac)**.

## What ends up on the box

| Piece | How it runs | Why this way |
|---|---|---|
| Debian 13 "trixie", no desktop | — | Same base as the sandbox image (`runner/Dockerfile`), console only, ~300 MB RAM idle |
| PostgreSQL **16** | apt (PGDG repo), systemd | CI pins `postgres:16`; Debian 13 ships 17, so 16 comes from the PostgreSQL project's own repo |
| Docker Engine + gVisor `runsc` | apt (Docker repo) + pinned gVisor release | The sandbox runs every shell step in a `runsc` container, as in CI's `sandbox` job |
| `ahoy-runner` | systemd service, user `ahoy` | Unix socket at `/run/ahoy/runner.sock` |
| `ahoy serve` (backend) | systemd service, user `ahoy`, `127.0.0.1:4317` | The CLI only binds to localhost; Caddy fronts it |
| Frontend | static `frontend/dist`, served by Caddy | `app.py` has no static mount yet, so Caddy serves the UI and proxies `/api`, `/auth`, `/webhooks` on the same origin |
| Caddy | apt, systemd, `127.0.0.1:8080` only | One origin for UI + API, request size limits |
| Cloudflare Tunnel (`cloudflared`) | apt, systemd | Public HTTPS for the app and SSH from anywhere with **no open ports** on your router: the laptop dials out to Cloudflare |
| GitHub Actions runner | systemd service, user `ghrunner` | Pulls deploy jobs from GitHub; no inbound port needed |

## Version policy: LTS everywhere it exists

Every component uses a long-term-supported release where the project publishes one. Where a project has no LTS track, this guide uses its stable channel from the vendor's apt repo and names the support end date to watch.

| Component | Version used | LTS? | Supported until |
|---|---|---|---|
| Debian | **13 "trixie"** (current stable) | Yes: 3 years regular support, then Debian LTS | ~June 2030 (LTS end) |
| Linux kernel | 6.12 (Debian 13's kernel) | Yes, a kernel.org LTS kernel | Dec 2026 upstream; Debian maintains it for the release's lifetime |
| Node.js | **26.x** | Yes: Active LTS since Oct 2026 (even majors become LTS each October) | Apr 2029 (end of maintenance) |
| PostgreSQL | **16.x** | No LTS label; every major gets 5 years of fixes | Nov 2028 |
| Python | 3.13 (Debian 13's `python3`) | No LTS label; Debian security-supports it for the release's lifetime | Oct 2029 upstream |
| Docker Engine | stable channel (`docker-ce`) | No LTS track | Rolling; take updates via apt |
| gVisor | pinned dated release (same as CI) | No LTS track | Rolling; bump together with CI |
| Caddy, cloudflared, uv, Actions runner | stable channel | No LTS track | Rolling; take updates via apt or self-update |

Rules this guide follows:

- **Pin the LTS major, never a "latest" alias.** Node uses NodeSource's `setup_26.x`, not `setup_current.x` or `setup_lts.x` (which would jump to Node 28 by itself in Oct 2028). PostgreSQL installs `postgresql-16`, not the `postgresql` metapackage.
- **Stay on Debian stable.** Do not add `testing`/`sid` or backports for anything here.
- **Upgrade majors on purpose,** CI first: change the version in `ci.yml` (Node, `postgres:16`, gVisor release), let it pass, then upgrade the server the same way. Postgres majors need `pg_upgradecluster`; plan that before Nov 2028.

Rough memory budget: Postgres ~300 MB, backend ~250 MB, runner ~80 MB, Docker ~150 MB, Caddy + cloudflared ~80 MB, Actions runner ~150 MB idle. A deploy (`npm ci` + `vite build` + `tsc`) briefly needs 1.5–2 GB. 8 GB is enough; zram swap (§5.3) covers spikes.

---

## 0. Before you start

You need:

- A USB stick of at least 2 GB (it will be wiped).
- The Wi-Fi name and password, **or better, a USB-to-Ethernet adapter**. The Inspiron 7537 has no Ethernet port, and a wired link is much more reliable for a server. If you have one, plug it in before installing.
- Your Mac on the same network, with an SSH key (`ls ~/.ssh/id_ed25519.pub`; if missing, `ssh-keygen -t ed25519`).
- A GitHub account with admin rights on `mango2jz/aHoy`.
- A **Cloudflare account** (free plan) and a **domain whose DNS is on Cloudflare**. Any cheap domain works; Cloudflare Registrar sells them at cost. This guide uses `ahoy.example.com` for the app and `ssh.example.com` for SSH; substitute your own.

Hardware notes for this laptop:

- **Battery.** A 10-year-old Li-ion battery left at 100% on a charger for months can swell. Check it for bulging now. If it is worn, consider unplugging it internally (the bottom cover comes off with Phillips screws) and running on AC only; the laptop boots fine without it. If you keep it, it acts as a small UPS.
- **Heat.** Put the laptop on a hard surface with the vents clear. Running with the lid open a crack helps airflow on this model.

---

## 1. Make the installer USB (Mac)

1. Download the **netinst** image for amd64 from <https://www.debian.org/distrib/netinst>: the file is named like `debian-13.x.x-amd64-netinst.iso`. Download `SHA512SUMS` from the same directory.
2. Verify it:

   ```bash
   cd ~/Downloads && shasum -a 512 -c SHA512SUMS --ignore-missing
   ```

   It must print `debian-13.x.x-amd64-netinst.iso: OK`.

3. Find the USB stick's disk number. Compare the list before and after plugging it in, and be sure: `dd` erases whatever disk you name.

   ```bash
   diskutil list external
   ```

4. Write the image (replace `N` with the stick's number, e.g. `disk4` → `N=4`):

   ```bash
   diskutil unmountDisk /dev/diskN
   ```

   ```bash
   sudo dd if=~/Downloads/debian-13.x.x-amd64-netinst.iso of=/dev/rdiskN bs=4m status=progress
   ```

   ```bash
   diskutil eject /dev/diskN
   ```

   (balenaEtcher does the same with a GUI if you prefer.)

---

## 2. BIOS settings on the Inspiron 7537

Power on and tap **F2** to enter setup.

| Setting | Value | Why |
|---|---|---|
| Advanced → SATA Operation | **AHCI** | In "RAID"/Intel RST mode the Debian installer does not see the SSD |
| Boot → Boot List Option | **UEFI** | Modern install; Debian supports Secure Boot through its signed shim |
| Boot → Secure Boot | Enabled is fine | Leave it on; if the USB will not boot, turn it off |
| Advanced → USB Emulation / USB Wake Support | Enabled | Keyboard works in boot menu |
| Power → AC Recovery / "Power on with AC" | **On**, if your BIOS version has it | The server comes back by itself after a power cut |

Update the BIOS to Dell's last release for the 7537 (A12 or later) first if it is older; it fixes several ACPI issues under Linux. Save with **F10**.

Plug in the USB stick, power on, tap **F12** and choose the USB entry under **UEFI BOOT**.

---

## 3. Install Debian

In the boot menu choose **Install** (the text installer; it works the same as the graphical one).

1. **Language / location / keyboard:** your choice. Pick your real time zone (logs and backups use it).
2. **Network.**
   - With a USB-Ethernet adapter: it is detected and configured by DHCP.
   - With Wi-Fi: choose the `wlp…` interface (Intel 7260; its firmware is on the image since Debian 12), pick your network, enter the password.
3. **Hostname:** `ahoy-server`. **Domain:** leave empty.
4. **Root password: leave it empty.** Debian then locks root and gives your first user `sudo`, which is what you want.
5. **User:** full name and username of your choice (this guide calls it `duy`), strong password.
6. **Partitioning:** *Guided – use entire disk* → the SSD (≈128 GB) → *All files in one partition*. Accept the proposed layout (EFI partition, `/`, swap). Separate `/var` or `/home` partitions only waste space on a 128 GB disk; Docker and Postgres both live under `/var`.
7. **Mirror:** pick a mirror in your country, `deb.debian.org` is a safe default. No proxy.
8. **Popularity contest:** no.
9. **Software selection** — this is the important screen (space toggles):
   - [ ] Debian desktop environment — **untick**
   - [ ] GNOME (and any other desktop) — **untick**
   - [x] **SSH server**
   - [x] **standard system utilities**
10. **GRUB:** install to the disk when asked.

Remove the USB stick when told and let it reboot. You land at a `ahoy-server login:` prompt. Log in as `duy`.

Find the address so you can switch to SSH from the Mac:

```bash
ip -br addr
```

From here on, work from the Mac: `ssh duy@<that-ip>`.

---

## 4. Network

### 4.1 Switch to NetworkManager (easy TUI, survives roaming)

The installer writes the link into `/etc/network/interfaces` (ifupdown). NetworkManager is easier to manage from a terminal (`nmtui`) and handles Wi-Fi drops better.

```bash
sudo apt update && sudo apt install -y network-manager
```

Edit `/etc/network/interfaces` and comment out every stanza **except** `lo` (the `allow-hotplug wlp…` / `iface wlp… inet dhcp` / `wpa-ssid` / `wpa-psk` lines, or the Ethernet ones). Then:

```bash
sudo systemctl restart networking NetworkManager
```

```bash
sudo nmtui
```

In `nmtui`: **Activate a connection** → pick your Wi-Fi (or the wired adapter). Your SSH session may drop for a moment; reconnect.

> Do this step from the laptop's own keyboard, not over SSH, if you are not comfortable losing the connection mid-change.

### 4.2 A fixed address

Easiest and most robust: in your router, make a **DHCP reservation** for the laptop's MAC address (`ip link` shows it). Then the address never changes and nothing on the laptop needs editing.

If you cannot touch the router, set it statically (adapt the values to your LAN; `nmcli con show` gives the connection name):

```bash
sudo nmcli con mod "<connection name>" ipv4.method manual ipv4.addresses 192.168.1.50/24 ipv4.gateway 192.168.1.1 ipv4.dns "1.1.1.1 9.9.9.9"
```

```bash
sudo nmcli con up "<connection name>"
```

### 4.3 Wi-Fi power saving off (Wi-Fi only)

Power saving makes the Intel card drop SSH sessions and add latency.

```bash
printf '[connection]\nwifi.powersave = 2\n' | sudo tee /etc/NetworkManager/conf.d/wifi-powersave-off.conf
```

```bash
sudo systemctl restart NetworkManager
```

---

## 5. Base system

### 5.1 Updates and essentials

```bash
sudo apt update && sudo apt full-upgrade -y
```

```bash
sudo apt install -y curl wget ca-certificates gnupg git build-essential ripgrep zstd jq unzip htop ncdu lm-sensors smartmontools unattended-upgrades apt-listchanges ufw fail2ban zram-tools
```

- `ripgrep`: the backend's `search` tool uses it (CI installs it too).
- `zstd`: unpacks the gVisor release.
- `lm-sensors`, `smartmontools`: watch temperature (`sensors`) and SSD health (`sudo smartctl -a /dev/sda`).

Turn on automatic security updates:

```bash
sudo dpkg-reconfigure -plow unattended-upgrades
```

Answer **Yes**.

### 5.2 Laptop as a server: lid, sleep, screen

Do not suspend when the lid closes or the machine idles:

```bash
sudo mkdir -p /etc/systemd/logind.conf.d
```

```bash
printf '[Login]\nHandleLidSwitch=ignore\nHandleLidSwitchExternalPower=ignore\nHandleLidSwitchDocked=ignore\nIdleAction=ignore\n' | sudo tee /etc/systemd/logind.conf.d/server.conf
```

```bash
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
```

```bash
sudo systemctl restart systemd-logind
```

Blank the console screen after 60 s (saves the panel and some heat): edit `/etc/default/grub`, add `consoleblank=60` to `GRUB_CMDLINE_LINUX_DEFAULT` (e.g. `"quiet consoleblank=60"`), then:

```bash
sudo update-grub
```

### 5.3 Swap: zram

Compressed swap in RAM absorbs the build spikes far better than swap on the SSD.

```bash
printf 'ALGO=zstd\nPERCENT=50\nPRIORITY=100\n' | sudo tee /etc/default/zramswap
```

```bash
sudo systemctl restart zramswap
```

`swapon --show` now lists `/dev/zram0` (priority 100, used first) and the disk swap partition from the installer (lower priority, fallback).

### 5.4 SSH: keys only

**(Mac)** copy your key:

```bash
ssh-copy-id duy@<server-ip>
```

Check `ssh duy@<server-ip>` logs in without a password, **then** on the server:

```bash
printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin no\n' | sudo tee /etc/ssh/sshd_config.d/10-hardening.conf
```

```bash
sudo systemctl reload ssh
```

### 5.5 Firewall

Nothing is reachable from outside, and only SSH from your own LAN (adjust `192.168.1.0/24` to your subnet; `ip -br addr` shows it). Web and remote SSH traffic arrive through the Cloudflare Tunnel (§6.7), which is an **outbound** connection, so ufw needs no rule for it. Postgres, the backend, Caddy and the runner socket stay on localhost.

**Router:** forward **no** ports to the laptop. If port 22 is forwarded today, remove that forward once the tunnel works: an SSH port open to the internet gets brute-forced around the clock.

```bash
sudo ufw default deny incoming && sudo ufw default allow outgoing
```

```bash
sudo ufw allow from 192.168.1.0/24 to any port 22 proto tcp
```

```bash
sudo ufw enable
```

> Docker publishes container ports by writing its own iptables rules, which bypass ufw. aHoy publishes **no** container ports (the sandbox has no network at all, and Postgres runs natively), so this does not bite here. Keep it that way: do not add `-p` port mappings on this box.

`fail2ban` is active with its default `sshd` jail after install; `sudo fail2ban-client status sshd` shows it.

### 5.6 Time

```bash
timedatectl
```

`System clock synchronized: yes` must show. GitHub App JWTs and OAuth fail with a skewed clock. If it says no: `sudo apt install -y systemd-timesyncd`.

---

## 6. Install the stack

### 6.1 PostgreSQL 16 (PGDG)

```bash
sudo apt install -y postgresql-common
```

```bash
sudo /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh
```

(Press Enter to add the repository.)

```bash
sudo apt install -y postgresql-16 postgresql-client-16
```

Do **not** install the bare `postgresql` package: that pulls Debian's default (17) alongside.

Check it listens only on localhost (the default) and is version 16:

```bash
pg_lsclusters
```

Expected: `16  main  5432  online  postgres  /var/lib/postgresql/16/main`.

Tune it for a small box: create `/etc/postgresql/16/main/conf.d/ahoy.conf`:

```ini
shared_buffers = 512MB
effective_cache_size = 2GB
work_mem = 8MB
maintenance_work_mem = 128MB
max_connections = 50
```

```bash
sudo systemctl restart postgresql
```

The aHoy roles and databases are created in §8.3, after the repo is checked out.

### 6.2 Docker Engine (official repo)

Debian's own `docker.io` lags; the gVisor docs assume Docker's packages.

```bash
sudo install -m 0755 -d /etc/apt/keyrings
```

```bash
sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
```

```bash
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list
```

```bash
sudo apt update && sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin
```

Keep container logs from filling the SSD: write `/etc/docker/daemon.json`:

```json
{
  "log-driver": "local",
  "log-opts": { "max-size": "10m", "max-file": "3" }
}
```

```bash
sudo systemctl restart docker && sudo docker run --rm hello-world
```

### 6.3 gVisor (`runsc`)

Same pinned release and steps as CI's `sandbox` job (`.github/workflows/ci.yml`). Keep the two in step when you bump it.

```bash
cd /tmp && GVISOR_RELEASE=20261102.0 && url="https://storage.googleapis.com/gvisor/releases/release/${GVISOR_RELEASE}/$(uname -m)" && wget -q "${url}/gvisor.tar.zstd" "${url}/gvisor.tar.zstd.sha512" && sha512sum -c gvisor.tar.zstd.sha512
```

```bash
sudo tar --zstd -xf /tmp/gvisor.tar.zstd -C /usr/local/bin
```

```bash
sudo /usr/local/bin/runsc install && sudo systemctl reload docker
```

`runsc install` adds the `runsc` runtime to `/etc/docker/daemon.json` and keeps your log settings. Smoke test:

```bash
sudo docker run --rm --runtime=runsc hello-world
```

The i5-4200U (Haswell) supports gVisor's default `systrap` platform; no KVM setup is needed.

### 6.4 Python tooling: uv

Debian 13's `python3` is 3.13, which satisfies `requires-python = ">=3.12"`. uv installs system-wide so every service user can call it:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sudo env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
```

```bash
uv --version
```

(Read the script first if you like: `curl -LsSf https://astral.sh/uv/install.sh | less`.)

### 6.5 Node 26

Node 26 is the current Active LTS line and matches CI (the frontend needs ≥22). NodeSource provides an apt repo pinned to that major (`setup_26.x`, never `setup_current.x`):

```bash
curl -fsSL https://deb.nodesource.com/setup_26.x -o /tmp/nodesource_setup.sh && less /tmp/nodesource_setup.sh
```

```bash
sudo bash /tmp/nodesource_setup.sh && sudo apt install -y nodejs
```

```bash
node --version && npm --version
```

### 6.6 Caddy

```bash
sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https
```

```bash
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
```

```bash
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
```

```bash
sudo apt update && sudo apt install -y caddy
```

### 6.7 Cloudflare Tunnel (public HTTPS and SSH, no open ports)

With `AHOY_ENV=prod` the backend refuses any `APP_ORIGIN` that is not `https://`, and the session cookie is `__Host-ahoy_sid`, which browsers only keep over HTTPS. A Cloudflare Tunnel solves this without touching the router: `cloudflared` on the laptop opens an outbound connection to Cloudflare, Cloudflare serves `https://ahoy.example.com` with its own certificate, and forwards each request down the tunnel to Caddy on `127.0.0.1:8080`. SSH goes through the same tunnel, protected by Cloudflare Access.

```
browser ──HTTPS──▶ Cloudflare edge ◀══ tunnel (outbound from laptop) ══ cloudflared ──▶ Caddy 127.0.0.1:8080 ──▶ backend 127.0.0.1:4317
your Mac ──cloudflared access ssh──▶ Cloudflare Access ══ tunnel ══ cloudflared ──▶ sshd 127.0.0.1:22
```

What this means for aHoy:

- **Cloudflare decrypts the traffic at its edge.** It sees cookies, API responses and uploaded documents in plaintext on their way through. That is a third party in the data path, like Gemini already is for model context; note it in your privacy notice before real users sign in.
- **GitHub webhooks now work**: `https://ahoy.example.com/webhooks/github` is publicly reachable through the tunnel.
- **The `/auth/*` rate limit** from `spec/platform.md` can be a Cloudflare rate-limiting rule (the free plan includes one) instead of a custom Caddy build.
- **SSE** (step events) works through the tunnel. Cloudflare closes idle connections after 100 s; `sse-starlette` sends a ping every 15 s, so streams stay open.
- Free-plan upload limit is 100 MB per request, above aHoy's 21 MB.

**1. Install `cloudflared`** from Cloudflare's apt repo (no LTS track; stable channel). Cross-check the key file name on <https://pkg.cloudflare.com/> if this fails, since Cloudflare rotates it occasionally:

```bash
sudo mkdir -p --mode=0755 /usr/share/keyrings && curl -fsSL https://pkg.cloudflare.com/cloudflare-public-v2.gpg | sudo tee /usr/share/keyrings/cloudflare-public-v2.gpg >/dev/null
```

```bash
echo 'deb [signed-by=/usr/share/keyrings/cloudflare-public-v2.gpg] https://pkg.cloudflare.com/cloudflared any main' | sudo tee /etc/apt/sources.list.d/cloudflared.list
```

```bash
sudo apt update && sudo apt install -y cloudflared
```

**2. Create the tunnel** in the Cloudflare dashboard → **Zero Trust → Networks → Tunnels → Create a tunnel** → type **Cloudflared** → name `ahoy-server`. On the "Install connector" page choose **Debian, 64-bit** and copy only the last command, the one with the token:

```bash
sudo cloudflared service install <token from the dashboard>
```

The token is a secret (anyone holding it can run your tunnel). Don't paste it into notes or chat. The tunnel shows **Healthy** in the dashboard within a few seconds.

**3. Public hostnames** (same tunnel → **Public Hostname → Add**):

| Subdomain / domain | Service type | URL |
|---|---|---|
| `ahoy` . `example.com` | HTTP | `localhost:8080` |
| `ssh` . `example.com` | SSH | `localhost:22` |

Cloudflare creates the DNS records itself. Caddy only listens on localhost over plain HTTP; TLS is Cloudflare's job.

**4. Protect SSH with Cloudflare Access.** Zero Trust → **Access → Applications → Add an application → Self-hosted** → domain `ssh.example.com` → policy **Allow**, *Include → Emails* → your own email address. Now nobody reaches `sshd` through the tunnel without first logging in to Cloudflare as you, *and* they still need your SSH key.

Do **not** put Access in front of `ahoy.example.com` unless you add a **Bypass** policy for the path `/webhooks/*`: GitHub can't log in to Access, so webhook deliveries would be blocked. aHoy already has its own GitHub sign-in, so leaving the app public behind the tunnel is fine.

**5. Cloudflare settings for the app hostname** (dashboard → your domain):

- **SSL/TLS → Edge Certificates:** *Always Use HTTPS* on; *HSTS* on (max-age 6 months, no preload until you are sure).
- **Caching → Cache Rules:** add a rule *URI Path starts with `/api/` OR `/auth/` OR `/webhooks/`* → **Bypass cache**. Cloudflare does not cache these by default, but the rule makes it explicit.
- **Security → WAF → Rate limiting rules:** *URI Path starts with `/auth/`*, 20 requests per 10 seconds per IP → Block for 10 s. This is the `/auth/*` rate limit.
- **Security → WAF → Custom rules:** *URI Path starts with `/webhooks/`* → **Skip** (Bot Fight Mode and Browser Integrity Check), so GitHub's deliveries are not challenged. If *Bot Fight Mode* is on for the zone, it can still block them; leave it off on the free plan.

**6. SSH from your Mac.** Install the client and add a host alias:

```bash
brew install cloudflared
```

Add to `~/.ssh/config` on the Mac:

```
Host ahoy-ssh
  HostName ssh.example.com
  User duy
  ProxyCommand /opt/homebrew/bin/cloudflared access ssh --hostname %h
```

```bash
ssh ahoy-ssh
```

The first time, a browser opens for the Access login; after that it's a normal SSH session from anywhere. At home you can still use `ssh duy@<lan-ip>` directly (ufw allows the LAN).

This guide calls the app hostname (`ahoy.example.com`) `HOST` from here on.

---

## 7. Users and directories

```bash
sudo adduser --system --group --home /opt/ahoy --shell /bin/bash ahoy
```

```bash
sudo usermod -aG docker ahoy
```

```bash
sudo install -d -o ahoy -g ahoy -m 0750 /var/lib/ahoy /var/lib/ahoy/repo-cache /var/lib/ahoy/docs
```

```bash
sudo install -d -o root -g ahoy -m 0750 /etc/ahoy
```

> Membership in `docker` is root-equivalent. That is acceptable on a single-purpose box where `ahoy` already runs the sandbox runner (which must drive Docker), but do not add other users to `docker`.

---

## 8. First deploy by hand

### 8.1 Check out the repo

The repo is on GitHub. If it is private, give the server read access with a **deploy key**:

```bash
sudo -iu ahoy ssh-keygen -t ed25519 -N '' -f /opt/ahoy/.ssh/id_ed25519 -C ahoy-server-deploy
```

```bash
sudo cat /opt/ahoy/.ssh/id_ed25519.pub
```

GitHub → repo **Settings → Deploy keys → Add deploy key**, paste it, leave *Allow write access* **off**. Then:

```bash
sudo -iu ahoy git clone git@github.com:mango2jz/aHoy.git /opt/ahoy/app
```

(Public repo: `sudo -iu ahoy git clone https://github.com/mango2jz/aHoy.git /opt/ahoy/app`.)

### 8.2 The environment file

Generate secrets on the server:

```bash
openssl rand -base64 24   # run 3 times: owner password, app password, webhook secret
```

```bash
python3 -c "import base64,secrets;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"   # TOKEN_ENCRYPTION_KEY
```

Create a **separate GitHub App for this server** ("aHoy staging"), so its keys and callback are not shared with your dev App: GitHub → Settings → Developer settings → GitHub Apps → New.

- Callback URL: `https://HOST/auth/github/callback`
- Permissions: **Contents: read**, **Metadata: read**, nothing else (SPEC invariant).
- Webhook: **active**, URL `https://HOST/webhooks/github`, secret = the `GITHUB_WEBHOOK_SECRET` you generated. The tunnel makes it reachable.
- Generate a private key, copy the `.pem` to the server as `/etc/ahoy/github-app.pem` (`sudo chown root:ahoy`, `sudo chmod 0640`).

Write `/etc/ahoy/ahoy.env` (`sudo nano /etc/ahoy/ahoy.env`), then `sudo chown root:ahoy /etc/ahoy/ahoy.env && sudo chmod 0640 /etc/ahoy/ahoy.env`:

```ini
AHOY_ENV=prod
APP_ORIGIN=https://HOST
TRUSTED_PROXY_IPS=127.0.0.1

# Database (ahoy_app at runtime, ahoy_owner for migrations)
AHOY_OWNER_PASSWORD=<owner password>
AHOY_APP_PASSWORD=<app password>
DATABASE_URL=postgresql+asyncpg://ahoy_app:<app password>@127.0.0.1:5432/ahoy
MIGRATION_DATABASE_URL=postgresql+asyncpg://ahoy_owner:<owner password>@127.0.0.1:5432/ahoy

# Secrets
GEMINI_API_KEY=<key>
TOKEN_ENCRYPTION_KEY=<from the python one-liner>
GITHUB_APP_PRIVATE_KEY_FILE=/etc/ahoy/github-app.pem
GITHUB_CLIENT_SECRET=<from the App page>
GITHUB_WEBHOOK_SECRET=<random>

# GitHub App (non-secret)
GITHUB_APP_ID=<id>
GITHUB_APP_SLUG=<slug>
GITHUB_CLIENT_ID=<client id>

# Sandbox and storage
RUNNER_SOCKET=/run/ahoy/runner.sock
AHOY_SANDBOX_RUNTIME=runsc
AHOY_SANDBOX_IMAGE=ahoy-sandbox:local
REPO_CACHE_DIR=/var/lib/ahoy/repo-cache
REPO_CACHE_MAX_GB=20
DOC_STORE_DIR=/var/lib/ahoy/docs

# Small box: fewer parallel steps than the default 8
MAX_CONCURRENT_STEPS=3
USER_MAX_RUNNING_STEPS=2

# Ignore any stray .env in the checkout
AHOY_NO_ENV_FILE=1
```

If a password contains `@`, `/`, `:` or `%`, URL-encode it inside the two `*_URL` lines (or regenerate one without them: `openssl rand -hex 24`).

### 8.3 Database roles

`deploy/db/bootstrap.sh` creates `ahoy_owner`, `ahoy_app`, `ahoy_purge` and the `ahoy` / `ahoy_test` databases. Run it as the `postgres` superuser over the local socket:

```bash
sudo bash -c 'set -a; . /etc/ahoy/ahoy.env; set +a; cd /opt/ahoy/app && sudo -u postgres --preserve-env=AHOY_OWNER_PASSWORD,AHOY_APP_PASSWORD bash deploy/db/bootstrap.sh'
```

It prints `aHoy roles and databases are ready.` It is safe to re-run (it resets passwords to the env file's values).

### 8.4 Build and migrate

Run as `ahoy` with the env loaded:

```bash
sudo -iu ahoy bash -c 'set -a; . /etc/ahoy/ahoy.env; set +a; cd /opt/ahoy/app/backend && uv sync --locked --no-dev && uv run --no-sync alembic upgrade head'
```

```bash
sudo -iu ahoy bash -c 'cd /opt/ahoy/app/frontend && npm ci && npm run build'
```

```bash
sudo -iu ahoy docker build -t ahoy-sandbox:local /opt/ahoy/app/runner
```

### 8.5 systemd services

`/etc/systemd/system/ahoy-runner.service`:

```ini
[Unit]
Description=aHoy sandbox runner
After=docker.service
Requires=docker.service

[Service]
User=ahoy
Group=ahoy
SupplementaryGroups=docker
EnvironmentFile=/etc/ahoy/ahoy.env
WorkingDirectory=/opt/ahoy/app/backend
RuntimeDirectory=ahoy
RuntimeDirectoryMode=0750
RuntimeDirectoryPreserve=yes
ExecStart=/opt/ahoy/app/backend/.venv/bin/ahoy-runner
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
```

`/etc/systemd/system/ahoy.service`:

```ini
[Unit]
Description=aHoy backend
After=network-online.target postgresql.service ahoy-runner.service
Wants=network-online.target
Requires=postgresql.service ahoy-runner.service

[Service]
User=ahoy
Group=ahoy
EnvironmentFile=/etc/ahoy/ahoy.env
WorkingDirectory=/opt/ahoy/app/backend
ExecStart=/opt/ahoy/app/backend/.venv/bin/ahoy serve --port 4317
Restart=on-failure
RestartSec=3
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/ahoy /run/ahoy
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now ahoy-runner ahoy
```

```bash
curl -s http://127.0.0.1:4317/api/health
```

If a service fails: `journalctl -u ahoy -n 50 --no-pager` (config errors name the missing setting, never its value).

### 8.6 Caddy

Caddy sits behind `cloudflared`, so it listens on localhost over plain HTTP and leaves TLS and HSTS to Cloudflare (§6.7 step 5). It trusts only the local tunnel for forwarded headers and takes the real client IP from Cloudflare's `Cf-Connecting-IP`.

`/etc/caddy/Caddyfile`:

```caddy
{
	auto_https off
	servers {
		trusted_proxies static 127.0.0.1/32 ::1/128
		client_ip_headers Cf-Connecting-IP X-Forwarded-For
	}
}

http://:8080 {
	bind 127.0.0.1
	encode zstd gzip

	# 21 MB on the upload route only (spec/platform.md), 1 MB everywhere else.
	@upload path /api/sessions/upload*
	request_body @upload {
		max_size 21MB
	}
	@notupload not path /api/sessions/upload*
	request_body @notupload {
		max_size 1MB
	}

	@app path /api/* /auth/* /webhooks/*
	handle @app {
		reverse_proxy 127.0.0.1:4317 {
			flush_interval -1   # SSE step events stream through immediately
		}
	}

	handle {
		root * /opt/ahoy/app/frontend/dist
		try_files {path} /index.html
		file_server
	}
}
```

Check the upload route's real path against `backend/src/ahoy/api/sessions.py` when T44 lands; it does not exist yet. The `/auth/*` rate limit is the Cloudflare rule from §6.7 step 5.

Caddy runs as user `caddy`, which must read `dist`:

```bash
sudo chmod o+x /opt/ahoy /opt/ahoy/app /opt/ahoy/app/frontend
```

```bash
sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy
```

Check locally first, then through the tunnel:

```bash
curl -s http://127.0.0.1:8080/api/health
```

From any browser open `https://HOST`: you should get the sign-in page, and "Sign in with GitHub" should round-trip through your staging App. In the App's **Advanced** tab, the webhook's *Recent Deliveries* should show the ping as delivered (200).

---

## 9. The deploy script

`/opt/ahoy/deploy.sh` (owned by root, mode 0755): one command that takes a commit SHA and does everything §8.4 did, then restarts.

```bash
#!/usr/bin/env bash
# Usage: deploy.sh <commit-sha>   (run as root via sudo; does the work as user ahoy)
set -euo pipefail
sha="${1:?commit sha required}"
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo "not a full sha: $sha" >&2; exit 2; }

as_ahoy() { sudo -u ahoy -H bash -c "set -a; . /etc/ahoy/ahoy.env; set +a; $1"; }

as_ahoy "cd /opt/ahoy/app && git fetch --quiet origin && git checkout --quiet --detach $sha"
as_ahoy "cd /opt/ahoy/app/backend && uv sync --locked --no-dev"
as_ahoy "cd /opt/ahoy/app/backend && uv run --no-sync alembic upgrade head"
as_ahoy "cd /opt/ahoy/app/frontend && npm ci --no-audit --no-fund && npm run build"
as_ahoy "docker build --quiet -t ahoy-sandbox:local /opt/ahoy/app/runner"

systemctl restart ahoy-runner ahoy
for _ in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:4317/api/health >/dev/null; then
    echo "deployed $sha"; exit 0
  fi
  sleep 1
done
echo "health check failed after deploy of $sha" >&2
journalctl -u ahoy -n 40 --no-pager >&2
exit 1
```

```bash
sudo chown root:root /opt/ahoy/deploy.sh && sudo chmod 0755 /opt/ahoy/deploy.sh
```

Test it by hand with the current commit:

```bash
sudo /opt/ahoy/deploy.sh "$(sudo -u ahoy git -C /opt/ahoy/app rev-parse HEAD)"
```

Rolling back is the same command with an older SHA. Migrations are not rolled back automatically; if a release added one, run `alembic downgrade <rev>` by hand first (as `ahoy` with the env loaded).

---

## 10. CI/CD: GitHub Actions self-hosted runner

Your existing `ci.yml` keeps running on GitHub's hosted runners (tests, lint, E2E, sandbox suite). The laptop only does the **CD** part: when CI passes on `main`, a job on the laptop runs `deploy.sh` with that commit.

### 10.1 Safety first

A self-hosted runner executes whatever workflow code reaches it. On a **public** repo, a fork's pull request could target it. So:

- Keep the repo **private**, or in repo **Settings → Actions → General** set "Fork pull request workflows" to require approval for all outside contributors.
- Only the deploy workflow below uses `runs-on: [self-hosted, ahoy-server]`, and it only triggers from `main`.
- The runner user gets exactly one sudo command: `deploy.sh`.

### 10.2 Install the runner

```bash
sudo adduser --disabled-password --gecos '' ghrunner
```

```bash
echo 'ghrunner ALL=(root) NOPASSWD: /opt/ahoy/deploy.sh' | sudo tee /etc/sudoers.d/ghrunner-deploy && sudo chmod 0440 /etc/sudoers.d/ghrunner-deploy
```

On GitHub: repo **Settings → Actions → Runners → New self-hosted runner → Linux x64**. It shows download, checksum and `config.sh` commands with a one-time token. Run them as `ghrunner`:

```bash
sudo -iu ghrunner
```

```bash
mkdir actions-runner && cd actions-runner
```

Paste GitHub's `curl -o actions-runner-linux-x64-….tar.gz …`, the `shasum` check and `tar xzf` lines, then:

```bash
./config.sh --url https://github.com/mango2jz/aHoy --token <token from the page> --name ahoy-server --labels ahoy-server --unattended
```

```bash
exit
```

Install it as a service (from `ghrunner`'s directory, as your sudo user):

```bash
cd /home/ghrunner/actions-runner && sudo ./svc.sh install ghrunner && sudo ./svc.sh start
```

The runner now shows **Idle** on the Runners page. It connects outward over HTTPS; no port is opened.

### 10.3 The deploy workflow

Add `.github/workflows/deploy.yml` to the repo:

```yaml
name: Deploy

on:
  workflow_run:
    workflows: [CI]
    types: [completed]
    branches: [main]
  workflow_dispatch:
    inputs:
      sha:
        description: Commit SHA to deploy (default: tip of main)
        required: false

permissions:
  contents: read

concurrency:
  group: deploy-ahoy-server
  cancel-in-progress: false

jobs:
  deploy:
    if: >-
      github.event_name == 'workflow_dispatch' ||
      (github.event.workflow_run.conclusion == 'success' &&
       github.event.workflow_run.event == 'push')
    runs-on: [self-hosted, ahoy-server]
    environment: ahoy-server
    steps:
      - name: Deploy
        env:
          SHA: ${{ inputs.sha || github.event.workflow_run.head_sha || github.sha }}
        run: sudo /opt/ahoy/deploy.sh "$SHA"
```

- `workflow_run` fires only after **CI** finishes; the `if` deploys only green pushes to `main`.
- `workflow_dispatch` lets you redeploy or roll back from the Actions tab with any SHA.
- `environment: ahoy-server` (create it under **Settings → Environments**) lets you add a manual approval or restrict it to `main` later.
- The job does not check out code: the server pulls the exact SHA with its own read-only deploy key.

Push it to `main`; after CI goes green, the Deploy run appears and the laptop updates itself.

---

## 11. Day-two operations

### Backups

Nightly `pg_dump` with 14 days kept. `/etc/systemd/system/ahoy-backup.service`:

```ini
[Unit]
Description=aHoy database backup

[Service]
Type=oneshot
User=postgres
ExecStart=/bin/bash -c 'pg_dump -Fc ahoy > /var/backups/ahoy/ahoy-$(date +%%F).dump && find /var/backups/ahoy -name "*.dump" -mtime +14 -delete'
```

`/etc/systemd/system/ahoy-backup.timer`:

```ini
[Unit]
Description=Nightly aHoy database backup

[Timer]
OnCalendar=*-*-* 03:30
Persistent=true

[Install]
WantedBy=timers.target
```

```bash
sudo install -d -o postgres -g postgres -m 0700 /var/backups/ahoy && sudo systemctl daemon-reload && sudo systemctl enable --now ahoy-backup.timer
```

A backup on the same SSD protects against mistakes, not a dead disk. Copy the dumps off the box regularly, e.g. from the Mac: `rsync -a ahoy-ssh:/var/backups/ahoy/ ~/Backups/ahoy/` (give `duy` read access to the folder first, or pull with `sudo`). Restore test: `pg_restore -d <empty db> <file>.dump`.

Documents in `/var/lib/ahoy/docs` are not a cache (D23): back them up the same way. `/var/lib/ahoy/repo-cache` is a cache and can be skipped.

### Disk

128 GB fills up with Docker build layers and npm caches:

```bash
df -h / && sudo docker system df
```

```bash
sudo docker builder prune -af --filter until=168h
```

Keep `REPO_CACHE_MAX_GB` well below free space.

### Health at a glance

```bash
systemctl status ahoy ahoy-runner postgresql caddy cloudflared docker --no-pager
```

```bash
journalctl -u ahoy -f
```

```bash
sensors && sudo smartctl -H /dev/sda
```

### Updating pinned tools

- **gVisor:** bump `GVISOR_RELEASE` in `ci.yml` first; when CI's sandbox job passes, repeat §6.3 on the server with the same value.
- **Node / uv / Docker / Caddy / Postgres minor versions:** `sudo apt update && sudo apt upgrade` (uv: `sudo uv self update` won't work for a root-installed copy; rerun the §6.4 installer).

---

## 12. Not covered yet / known gaps

- **Cloudflare outage = app outage.** If Cloudflare or the tunnel is down, the app and remote SSH are unreachable; SSH on the LAN still works. `systemctl status cloudflared` and the dashboard's tunnel status show which side failed.
- **`ahoy-extract` image.** `runner/extract.Dockerfile` does not exist yet (Phase 8, v6). When it lands, add a `docker build -t ahoy-extract:local -f runner/extract.Dockerfile runner/` line to `deploy.sh`.
- **Static UI from FastAPI.** The spec's "single-origin run" has the backend serve `frontend/dist`. `app.py` has no static mount yet, so Caddy serves it. Either way the browser sees one origin, which is what the CSRF check needs.
- **Running the CI suites on the laptop.** Possible (it has Docker, gVisor, Postgres 16 and Node), but test databases and Playwright browsers on 8 GB slow the server down. Keep tests on GitHub-hosted runners and use the laptop for deploys.

## Checklist

- [ ] BIOS: AHCI, UEFI, AC recovery
- [ ] Debian 13 netinst, no desktop, SSH server + standard utilities
- [ ] NetworkManager, fixed IP, Wi-Fi powersave off
- [ ] Updates, unattended-upgrades, lid/sleep off, zram, SSH keys only, ufw
- [ ] PostgreSQL 16, Docker, gVisor, uv, Node 26, Caddy, cloudflared
- [ ] Tunnel with app + SSH hostnames, Access on SSH, no router port forwards
- [ ] `ahoy` user, `/etc/ahoy/ahoy.env`, staging GitHub App
- [ ] Bootstrap roles, migrate, build, sandbox image
- [ ] `ahoy-runner` + `ahoy` services, Caddy, `https://HOST` signs in, webhook delivers
- [ ] `deploy.sh`, self-hosted runner, `deploy.yml`, first automatic deploy
- [ ] Backup timer and an off-box copy
