# ShortsBot Automation — editing module for n8n / Make

A headless server with no UI. It takes a video (path, link or uploaded file), cuts vertical 1080×1920 clips with
the same engine as Studio, notifies you with a webhook, serves the files and ZIP archives, and cleans up after itself.

- Its own working folder: `ShortsBot Studio\automation\` (input, output, data, logs). Studio never touches it.
- Shared with Studio: `loops/`, `banners/`, `presets/`. Build a preset in Studio → use it by name (`"preset": "name"`).
- Settings: `ShortsBot Studio\automation\config.json`, created from `source\automation\config.example.json` on the first run.

## 1. Start

Install everything first with `source\install.bat` (see the main README). Commands below run from the project root.

```powershell
python source/automation/main.py key
```
Shows the API key (generated automatically on the first run). New key: `key --new`.

```powershell
python source/automation/main.py serve
```
or double-click `source\Automation.bat`. The server listens on `http://127.0.0.1:8787`.

Check the setup: `python source/automation/main.py check`.

Every request except `/health` needs the header **`X-API-Key: <key>`** (or `Authorization: Bearer <key>`).

**Autostart:** Windows Task Scheduler → Create Task → trigger “At log on” → action: program `pythonw.exe`,
arguments `automation\main.py serve`, start in: the project folder.

## 2. HTTP API

| Method and path | Purpose |
|---|---|
| `GET /health` | health check, no key needed |
| `POST /jobs` | create an editing job (body below) |
| `GET /jobs/{id}` | status (`queued/processing/done/failed`), `progress` %, list of clips |
| `GET /jobs?status=failed&limit=50` | list jobs |
| `POST /jobs/{id}/retry` · `/cancel` | retry / cancel |
| `POST /upload?filename=x.mp4&dest=cut` | upload a file (binary body) and queue it (`dest=short` for a ready clip). Extra params: `webhook_url`, `meta` (JSON) |
| `POST /scan` | queue files from `automation\input\cut` and `input\short` in the app folder (also done automatically every 30 s) |
| `GET /clips?status=ready&platform=tiktok` | clips (with `platform` — not yet published there) |
| `POST /clips/next` `{"platform":"tiktok"}` | take the next clip to publish (atomic; `{"empty":true}` if none) |
| `POST /clips/{id}/published` `{"platform":"tiktok","url":"…"}` | mark as published |
| `POST /clips/{id}/failed` `{"platform":"tiktok","error":"…"}` | failed: the clip goes back to the queue (up to `max_publish_attempts`) |
| `GET /files/{rel_path}` | download an mp4 / srt (the link is in `file_url`) |
| `POST /archive` | build a ZIP: `{"ids":[…]}` or `{"job_id":"…"}` or `{"status":"ready"}`; optional `include_srt`, `delete_after` → response has `download_url` |
| `GET /archive/{name}` | download the ZIP (kept for `retention.archives_hours` hours) |
| `POST /clips/delete` `{"ids":[…]}` · `DELETE /clips/{id}` | delete clips |
| `POST /cleanup` | on-demand cleanup (section 5) |
| `GET /stats` | disk usage per folder, clip and job counts |
| `GET /presets` | list presets |

### `POST /jobs` body
Only `input` is required (a path on this computer or an `http(s)` link, including YouTube/TikTok/Instagram).
```json
{
  "input": "https://www.youtube.com/watch?v=XXXX",
  "preset": "my-streamer",
  "mode": "cut",
  "segment_seconds": 45,
  "layout": "facecam",
  "cam": {"x": 0.0, "y": 0.07, "w": 0.22, "h": 0.24},
  "game": {"x": 0.24, "y": 0.13, "w": 0.75, "h": 0.70},
  "subtitles": true,
  "subtitles_language": "en",
  "banner": true,
  "banner_at": "50%",
  "loop_file": "slime.mp4",
  "meta": {"title": "…", "tags": ["…"]},
  "webhook_url": "https://your-n8n/webhook/shorts-done",
  "priority": 0,
  "overrides": {"uniqueness": {"speed": [1.0, 1.0]}}
}
```
Order of precedence: `config.json` → `preset` → short fields and `overrides`.
`layout`: `stacked` | `vertical` | `facecam`. `banner` can be a path to a specific file.
`meta` is returned with every clip — handy for the title and description.

A clip in responses has: `id`, `file_url`, `file_name`, `duration`, `idx` (segment number), `meta`,
`params.text` (recognized speech, useful for descriptions), `params.srt`.

### “Job finished” webhook
When a job finishes, a POST with JSON is sent to the job's `webhook_url` (or `notify.webhook_url` from the config):
`{"event": "job.done" | "job.failed", "id": "…", "status": "done", "clips": [ … ], "error": null, "elapsed_seconds": 41.2, "meta": {…}}`.
Up to 3 attempts on network errors (`notify.retries`).

**Signature (optional).** Set `notify.secret` and every webhook gets `X-Signature: sha256=<hex>` —
an HMAC-SHA256 of the body. The simplest protection without checking signatures is a long random webhook path.

## 3. n8n

