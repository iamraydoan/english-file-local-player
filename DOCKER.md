# Running with Docker (Prebuilt Image)

End users do not need Python or the source code — just Docker.

## Option 1: Docker Compose (Recommended)

1. Download `docker-compose.yml` and `.env.example`:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/iamraydoan/english-file-local-player/main/docker-compose.yml -o docker-compose.yml
   curl -fsSL https://raw.githubusercontent.com/iamraydoan/english-file-local-player/main/.env.example -o .env
   ```
2. Edit `.env` and set `EF_LIBRARY_HOST_DIR` to your **English File 5th Edition** folder:
   ```env
   EF_LIBRARY_HOST_DIR=/path/to/English File 5th Edition
   EF_DATA_HOST_DIR=./data
   EF_PORT=8765
   ```
3. Start the container:
   ```bash
   docker compose up -d
   ```
4. Open `http://localhost:8765` in your browser.
   - Check logs for the auto-generated Admin PIN (if `EF_ADMIN_PIN` is not set in `.env`):
     ```bash
     docker compose logs english-file-player
     ```

### Update to the latest version
```bash
docker compose pull && docker compose up -d
```

## Option 2: Single `docker run` command

```bash
docker run -d \
  --name english-file-player \
  --restart unless-stopped \
  -p 8765:8765 \
  -v /path/to/data:/data \
  -v "/path/to/English File 5th Edition:/library:ro" \
  ghcr.io/iamraydoan/english-file-local-player:latest
```

## Local Development Build

If you cloned the repository and want to build the image locally:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```
