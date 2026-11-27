# Backend: Ollama on NVIDIA GPU

Runs Ollama in Docker on the GPU and serves its API on `OLLAMA_PORT` (default **11434**).
The FastAPI server (`api/`) talks to it, and the chat UI (`frontend/`) talks to the API.

```
backend/
├── docker-compose.yml   ollama + one-time model download
├── example.env          settings template: copy to .env (port, model folder, default model…)
├── models/              downloaded model files (location set by OLLAMA_MODELS_DIR)
└── README.md
```

## Do I need an NVIDIA/CUDA image?
**No.** The `ollama/ollama` image already contains the CUDA libraries it needs. What the **host** needs is:

1. **An NVIDIA driver.** Check with `nvidia-smi` on the host.
2. **The NVIDIA Container Toolkit.** This is a host package, not a Docker image. It lets Docker give containers access to the GPU.

## 1. Install the NVIDIA Container Toolkit (Ubuntu / Debian)
Skip this if `docker run --rm --gpus all ubuntu nvidia-smi` already prints your GPU.

```bash
sudo apt-get update && sudo apt-get install -y --no-install-recommends ca-certificates curl gnupg2

curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
  | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list

sudo apt-get update
sudo apt-get install -y nvidia-container-toolkit

sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
```
For RHEL/Fedora or a pinned version, see NVIDIA's install guide:
https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html

**Test the GPU inside a container** (the toolkit adds `nvidia-smi` to the container, so plain `ubuntu` works):
```bash
docker run --rm --gpus all ubuntu nvidia-smi
```

## 2. Create your settings and start
```bash
cd backend
cp example.env .env        # Windows: copy example.env .env
# edit .env if needed
docker compose up -d
```
Without a `.env`, the default values are used. `.env` holds your own settings and isn't included in the code (see `.gitignore`).
On first start, `model-init` downloads `DEFAULT_MODEL` (default `gemma3:4b`, 3.3 GB).

Check it:
```bash
curl http://localhost:11434/api/version
docker compose logs ollama | grep -i -E "cuda|gpu|compute"   # should list your GPU
```

## Settings (`.env`, created from `example.env`)
| Variable | Default | Meaning |
|---|---|---|
| `OLLAMA_PORT` | `11434` | Port on this server |
| `OLLAMA_BIND` | `0.0.0.0` | `0.0.0.0` = reachable from other machines, `127.0.0.1` = this machine only |
| `OLLAMA_MODELS_DIR` | `./models` | Folder on this server where model files are stored |
| `DEFAULT_MODEL` | `gemma3:4b` | Downloaded on first start |
| `OLLAMA_KEEP_ALIVE` | `10m` | How long a model stays in VRAM after the last request |
| `OLLAMA_MAX_LOADED_MODELS` | `1` | Models in VRAM at once. Raise it if you have VRAM to spare |

Run `docker compose up -d` again after changing anything.

## Model files: where they are and how to move them
Models are stored as normal files in `OLLAMA_MODELS_DIR` (default `backend/models/`):
```
models/
├── manifests/registry.ollama.ai/library/gemma3/4b   small JSON: which blobs make up the model
└── blobs/sha256-…                                    the actual weights (GBs)
```
A model is its **manifest plus the blobs it lists**. Blobs are shared between models, so
always move or copy the **whole `models/` folder**, not single files.

### Move to a different disk or folder on the same server
```bash
cd backend
docker compose down                          # stop Ollama first
sudo mv ./models /mnt/ssd/ollama-models      # files are owned by root
# in .env:  OLLAMA_MODELS_DIR=/mnt/ssd/ollama-models
docker compose up -d
docker exec -it ollama ollama list           # same models, no re-download
```

### Copy to another server (download once, use everywhere)
```bash
# on the old server (stop Ollama first, or the copy may be incomplete)
cd backend && docker compose down
sudo tar -C ./models -cf - . | ssh user@new-server 'sudo mkdir -p /data/ollama-models && sudo tar -C /data/ollama-models -xf -'
# or: sudo rsync -a ./models/ user@new-server:/data/ollama-models/
```
On the new server, set `OLLAMA_MODELS_DIR=/data/ollama-models` in `.env` and run `docker compose up -d`.
This also works for a machine with no internet: copy the folder over on a USB drive.

### Already started with the old Docker volume?
Earlier versions of this project kept models in a Docker volume. Copy them into the folder once:
```bash
cd backend && docker compose down
mkdir -p ./models
docker run --rm -v ollama-backend_ollama_models:/from -v "$PWD/models":/to alpine \
  sh -c 'cp -a /from/models/. /to/'
docker compose up -d
docker volume rm ollama-backend_ollama_models   # once you've checked `ollama list`
```

### Notes
- Files are created by root inside the container, so moving them on the host needs `sudo`.
  To own them yourself: `sudo chown -R $USER: ./models` (Ollama still works).
- The disk needs room for every model you pull: about 25 GB for all the models in the UI list.
- Network shares (NFS/SMB) work, but loading models is slower. A local SSD is best.
- Deleting a model in the UI also deletes its files here.

## Certificate errors when pulling
```
tls: failed to verify certificate: x509: certificate signed by unknown authority
```
This means your antivirus (web/HTTPS scanning) or company network (proxy, firewall, Zscaler…)
replaces HTTPS certificates with its own. Windows trusts that certificate, but the container doesn't.
Partial downloads are kept, so a retry continues from where it stopped.

**Fix A: trust the certificate (recommended)**
1. Find the issuer: open `https://registry.ollama.ai` in your browser → padlock → certificate → *Certification Path*.
   The top entry is the root. If it's your antivirus or company (not Google Trust Services, Let's Encrypt, etc.), that's the one.
