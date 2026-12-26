# Vault

**Turn Python scripts, Jupyter notebooks, ML models, and computer vision projects into interactive, AI-designed web demos — just by dragging and dropping your code.**

Vault is a self-hosted personal showcase and library built with Flask, React, SQLite, Gemini, and a Bubblewrap + `libseccomp` Linux sandbox. Drop a `.py` file, `.ipynb` notebook, folder, ZIP archive, or public Colab/GitHub link into Admin, and Vault automatically understands your code, generates a title, summary, category, cover image, and custom interactive UI, and lets visitors run your project live while keeping source code one click away.

---

## Key features

- **Drop-and-go import:** Drag and drop `.py` scripts, `.ipynb` notebooks, entire folders, ZIP archives, or paste public Google Colab, Google Drive, or GitHub notebook links.
- **Automatic AI presentation (optional Gemini layer):**
  - Generates a human-friendly **title**, **summary**, **category**, and a **bespoke interactive UI** tailored to your project’s inputs and outputs (`gemini-helium`).
  - Automatically captures real plots from an initial sandbox run or generates bespoke 16:9 cover artwork — and even generates a realistic sample test photo for image-based computer vision scripts uploaded without one (`gemini-3.1-flash-image`).
  - Everything (title, description, category, tags, cover, and UI layout) stays fully editable before publishing.
- **Live sandboxed execution:** Visitors can tweak sliders, pick dropdown modes, drag-and-drop photos, draw on a canvas, and compare before/after vision outputs with an interactive wipe slider.
  - Every run executes inside an isolated Linux Bubblewrap (`bwrap`) + `libseccomp` namespace with no network, no subprocess spawning, read-only root, and strict CPU (18s), memory (2 GB), and wall-clock (24s) limits.
  - Preconfigured CPU runtime supports NumPy, SciPy, scikit-learn, pandas, Matplotlib, Pillow, OpenCV (`opencv-python-headless`), and CPU PyTorch + Torchvision.
- **Small & large model weights:** Drop small weights (`.onnx`, `.pt`, `.pth`, `.safetensors`, `.joblib`, `.pkl`, `.h5`, `.npy`, `.npz` under 50 MB) right inside your upload, or link larger weights (up to 500 MB) from **Hugging Face, Google Drive, GitHub, or any public HTTPS URL**. Vault detects referenced model filenames in your code, prompts visitors once to confirm downloading external weights into a bounded LRU disk cache with DNS-level SSRF protection, and mounts them read-only inside the sandbox.
- **Clean code & notebook reader:** Syntax-highlighted Python, rendered Markdown & KaTeX math, saved notebook outputs, and an automatic code guide sit behind **View code**.
- **Private drafts by default:** Every import starts as a private draft. Review files, test the live demo, and publish when ready.

---

## Quick start (local)

