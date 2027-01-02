# Deploy ClearCite on Oracle Cloud Always Free ($0)

A persistent ARM VM (2 OCPU / 12 GB RAM) costs nothing on Oracle's Always
Free tier and comfortably runs this app with YOLO/vision enabled.

## 0. Create the VM (once, in your browser)

1. Sign up at <https://signup.oraclecloud.com> (card is for identity
   verification only — a temporary hold, no charges on Always Free shapes;
   pick your home region carefully, it can't be changed later).
2. Console → **Compute → Instances → Create instance**
   - Shape: **VM.Standard.A1.Flex** (Arm), 2 OCPUs / 12 GB (the Always Free max)
   - Image: **Ubuntu 24.04** (Always Free eligible)
   - Boot volume: default 47 GB is fine (200 GB free total per tenancy)
   - SSH keys: paste your public key (generate with `ssh-keygen -t ed25519`)
   - Networking: create/select a VCN with a public subnet; note the public IP
3. SSH in: `ssh ubuntu@<public-ip>` (Ubuntu images default user is `ubuntu`).

## 1. Install Docker on the VM

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER && newgrp docker   # log out/in if needed
```

## 2. Clone + configure

```bash
git clone https://github.com/DipanshuAmbilkar03/vigil.git ~/vigil && cd ~/vigil
cp deploy/oracle/.env.oracle .env
$EDITOR .env   # copy the secret values from your local machine's .env
```

Required secrets in `.env` (same names as local dev):
`VIGIL_ADMIN_PASSWORD`, `VIGIL_SESSION_SECRET`, `VIGIL_API_KEY`,
`VIGIL_GOOGLE_CLIENT_ID`, `VIGIL_GOOGLE_CLIENT_SECRET`,
`VIGIL_GOOGLE_REDIRECT_URI=https://<your-domain-or-ip>/auth/google/callback`,
`VIGIL_OPENAI_API_KEY`, `VIGIL_OPENAI_BASE_URL`, `VIGIL_REASONING_MODEL`,
`VIGIL_FAST_MODEL`, `VIGIL_CHAT_MAX_TOKENS=4000`.

Also add the VM callback URI to your Google OAuth client
(**Authorized redirect URIs**) before testing Google sign-in.

## 3. Run it

```bash
docker compose -f deploy/oracle/docker-compose.yml up -d --build
curl -s http://127.0.0.1:8000/health        # {"status":"ok"}
curl -s http://127.0.0.1:8000/auth/status   # google:true etc.
```

Test from your laptop without opening ports to the world:

```bash
ssh -L 8000:127.0.0.1:8000 ubuntu@<vm-ip>   # then open http://localhost:8000/app/
```

## 4. (Optional) HTTPS with Caddy + your domain

1. Point your domain's DNS **A record** at the VM's public IP.
2. Open ports 80/443 in the VM's security list / NSG.
3. Replace `vigil.example.com` in `deploy/oracle/caddy/Caddyfile`, then:

```bash
sudo tee /etc/caddy/Caddyfile < deploy/oracle/caddy/Caddyfile
sudo systemctl reload caddy   # install Caddy first: https://caddyserver.com/docs/install
```

Google OAuth then uses `https://<your-domain>/auth/google/callback` —
add that URI in the Google console and set `VIGIL_GOOGLE_REDIRECT_URI`
accordingly, then `docker compose ... restart vigil`.

## Notes / limits

- Data persists in the `vigil-data` Docker volume (SQLite + vector store).
  Back up with `docker run --rm -v vigil_vigil-data:/data -v $PWD:/backup alpine cp /data/vigil.db /backup/`.
- Idle Always Free instances can be reclaimed if CPU/network/memory stay
  under 20% for 7 days — occasional normal use avoids this.
- Only ONE free account per person; don't create multiples.