2. Export it: Windows key → `certmgr.msc` → *Trusted Root Certification Authorities* → *Certificates* →
   right-click that root → *All Tasks* → *Export* → **Base-64 encoded X.509 (.CER)**.
   (Or ask IT for the "SSL inspection root CA" in PEM format.)
3. Save it as `backend/certs/company-root.crt`.
4. Restart and retry:
   ```bash
   docker compose up -d --force-recreate
   docker compose logs -f model-init
   ```

### Kaspersky (Windows), step by step
Kaspersky scans HTTPS traffic by default, so this error is expected when it's installed.

**1. Confirm Kaspersky is the cause.** In PowerShell:
```powershell
$r = [Net.HttpWebRequest]::Create("https://registry.ollama.ai/v2/")
try { $r.GetResponse() | Out-Null } catch {}
$r.ServicePoint.Certificate.Issuer
```
If it prints `CN=Kaspersky Anti-Virus Personal Root Certificate, O=AO Kaspersky Lab`, continue.
(Opening `https://registry.ollama.ai` in a browser shows "fault filter abort". That's normal: the site has no web page.)

**2. Export Kaspersky's root certificate into `backend/certs/`.** Run this in PowerShell from the
project folder (the one containing `backend`, `api` and `frontend`):
```powershell
$c = Get-ChildItem Cert:\LocalMachine\Root, Cert:\CurrentUser\Root |
     Where-Object { $_.Subject -like "*Kaspersky Anti-Virus Personal Root*" } |
     Select-Object -First 1
$pem = "-----BEGIN CERTIFICATE-----`r`n" +
       [Convert]::ToBase64String($c.RawData, 'InsertLineBreaks') +
       "`r`n-----END CERTIFICATE-----`r`n"
Set-Content -Path .\backend\certs\kaspersky-root.crt -Value $pem -Encoding ascii
Get-Content .\backend\certs\kaspersky-root.crt -TotalCount 2
```
The last line should print `-----BEGIN CERTIFICATE-----` and a line of Base-64 text.

**3. Recreate Ollama so it picks up the certificate, then download:**
```powershell
cd backend
docker compose up -d --force-recreate
docker compose ps                                  # wait until ollama shows (healthy)
docker exec -it ollama ollama pull gemma3:4b       # shows progress; ends with "success"
```
If `model-init` says `could not connect to ollama server`, it started before Ollama was ready.
Run `docker compose up model-init` again, or use the `docker exec ... pull` command above.

**If the pull then ends with `remove ...-partial-0: permission denied`:** the certificate fix worked, but
Windows blocked deleting a temporary file. Usually Kaspersky (or OneDrive) has the new file open to scan or sync it.
- Add the models folder to *Kaspersky → Settings → Security settings → Exclusions*.
- Don't keep models under Desktop, Documents or OneDrive. Use e.g. `OLLAMA_MODELS_DIR=C:/ollama-models`.
- Clear the stuck temporary files and pull again (finished pieces are kept):
  ```powershell
  docker compose down
  Remove-Item .\models\blobs\*-partial* -ErrorAction SilentlyContinue
  docker compose up -d
  docker exec -it ollama ollama pull gemma3:4b
  ```

**4. When to redo this:** reinstalling or upgrading Kaspersky creates a new root certificate.
If the x509 error comes back, repeat steps 2–3.

**Alternative: an exclusion in Kaspersky.** Go to *Settings → Network settings → Encrypted connections scan*.
Either select *Do not scan encrypted connections*, or add `registry.ollama.ai` and `*.r2.cloudflarestorage.com`
as trusted addresses or exclusions. Then run `docker compose up -d --force-recreate`. Menu names vary between
Kaspersky versions. The certificate method above works without changing Kaspersky's settings.

**Fix B: turn off HTTPS scanning for Ollama.** In your antivirus, turn off encrypted-connection scanning,
or exclude `registry.ollama.ai` and `*.r2.cloudflarestorage.com`, then run `docker compose up -d --force-recreate`.

**Fix C: download with the Ollama Windows app and reuse its files.** The desktop app uses the Windows
certificate store, so its downloads work. Pull the models with it, quit it, then point the backend at its folder:
```
OLLAMA_MODELS_DIR=C:/Users/<you>/.ollama/models
```

## Security
Ollama has **no authentication**. Anyone who can reach the port can run, download and delete models.
- The only thing that needs to reach Ollama is the **API server**.
- API server on another machine: allow the port only from that machine, e.g.
  `sudo ufw allow from <api-server-ip> to any port 11434 proto tcp`
- API server on the same machine: block port 11434 from outside in your firewall.
  `OLLAMA_BIND=127.0.0.1` can stop the API container from connecting, so test it before relying on it.

## Useful commands
```bash
docker exec -it ollama nvidia-smi            # GPU usage
docker exec -it ollama ollama list           # installed models
docker exec -it ollama ollama ps             # loaded models and GPU/CPU split
docker exec -it ollama ollama pull qwen3:4b  # pull from the CLI
docker compose pull && docker compose up -d  # update Ollama
docker compose down                          # stop (models kept)
du -sh ./models                              # disk space used by models
```

## Troubleshooting
- **`could not select device driver "nvidia"`**: the Container Toolkit isn't installed, or Docker wasn't restarted after `nvidia-ctk runtime configure`.
- **`ollama ps` shows "100% CPU"**: the container can't see the GPU. Run the `ubuntu nvidia-smi` test above.
- **Model only partly on the GPU**: not enough VRAM. Use a smaller model or a smaller context window in the UI.
- **No GPU at all**: remove the `deploy:` block in `docker-compose.yml` and Ollama runs on CPU (slower).
- **Docker Desktop on Windows**: GPU support needs WSL2 and a current NVIDIA Windows driver. Skip the apt steps above.