Requirements: **Python 3.13**, **Node.js 24**, [`uv`](https://docs.astral.sh/uv/), and Linux **Bubblewrap** (`bwrap`) with `libseccomp`.

```sh
git clone https://github.com/sumedhnvda/vault.git
cd vault
uv venv --python 3.13
uv pip install -r requirements.txt
./setup-runtime.sh
npm ci
npm start
```

Open [http://127.0.0.1:5080](http://127.0.0.1:5080) and select **Admin**.

- On first run, Vault generates a private admin key in `.vault/admin-key` (or set `VAULT_ADMIN_KEY`).
- To enable automatic AI titles, covers, and custom demo UIs, export `GEMINI_API_KEY` (or save it privately in `.vault/gemini-key` with `chmod 600`).

---

## Deploying to your domain (e.g. `vault.sumedhnavuda.com`)

Vault runs live Python code inside a Linux Bubblewrap sandbox with SQLite storage, so deploy it on any Linux VPS or container host with persistent disk.

### Option 1: Linux VPS with Docker Compose + Caddy (recommended)

1. Point an **A** (or **AAAA**) DNS record for `vault.sumedhnavuda.com` to your server’s IP address.
2. Clone the repository on your server and configure `.env`:

```sh
git clone https://github.com/sumedhnvda/vault.git
cd vault
cp .env.example .env
```

Edit `.env`:

```env
VAULT_ADMIN_KEY=<generate with: python3 -c "import secrets; print(secrets.token_urlsafe(32))">
GEMINI_API_KEY=<your Gemini API key>
VAULT_DOMAIN=vault.sumedhnavuda.com
VAULT_HTTPS=1
VAULT_RUN=1
```

3. Build and start Vault + Caddy (automatic HTTPS via Let's Encrypt):

```sh
docker compose up -d --build
```

Vault is now live at `https://vault.sumedhnavuda.com`, with SQLite and images persisted in the `vault_data` Docker volume.

### Option 2: Google Cloud Run (scale-to-zero + Litestream GCS persistence)

Vault ships with Litestream and container-safe seccomp sandboxing (`VAULT_SANDBOX=container`) built into the [Dockerfile](Dockerfile):

```sh
# 1. Create a GCS bucket for SQLite replication, uploaded assets, and model cache
gcloud storage buckets create gs://vault-data-<your-project> --location=asia-south1

# 2. Build & deploy to Cloud Run Gen2
gcloud run deploy vault \
  --source . \
  --region asia-south1 \
  --execution-environment gen2 \
  --memory 4Gi --cpu 2 --timeout 300 --max-instances 1 \
  --allow-unauthenticated \
  --add-volume name=vault-storage,type=cloud-storage,bucket=vault-data-<your-project> \
  --add-volume-mount volume=vault-storage,mount-path=/mnt/gcs \
  --set-env-vars "VAULT_DATA=/tmp/vault-data,VAULT_STORAGE=/mnt/gcs,VAULT_LITESTREAM_BUCKET=vault-data-<your-project>,VAULT_SANDBOX=container,VAULT_HTTPS=1,VAULT_ADMIN_KEY=<key>,VAULT_SESSION_SECRET=<secret>,GEMINI_API_KEY=<key>"
```

### Option 3: Railway, Render, or Fly.io

1. Connect this GitHub repository and deploy using the included [Dockerfile](Dockerfile).
2. Attach a persistent volume mounted at `/data`.
3. Set environment variables:
   - `VAULT_ADMIN_KEY` (strong random secret)
   - `GEMINI_API_KEY` (optional, for AI titles/covers/UI)
   - `VAULT_DATA=/data`
   - `VAULT_HTTPS=1`
   - `VAULT_RUN=1` (set to `0` if your container platform restricts Linux user namespaces / Bubblewrap, which falls back cleanly to walkthrough mode with saved outputs)
4. Attach your custom domain (`vault.sumedhnavuda.com`) in the platform’s Networking / Domains settings.

---

## Writing projects for Vault

You don’t need any special boilerplate — Vault inspects standard `.py` scripts and `.ipynb` notebooks automatically:

- **Explicit entry point (optional):** Define `def demo(...)` in `demo.py` (or any entry script). Typed parameters with defaults become interactive controls, and an argument named `image`, `img`, `image_path`, or `drawing` automatically enables photo upload or a drawing canvas.
- **Standard notebooks & scripts:** Top-level literal variables, `input()` prompts, common ML parameters (`n_clusters`, `noise`, `confidence`, `colors`, `threshold`, `epochs`, etc.), and `cv2.imread` / `Image.open` calls are detected automatically.
- **Outputs:** Print `Label: value` lines for headline metric cards, render Matplotlib figures (`plt.show()`), or return/display `PIL.Image` / OpenCV arrays.

---

## Configuration reference

| Variable | Default | Purpose |
| --- | --- | --- |
| `VAULT_ADMIN_KEY` | Auto-generated in `<VAULT_DATA>/admin-key` | Admin sign-in secret |
| `GEMINI_API_KEY` | Optional (`<VAULT_DATA>/gemini-key`) | Enables AI titles, summaries, covers, sample photos, and custom UIs |
| `VAULT_GLOBAL_FREE_AI_SETUPS` | `500` | Maximum Free hosted AI setup reservations across all accounts. Set to 0 to disable Free hosted AI. |
| `VAULT_GLOBAL_FREE_AI_COVERS` | `100` | Maximum Free hosted cover or sample image reservations. Set to 0 to keep text setups only. |
| `VAULT_GEMINI_MODEL` | `gemini-helium` | Gemini model for layout & metadata generation |
| `VAULT_IMAGE_MODEL` | `gemini-3.1-flash-image` | Gemini model for cover & sample photo generation |
| `VAULT_DATA` | `./.vault` | Directory for SQLite DB, keys, session secret, assets, and model cache |
| `VAULT_MAX_MODEL_MB` | `500` | Maximum size in MB per linked external model file |
| `VAULT_MODEL_CACHE_MB` | `2048` | Total LRU cache budget in MB for downloaded external models |
| `VAULT_HTTPS` | `0` | Set to `1` behind HTTPS reverse proxies (`ProxyFix` + `Secure` cookies) |
| `VAULT_RUN` | `1` | Set to `0` to disable live sandbox execution |
| `PORT` | `5080` | Server port |

### Traffic & Cost Guard

Owners can pause signups, heavy runs and model downloads, or Free hosted AI independently at `/owner`. Existing members retain access and published projects remain readable. A saved banner appears during a pause. Other workers can take up to 15 seconds to refresh the banner and runner state. New signups and Free AI reservations check stored settings in their transactions.

Free hosted AI requires a verified Firebase email. Email users can request a verification link when creating an account or signing in, then sign in again after verification. Built-in layouts and personal Gemini keys remain available. Pro usage and personal keys are outside these Free limits.

Global counts start at zero when the guard is introduced. Each reservation counts even if generation fails or a plot supplies the cover. The counters persist until an owner sends `{"resetGlobalAiCounters":true}` to `PATCH /api/owner/guard` with `X-Vault: 1`. This leaves per-account credits unchanged. All instances must share one store and identical caps. Use `VAULT_USE_FIRESTORE=1` with the same Firebase project for separate instances. Independent SQLite files each enforce their own limits.

---

## Development & checks

```sh
npm run build   # Type-check & build React frontend into dist/
npm test        # Run backend pytest suite
npm run e2e     # Run end-to-end Playwright browser tests
```

For hot-reload frontend development, run `.venv/bin/python app.py` and `npm run dev` in separate terminals (Vite proxies `/api` to port `5080`).

---

## License

MIT — see [LICENSE](LICENSE).
