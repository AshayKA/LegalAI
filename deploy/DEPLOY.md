# Deploying Catalyst LegalAI on Oracle Cloud (Always Free)

A single-node production deploy: **gunicorn** (1 worker + threads) behind
**Caddy** (automatic HTTPS), kept alive by **systemd**, on an Oracle
**Always-Free ARM** VM with a persistent disk.

> You run these steps; I (Claude) can guide you live — paste any error output
> and I'll help fix it. I cannot log into your Oracle account or SSH for you.

---

## 0. What you need first
- An **Oracle Cloud** account (free): https://www.oracle.com/cloud/free/
- A **domain** *or* a free subdomain from https://www.duckdns.org (needed for HTTPS).
- Your **Google AI Studio API key** (the free one works to start; swap the paid
  key into `.env` later — just restart the service).

---

## 1. Create the VM (Oracle console, ~10 min)
1. Console → **Compute → Instances → Create Instance**.
2. **Image & shape:** Canonical **Ubuntu 24.04**, shape **VM.Standard.A1.Flex**
   (Ampere ARM — "Always Free"). Give it ~**1–2 OCPU / 6–12 GB RAM** (all free).
3. **Add your SSH key** (paste your `~/.ssh/id_ed25519.pub`; create one with
   `ssh-keygen -t ed25519` if needed).
4. Create. Note the **public IP**.

> If you hit "out of capacity" for ARM, try a different Availability Domain or
> region — it's a common Always-Free hiccup.

## 2. Open the firewall — the Oracle gotcha (do BOTH)
Oracle blocks everything but SSH by default, in **two** places:

**(a) OCI Security List** (console): VCN → your subnet → Security List → add
**Ingress** rules: source `0.0.0.0/0`, TCP ports **80** and **443**.

**(b) The VM's own iptables** (Ubuntu images ship locked down). SSH in first:
```bash
ssh ubuntu@YOUR_PUBLIC_IP
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80  -j ACCEPT
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save
```

## 3. Install system packages
```bash
sudo apt update && sudo apt -y upgrade
sudo apt -y install python3.12 python3.12-venv python3-pip git
# Optional: OCR for scanned PDFs
sudo apt -y install tesseract-ocr
```

## 4. Get the code + dependencies
```bash
cd ~
git clone <YOUR_REPO_URL> LegalAI      # or scp the LegalAI/ folder up
cd LegalAI
python3.12 -m venv .venv
./.venv/bin/pip install --upgrade pip
./.venv/bin/pip install -r requirements.txt   # ARM wheels; takes a few minutes
```

## 5. Configure `.env`
```bash
cp .env.production.example .env
python3 -c "import secrets; print(secrets.token_hex(32))"   # paste into FLASK_SECRET_KEY
nano .env
```
Set at minimum: `GOOGLE_API_KEY`, `FLASK_SECRET_KEY`, `ADMIN_EMAIL`,
`ADMIN_PASSWORD`. Keep `FLASK_DEBUG=false`, `BEHIND_PROXY=true`,
`COOKIE_SECURE=true`.

Quick check it boots:
```bash
./.venv/bin/gunicorn -c gunicorn.conf.py wsgi:app   # Ctrl+C after "Booting worker"
```

## 6. Run it as a service (systemd)
```bash
sudo cp deploy/catalyst-legalai.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now catalyst-legalai
sudo systemctl status catalyst-legalai      # should be "active (running)"
```
App now listens on `127.0.0.1:8000` (not public yet — Caddy exposes it).

## 7. HTTPS with Caddy
```bash
sudo apt -y install debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt update && sudo apt -y install caddy

sudo cp deploy/Caddyfile /etc/caddy/Caddyfile
sudo nano /etc/caddy/Caddyfile     # replace example.com with your domain/DuckDNS
sudo systemctl reload caddy
```
Point your domain's **A record** at the VM's public IP first. Caddy fetches a
TLS cert automatically. Visit **https://your-domain** — you should see the
landing page.

## 8. First login
Log in with the `ADMIN_EMAIL` / `ADMIN_PASSWORD` you set → you land on `/admin`.
**Change the admin password** (via the panel or `.env` + restart).

---

## Operating it

**Update after code changes**
```bash
cd ~/LegalAI && git pull
./.venv/bin/pip install -r requirements.txt
sudo systemctl restart catalyst-legalai
```

**Logs**
```bash
sudo journalctl -u catalyst-legalai -f      # app/gunicorn
sudo journalctl -u caddy -f                  # TLS / proxy
```

**Back up your data** (single VM = no safety net otherwise)
```bash
# nightly snapshot of the whole data dir (DB, vectors, uploads, users.json)
tar czf ~/legalai-backup-$(date +%F).tgz -C ~/LegalAI data
# better: copy off-box, e.g. to Oracle Object Storage or rclone to a bucket
```

**Swap to the paid Gemini key later**
```bash
nano ~/LegalAI/.env        # update GOOGLE_API_KEY
sudo systemctl restart catalyst-legalai
```

---

## Notes & limits (single-node MVP)
- **One gunicorn worker** by design (in-memory job tracker + per-process Chroma).
  Scale by giving the VM more threads/RAM. Going multi-worker/multi-machine
  needs the Path-B refactor (Qdrant + Postgres + object storage + shared jobs).
- Keep `RAG_USE_RERANKER=false` — the cross-encoder pulls in torch and will eat
  RAM you don't need.
- Throughput is ultimately capped by your **Gemini quota**, not the VM.
