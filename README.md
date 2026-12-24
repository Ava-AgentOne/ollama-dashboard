<div align="center">

<img src="https://raw.githubusercontent.com/Ava-AgentOne/ollama-dashboard/main/icon.png" alt="ollama-dashboard" width="150">

# 📊 ollama-dashboard

**Real-Time Monitoring Dashboard for Ollama**

[![Build & Push to GHCR](https://github.com/Ava-AgentOne/ollama-dashboard/actions/workflows/build.yml/badge.svg)](https://github.com/Ava-AgentOne/ollama-dashboard/actions/workflows/build.yml)
[![GHCR](https://img.shields.io/badge/GHCR-ollama--dashboard-blue?logo=github)](https://github.com/Ava-AgentOne/ollama-dashboard/pkgs/container/ollama-dashboard)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Unraid](https://img.shields.io/badge/Unraid-Compatible-orange?logo=unraid)](https://unraid.net)

*Monitor your Ollama instance in style — track models, requests, tokens, and performance in real time.*

---

</div>

## 📖 What Is This?

**ollama-dashboard** is a lightweight monitoring dashboard for [Ollama](https://ollama.com). It provides real-time visibility into your LLM server: which models are loaded, how fast they're generating, request history with token counts, and built-in benchmarking.

Designed as a companion to [ollama-intel](https://github.com/Ava-AgentOne/ollama-intel) but works with **any Ollama instance**.

### 🎯 Who Is This For?

- **Home lab users** running Ollama who want visibility into their LLM server
- **Unraid users** looking for a clean monitoring solution
- Anyone who wants to **track performance** and **benchmark models** on their hardware

## ✨ Features

| Feature | Description |
|---------|-------------|
| 📡 **Live Status** | Real-time model loading/unloading detection |
| 📜 **Request History** | Tracks all API requests with model name, tokens, and duration |
| 🔀 **API Proxy** | Transparent Ollama proxy (port 11434) — captures token stats from every request |
| 🌐 **OpenAI-Compatible Tracking** | Tracks `/v1/` endpoints (OpenAI, Anthropic formats) with full token stats |
| 🛡️ **Nemo Guardrails** | Optional safety gate — pre-check every request via NVIDIA Nemo Guardrails before forwarding |
| 📝 **Prompt Logging** | Opt-in full input/output text logging for request forensics and debugging |
| ⚡ **Benchmarking** | Run speed tests against any loaded model with detailed metrics |
| 🎨 **6 Visual Themes** | 3 themes (Terminal, Cyberpunk, Ocean) × 2 modes (Dark/Light) |
| 🔄 **Update Checker** | Monitors Python package versions and base image status |
| 📦 **History Export** | Export, trim, and clear request history as JSON |
| 🔒 **Deduplication** | Hash-based log entry deduplication prevents duplicates |
| 📈 **Token Tracking** | Full token tracking via proxy — prompt tokens, generation tokens, tok/s |
| 🔐 **Password Login** | Optional login page (`DASHBOARD_PASSWORD`); you stay logged in for 30 days |
| 🏷️ **Client Names** | Give client IPs a name and icon, so history shows "Open WebUI" instead of an address — under **Settings** or with `CLIENT_MAP` |
| ⚙️ **Settings Page** | Poll interval, history retention, prompt logging, client names, and theme sync across browsers, saved in the data folder |
| 📲 **Install as an App** | Add the dashboard to a phone or desktop home screen, and it opens in its own window |

## 🎨 Themes

The dashboard ships with **3 themes**, each with dark and light modes:

| Theme | Style | Best For |
|-------|-------|----------|
| 🖥️ **Terminal** | Monospace, green-on-dark hacker aesthetic | Classic terminal lovers |
| 🌆 **Cyberpunk** | Neon gradients, futuristic UI | Sci-fi enthusiasts |
| 🌊 **Ocean** | Calm blues, clean typography | Easy on the eyes |

## 🚀 Quick Start

### Docker Run (Standard Bridge)

```bash
docker run -d \
  --name ollama-dashboard \
  --restart unless-stopped \
  -p 8088:8088 \
  -v /mnt/user/appdata/ollama-dashboard:/data \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  -e OLLAMA_URL=http://<OLLAMA_IP>:11434 \
  -e OLLAMA_CONTAINER=ollama-intel \
  -e POLL_INTERVAL=5 \
  -e DASHBOARD_PASSWORD=<YOUR_PASSWORD> \
  ghcr.io/ava-agentone/ollama-dashboard:latest
```

> Replace `<OLLAMA_IP>` with the IP of your Ollama container, and `<YOUR_PASSWORD>` with a password for the dashboard. The password is optional but recommended: without it, anyone who can reach port 8088 can use the dashboard, change its settings and read logged prompts.

> Access the dashboard at `http://<your-server-ip>:8088`

### Unraid (br0 / macvlan)

If you prefer the container to have its own IP on your LAN (common on Unraid):

```bash
docker run -d \
  --name ollama-dashboard \
  --restart unless-stopped \
  --network br0 \
  --ip <YOUR_IP> \
  -v /mnt/user/appdata/ollama-dashboard:/data \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  -e OLLAMA_URL=http://<OLLAMA_IP>:11434 \
  -e OLLAMA_CONTAINER=ollama-intel \
  -e POLL_INTERVAL=5 \
  -e DASHBOARD_PASSWORD=<YOUR_PASSWORD> \
  ghcr.io/ava-agentone/ollama-dashboard:latest
```

> Replace `<YOUR_IP>` with a free static IP on your LAN, `<OLLAMA_IP>` with the IP of your Ollama container, and `<YOUR_PASSWORD>` with a password for the dashboard.

> ⚠️ **Networking Note**: If your Ollama container runs on br0 (macvlan), the dashboard must also be on br0. Linux hosts cannot reach their own macvlan containers — so using `host` networking for the dashboard while Ollama is on br0 will result in "No route to host" errors.

> The `docker.sock` line in both examples is optional and gives the container full control of Docker — see [Docker Socket (Optional)](#docker-socket-optional).

### Unraid Private Apps (Recommended)

Add all Ava-AgentOne containers to your Unraid **Apps** tab:

1. Run in your Unraid terminal:
   ```bash
   mkdir -p /boot/config/plugins/community.applications/private/Ava-AgentOne
   curl -o /boot/config/plugins/community.applications/private/Ava-AgentOne/ollama-dashboard.xml \
     https://raw.githubusercontent.com/Ava-AgentOne/unraid-templates/main/ollama-dashboard.xml
   ```
2. Go to **Apps** tab → **Private Apps** in the left sidebar
3. Click **Install**, configure your settings, and click **Apply**

> 💡 See [unraid-templates](https://github.com/Ava-AgentOne/unraid-templates) for an auto-sync script that keeps templates updated.

### Unraid Template (Manual Install)

Alternatively, paste the template URL directly in Unraid:

1. In Unraid, go to **Docker** → **Add Container** → **Template** dropdown → paste this URL:
   ```
   https://raw.githubusercontent.com/Ava-AgentOne/ollama-dashboard/main/unraid-template.xml
   ```
2. Set your **Ollama URL**, **Ollama Container Name** and **Dashboard Password**, click **Apply**
3. Open the dashboard at `http://<YOUR-IP>:8088`

### Build From Source

```bash
git clone https://github.com/Ava-AgentOne/ollama-dashboard.git
cd ollama-dashboard
docker build -t ollama-dashboard:local .
```

Then use `ollama-dashboard:local` in place of `ghcr.io/ava-agentone/ollama-dashboard:latest` in the `docker run` commands above.

## 🔀 API Proxy (Token Tracking)

The dashboard includes a built-in **Ollama API proxy** on port **11434**. Point your clients to the dashboard instead of Ollama directly, and every request gets full token tracking.

### How It Works

```
Client (Open WebUI, agent, etc.)
    ↓ sends request to
Dashboard Proxy (dashboard-ip:11434)
    ↓ forwards to
Ollama (ollama-ip:11434)
    ↓ response passes back through proxy
Dashboard captures: model, tokens, duration, tok/s
```

### Supported API Formats

The proxy tracks requests across multiple API formats:

| API Format | Endpoints | Token Stats |
|------------|-----------|-------------|
| **Ollama Native** | `/api/chat`, `/api/generate` | ✅ Full (eval_count, eval_duration) |
| **OpenAI Compatible** | `/v1/chat/completions`, `/v1/completions` | ✅ Via usage block |
| **Anthropic Compatible** | `/v1/messages` | ✅ Via usage block |

All formats support both streaming and non-streaming responses.

### Setup

In your client (Open WebUI, agent, etc.), change the Ollama URL:

| Setting | Before | After |
|---------|--------|-------|
| Ollama URL | `http://<OLLAMA_IP>:11434` | `http://<DASHBOARD_IP>:11434` |

The proxy is 100% transparent — same API, same responses. Clients won't notice any difference.

### What Gets Tracked

| Source | Model | Tokens | Duration | Client IP |
|--------|-------|--------|----------|-----------|
| **Via proxy** | ✅ | ✅ | ✅ | ✅ |
| **Direct to Ollama** | ✅ | ❌ | ✅ | ✅ |

Requests that bypass the proxy still appear in history (from Docker log parsing) but without token counts. This needs Docker access — see **Docker Socket (Optional)**.

## 🛡️ Nemo Guardrails (Optional)

The proxy can optionally gate every generation request through [NVIDIA Nemo Guardrails](https://github.com/NVIDIA/NeMo-Guardrails) before forwarding to Ollama. This provides a safety layer that can block harmful, malicious, or policy-violating prompts.

### How It Works

1. Client sends a request to the proxy
2. Proxy extracts the input text and sends it to the Nemo Guardrails endpoint for classification
3. If the request is **allowed**, it's forwarded to Ollama as normal
4. If the request is **blocked**, the proxy returns a `403` response and logs the rejection

### Setup

Set `NEMO_GUARDRAILS_URL` to your Nemo Guardrails service endpoint:

```bash
-e NEMO_GUARDRAILS_URL=http://<NEMO_IP>:8080
```

When the URL is empty (default), guardrails are disabled and the proxy behaves normally.

### Fail-Closed Mode

By default, `NEMO_GUARDRAILS_FAIL_CLOSED=true` — if the guardrails service is unreachable or returns an error, the proxy will **block** the request. Set to `false` to allow requests through when guardrails are unavailable.

How the guardrails reply is read:

- **A JSON verdict** such as `{"allowed": false, "reason": "..."}` (or `blocked`, `safe`, `action`, `verdict` keys) is followed in both modes.
- **Plain text instead of a JSON verdict** blocks the request in both modes, with the text recorded as the reason. This is what NeMo sends when one of its own rails stops a request (for example "I'm sorry, I can't respond to that.").
- **No usable reply** — unreachable, timed out, an HTTP error, an empty reply, or JSON without a verdict — follows `NEMO_GUARDRAILS_FAIL_CLOSED`: blocked when `true`, allowed when `false`.

### What Gets Checked

Only generation endpoints are checked (`/api/chat`, `/api/generate`, `/v1/*`). Metadata routes like `/api/tags` and health checks pass through without a guardrails check.

Sensitive headers (Authorization, Cookie) are stripped before sending context to the guardrails service. Large base64 blobs (images, files) are replaced with placeholders to keep payloads compact.

## 📝 Prompt Logging (Optional)

Enable **prompt logging** to store the full input and output text of every proxied request. This is useful for debugging, auditing, or reviewing what your models are being asked.

### Setup

Toggle **"Log prompts & responses"** in **Settings → Logging** within the dashboard. When enabled, prompt data is stored in a separate `prompts.jsonl` file (append-only) and can be viewed by clicking any request row in the history table. The system prompt is shown separately from the user prompt.

> ⚠️ **Privacy Note**: When enabled, full prompt text is stored **unencrypted** on disk. If your dashboard data volume is shared or accessible to others, be mindful of sensitive content in prompts.

## ⚙️ Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `OLLAMA_URL` | `http://OLLAMA_IP:11434` | Full URL to your Ollama API endpoint |
| `OLLAMA_CONTAINER` | `ollama-intel` | Docker container name for log parsing |
| `POLL_INTERVAL` | `5` | How often to poll Ollama status (seconds) |
| `CLIENT_MAP` | `{}` | JSON map of client IPs to names and icons, e.g. `{"192.168.1.100":{"name":"Open WebUI","icon":"🌐"}}`. Also editable under **Settings** |
| `PROXY_PORT` | `11434` | Port of the Ollama API proxy. Point clients here for token tracking |
| `PROXY_TIMEOUT` | `600` | Proxy upstream timeout to Ollama (seconds) |
| `PROXY_THREADS` | `16` | Proxy worker threads; each open request or stream uses one |
| `DASHBOARD_THREADS` | `8` | Dashboard worker threads |
| `DATA_DIR` | `/data` | Path for persistent history storage |
| `DASHBOARD_PASSWORD` | *(empty)* | Password for the dashboard. Recommended: without it, anyone who can reach port 8088 can use the dashboard, change its settings and read logged prompts |
| `SECRET_KEY` | *(new random key each start)* | Signs login sessions. Set it to stay logged in when the container restarts |
| `DOCKER_HOST` | *(the mounted socket)* | Docker API to read Ollama's logs from, e.g. a read-only socket proxy at `tcp://dashboard-docker-proxy:2375` (see **Docker Socket** below) |

### Nemo Guardrails Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `NEMO_GUARDRAILS_URL` | `` | Nemo Guardrails check endpoint; when set, every proxied request is checked before forwarding |
| `NEMO_GUARDRAILS_TIMEOUT` | `15` | Timeout for guardrails pre-check request (seconds) |
| `NEMO_GUARDRAILS_FAIL_CLOSED` | `true` | If `true`, block Ollama calls when guardrails is unavailable, errors, or gives no verdict |
| `NEMO_GUARDRAILS_MAX_BODY` | `20000` | Max request body chars sent to guardrails for evaluation |
| `NEMO_GUARDRAILS_MODEL` | `gemma4:e4b` | Model used for guardrails classification via `v1/chat/completions` |
| `NEMO_CONFIG_ID` | `default-safe` | Nemo Guardrails config id sent as `guardrails.config_id` |
| `NEMO_RAIL_INPUT` | `true` | Enable Nemo input rails (`guardrails.options.rails.input`) |
| `NEMO_RAIL_OUTPUT` | `false` | Enable Nemo output rails (`guardrails.options.rails.output`) |
| `NEMO_RAIL_DIALOG` | `false` | Enable Nemo dialog rails (`guardrails.options.rails.dialog`) |
| `NEMO_RAIL_RETRIEVAL` | `false` | Enable Nemo retrieval rails (`guardrails.options.rails.retrieval`) |
| `NEMO_SKIP_BASE64` | `true` | Strip/replace large base64 blobs before sending request context to guardrails |

## 📁 Volume Mounts

| Host Path | Container Path | Mode | Purpose |
|-----------|---------------|------|----------|
| `/mnt/user/appdata/ollama-dashboard` | `/data` | rw | Persistent history & benchmark data |
| `/var/run/docker.sock` | `/var/run/docker.sock` | ro | *Optional:* read Ollama's container logs. Gives full Docker access — see below |

### Docker Socket (Optional)

The socket lets the dashboard read your Ollama container's logs, so requests that bypass the proxy still show up in history, and lets the update checker show which image Ollama runs. Everything else works without it: if all your clients use the proxy port, you can leave it out.

> ⚠️ **Mounting the socket `:ro` does not make it read-only.** The flag only protects the socket file. The Docker API behind it still accepts every command, including starting privileged containers, which amounts to root access on the host. Only mount it if you're comfortable giving the dashboard that much access.

To keep direct-request tracking with less access, run a socket proxy that only allows reads, and point the dashboard at it with `DOCKER_HOST` instead of mounting the socket. The dashboard only makes `GET` requests: `/version`, the Ollama container's info and logs, and that container's image info.

```bash
docker network create dashboard-docker
docker run -d --name dashboard-docker-proxy --restart unless-stopped \
  --network dashboard-docker \
  -e CONTAINERS=1 -e IMAGES=1 \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  tecnativa/docker-socket-proxy
```

Then run the dashboard with `--network dashboard-docker -e DOCKER_HOST=tcp://dashboard-docker-proxy:2375` and without the `docker.sock` mount.

Keep the proxy reachable by the dashboard only: don't publish its port or put it on br0. Anything that can reach it can read every container's logs and settings, including their environment variables. On Unraid with the dashboard on br0, that rules the proxy out, so choose between leaving the socket out and mounting it with the access described above.

## 🏗️ Tech Stack

| Component | Technology |
|-----------|------------|
| **Backend** | Python 3.13, Flask, served by waitress |
| **Frontend** | Jinja2 Templates, Vanilla JS |
| **Charts** | Chart.js |
| **Log Parsing** | Docker SDK for Python |
| **Container** | ~50 MB download |

## 🔌 API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/` | GET | Dashboard web interface |
| `/login` | GET, POST | Login page and password check (only when `DASHBOARD_PASSWORD` is set) |
| `/logout` | GET | Log out |
| `/api/status` | GET | Current Ollama status (models, running state, guardrails info) |
| `/api/history` | GET | Full request/benchmark/event history |
| `/api/benchmark` | POST | Run a benchmark against a model |
| `/api/history/stats` | GET | History statistics (counts, token totals, error/rejected counts) |
| `/api/history/export` | GET | Download history as JSON file |
| `/api/prompt/<entry_id>` | GET | Retrieve the system prompt, input and output text for a specific request |
| `/api/trim` | POST | Trim old history entries |
| `/api/clear` | POST | Clear all history (including prompt logs) |
| `/api/updates` | GET | Check for package and image updates |
| `/api/settings` | GET | Dashboard settings |
| `/api/settings` | POST | Save settings |
| `/api/client-map` | GET | Client IP-to-name mapping in use |

POST endpoints need a JSON body sent with `Content-Type: application/json` (`{}` for `/api/clear`); other POSTs get `415`. This stops other websites from changing settings or clearing history through your browser.

## 🔌 Companion Projects

| Project | Description |
|---------|-------------|
| [**ollama-intel**](https://github.com/Ava-AgentOne/ollama-intel) | Ollama with Intel iGPU acceleration via IPEX-LLM |
| [**Open WebUI**](https://github.com/open-webui/open-webui) | ChatGPT-style web interface for Ollama |

## 🔍 Troubleshooting

<details>
<summary><strong>Dashboard shows "Offline"</strong></summary>

- Verify `OLLAMA_URL` points to your running Ollama instance
- Check that both containers are on the same network (br0)
- Test connectivity: `docker exec ollama-dashboard curl http://<OLLAMA_IP>:11434/api/tags`
</details>

<details>
<summary><strong>No request history showing</strong></summary>

- Ensure the Docker socket is mounted (`-v /var/run/docker.sock:/var/run/docker.sock:ro`), or that `DOCKER_HOST` points at your socket proxy
- Verify `OLLAMA_CONTAINER` matches your Ollama container name exactly
- Enable debug logging on Ollama (`OLLAMA_DEBUG=1`) for detailed request logs
</details>

<details>
<summary><strong>Changes not showing after update</strong></summary>

Hard refresh your browser: **Ctrl+Shift+R** (or **Cmd+Shift+R** on Mac) to bypass the browser cache.
</details>

<details>
<summary><strong>Guardrails blocking everything</strong></summary>

- Check that your Nemo Guardrails service is running and reachable
- If `NEMO_GUARDRAILS_FAIL_CLOSED=true` (default), requests will be blocked when guardrails is unavailable
- Review the dashboard request history — blocked requests show with status `403` and reason `GuardrailsBlocked`
- A reason like "Guardrails returned no verdict" means the guardrails model isn't answering with a JSON verdict — check `NEMO_GUARDRAILS_MODEL` and your NeMo config. Plain sentences as the reason are refusals from NeMo's own rails
- Try setting `NEMO_GUARDRAILS_FAIL_CLOSED=false` temporarily to verify Ollama connectivity
</details>

## 📜 License

[MIT](LICENSE) — Use it, modify it, share it.

---

<div align="center">

**Built for Unraid** · Companion to [ollama-intel](https://github.com/Ava-AgentOne/ollama-intel) · Powered by [Flask](https://flask.palletsprojects.com/)

</div>
