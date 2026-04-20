# Pricing Agent — Setup Guide

Automated competitive pricing analysis using a local Ollama LLM with web browsing.

## Prerequisites

- Python 3.10+
- Ollama running locally with `qwen2.5-coder:14b` pulled
- A Google Cloud project with Sheets + Drive APIs enabled

---

## 1. Install dependencies

```bash
pip install openai playwright gspread google-auth beautifulsoup4
playwright install chromium
```

---

## 2. Pull the model

```bash
ollama pull qwen2.5-coder:14b
```

Confirm it's running:
```bash
ollama list
```

---

## 3. Google Sheets authentication

This script uses a **service account** (no OAuth browser popup — ideal for automation).

1. Go to [console.cloud.google.com](https://console.cloud.google.com)
2. Create a project (or use an existing one)
3. Enable **Google Sheets API** and **Google Drive API**
4. Go to **IAM & Admin → Service Accounts → Create Service Account**
5. Give it any name, click through to the end
6. Click the service account → **Keys → Add Key → JSON** → download it
7. Rename the downloaded file to `credentials.json` and place it next to `pricing_agent.py`
8. **Share your Google Sheet** with the service account email (looks like `name@project.iam.gserviceaccount.com`) — give it **Editor** access

---

## 4. Configure the script

Open `pricing_agent.py` and set:

```python
SHEET_ID = "YOUR_SHEET_ID_HERE"   # from your sheet URL: /d/<ID>/edit
URL_COLUMN = 1                     # column A = 1, B = 2, etc.
SUMMARY_COLUMN = 2                 # where summaries are written
HEADER_ROW = 1                     # row number of your header (skipped)
```

Your sheet should look like:

| A (URL)                        | B (Pricing Summary) |
|-------------------------------|---------------------|
| https://competitor.com/pricing |                     |
| https://another.com/pricing    |                     |

The script skips any rows where column B is already filled, so it's safe to re-run.

---

## 5. Run

```bash
python pricing_agent.py
```

---

## Tuning tips

**JS-heavy pages are slow to render** — increase `PAGE_LOAD_WAIT` (default: 3s) if
you're getting empty page text on React/Next.js sites.

**Context window too small** — reduce `MAX_PAGE_CHARS` (default: 12,000) if Ollama
returns errors about context length. Qwen2.5-Coder 14B supports up to ~32k tokens
but the Ollama default context is often 4k. Set it explicitly when starting Ollama:
```bash
OLLAMA_NUM_CTX=16384 ollama serve
```
Or pass it per-request by adding `"options": {"num_ctx": 16384}` to the model params.

**Rate limiting from competitor sites** — add a longer `time.sleep()` between URLs
in the `run()` function, or randomize the user agent in `fetch_url()`.

**Consultation-only companies** — the system prompt instructs the model to output
`"Requires consultation — no public pricing listed."` for these cases. This lands
verbatim in the sheet cell.