**n8n on the same computer:** use `http://127.0.0.1:8787`.
**n8n in Docker:** in `ShortsBot Studio\automation\config.json` set `"host": "0.0.0.0"` and
`"public_base_url": "http://host.docker.internal:8787"`; in n8n use `http://host.docker.internal:8787`.

In n8n create Credentials → **Header Auth** once: Name `X-API-Key`, Value = your key. Use it in every HTTP Request node.

**“Edit” workflow:**
1. Trigger (Schedule / RSS / Google Drive / Telegram …) → **HTTP Request** `POST http://127.0.0.1:8787/jobs`,
   JSON body: `{"input": "{{ $json.url }}", "preset": "my preset", "webhook_url": "<URL of the Webhook node below>", "meta": {"title": "{{ $json.title }}"}}`.
2. Separate workflow: **Webhook** (POST) receives the result → **Split Out** on the `clips` field.

**“Publish” workflow (Schedule, e.g. every 2 h), one branch per platform:**
1. **HTTP Request** `POST /clips/next` with `{"platform":"tiktok"}` → **IF** `{{ $json.empty }}` is false.
2. **HTTP Request** GET `{{ $json.file_url }}` (Response Format: **File**, same Header Auth).
3. TikTok / YouTube upload node (title from `{{ $json.meta.title }}`, description from `{{ $json.params.text }}`).
4. **HTTP Request** `POST /clips/{{ $json.id }}/published` `{"platform":"tiktok","url":"…"}`
   (`/failed` on the error branch). Each platform in `queue.platforms` gets every clip independently.

**Via Execute Command** (n8n on this computer, no server needed):
```powershell
python source/automation/main.py run "C:\videos\stream.mp4" --preset "my preset" --mode cut --segment 45
```
The JSON with clips is printed to stdout.

## 4. Make (make.com)

Make runs in the cloud, so the server needs a public address. Free and without opening ports: **Cloudflare Tunnel**.

```powershell
winget install Cloudflare.cloudflared
```
```powershell
cloudflared tunnel --url http://127.0.0.1:8787
```
It prints an address like `https://xxxx.trycloudflare.com`. Put it in `ShortsBot Studio\automation\config.json` →
`"server": {"public_base_url": "https://xxxx.trycloudflare.com"}` and restart the server (so `file_url` points
outside). For a permanent address create a named tunnel in Cloudflare (free, needs your own domain).
The API key is mandatory — without it the server answers nothing.

Scenario in Make:
1. Trigger (Google Drive “Watch files”, RSS, Telegram …) → **HTTP › Make a request**:
   URL `https://xxxx.trycloudflare.com/jobs`, method POST, header `X-API-Key: <key>`, body type Raw, content type JSON,
   body as in section 2, `webhook_url` = the address from step 2. Parse response: Yes.
2. Separate scenario: **Webhooks › Custom webhook** (job finished) → **Iterator** over `clips` →
   **HTTP › Get a file** (URL `file_url`, same `X-API-Key` header) → upload module (YouTube, TikTok via a partner
   app, Google Drive …) → **HTTP › Make a request** `POST /clips/{id}/published`.
3. Want the whole result as one file? `POST /archive` with `{"job_id": "…"}` → `GET download_url` (Get a file).

To send a file instead of a link: **HTTP › Make a request** `POST /upload?filename=video.mp4&dest=cut`,
body type Raw, body = file data from the previous module.

## 5. Auto-cleanup and disk space

Every hour (`retention.check_every_minutes`) the server deletes old files by the rules in `ShortsBot Studio\automation\config.json`:

| `retention.*` key | Default | What is deleted |
|---|---|---|
| `published_days` | 3 | clips published on all platforms |
| `clips_days` | 0 (off) | any finished clips older than N days |
| `processed_days` | 7 | processed sources (`input/_done`, `_failed`) |
| `cache_days` | 14 | previews, transcripts, temp files |
| `archives_hours` | 6 | temporary ZIPs |
| `logs_days` | 30 | logs |
| `jobs_days` | 30 | records of finished jobs without clips |

`0` turns a rule off. Automation deletes without the Recycle Bin (`storage.use_recycle_bin: false`).

On-demand cleanup: `POST /cleanup`
```json
{"clips": "published", "older_than_days": 2, "cache": true, "processed": true, "archives": true, "logs": false, "history": true}
```
`clips`: `"all" | "published" | "ready" | ["id", …]`. The response says how much was deleted (`freed_bytes`).

## 6. CLI
JSON to stdout, logs to stderr and `ShortsBot Studio\automation\logs\automation.log`.
```powershell
python source/automation/main.py run "C:\videos\moment.mp4" --mode short --layout vertical --banner off --meta "{\"title\":\"...\"}"
```
```powershell
python source/automation/main.py run "C:\videos\stream.mp4" --layout facecam --cam 0,0.07,0.22,0.24 --subtitles on --sub-lang en
```
```powershell
python source/automation/main.py next --platform tiktok
```
```powershell
python source/automation/main.py archive --status ready --out "D:\export\clips.zip"
```
```powershell
python source/automation/main.py cleanup --clips published --older-than 3 --cache
```
`--set key=value` (before the command) overrides any setting for one run,
e.g. `python source/automation/main.py --set cut.segment_seconds=30 scan --process`.
