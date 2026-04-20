"""
pricing_agent.py

Reads URLs from a Google Sheet, uses a local Ollama LLM (Qwen2.5-Coder 14B)
with a playwright-backed web browsing tool to analyze pricing pages, and
writes summaries back to the sheet.

Setup:
    pip install openai playwright gspread google-auth beautifulsoup4
    playwright install chromium
    ollama pull qwen2.5-coder:14b

Google Sheets auth:
    Create a service account in Google Cloud Console, share your sheet with
    the service account email, and download the JSON key to credentials.json.
    See README for full instructions.
"""

import json
import os
import re
import time
import gspread
from dotenv import load_dotenv
from google.oauth2.service_account import Credentials
from openai import OpenAI
from playwright.sync_api import sync_playwright
from bs4 import BeautifulSoup

load_dotenv()

# ── Configuration ─────────────────────────────────────────────────────────────

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:14b")

# Your Google Sheet ID (from the URL: /d/<SHEET_ID>/edit)
SHEET_ID = os.environ["GOOGLE_SHEET_ID"]

# Column letters in your sheet (1-indexed column numbers)
URL_COLUMN = 2        # Column A: competitor URLs
SUMMARY_COLUMN = 3    # Column B: where summaries are written
HEADER_ROW = 1        # Row number of the header (skipped during processing)

CREDENTIALS_FILE = "credentials.json"

# How long to wait for JS-heavy pages to settle (seconds)
PAGE_LOAD_WAIT = 3

# Max characters of page text passed to the LLM (keeps context manageable)
MAX_PAGE_CHARS = 12_000

# ── Ollama client ─────────────────────────────────────────────────────────────

client = OpenAI(base_url=OLLAMA_BASE_URL, api_key="ollama")

# ── Tool definition ───────────────────────────────────────────────────────────

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": (
                "Fetches a URL and returns the visible text content of the page. "
                "Use this to read pricing pages. If the page requires JavaScript "
                "to render (e.g. React/Vue apps), the rendered text is returned. "
                "Returns an error string if the page cannot be fetched."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The full URL to fetch, including https://",
                    }
                },
                "required": ["url"],
            },
        },
    }
]

# ── Tool implementation ───────────────────────────────────────────────────────

def fetch_url(url: str) -> str:
    """
    Fetches a URL using a headless Playwright browser (handles JS rendering),
    strips HTML noise, and returns clean visible text up to MAX_PAGE_CHARS.
    """
    print(f"    [fetch_url] {url}")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                )
            )
            page.goto(url, wait_until="networkidle", timeout=30_000)
            time.sleep(PAGE_LOAD_WAIT)  # let lazy-loaded elements settle
            html = page.content()
            browser.close()

        # Strip to visible text
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "head"]):
            tag.decompose()
        text = soup.get_text(separator="\n", strip=True)
        # Collapse excessive blank lines
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text[:MAX_PAGE_CHARS]

    except Exception as e:
        return f"ERROR fetching {url}: {e}"


TOOL_REGISTRY = {"fetch_url": fetch_url}

# ── Agent loop ────────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """You are a competitive pricing analyst. Your job is to visit
a competitor's website and produce a concise pricing summary for a business client.

Instructions:
- Use the fetch_url tool to read the pricing page.
- If the pricing page links to sub-pages (e.g. /pricing/enterprise), fetch those too.
- Identify: pricing model (per post, usage-based, flat fee, freemium, etc.),
  plan names and prices, key feature differences between tiers, and any
  notable acquisition tactics (free trials, annual discounts, etc.).
- If the company requires a sales consultation or does not publicly list prices,
  respond ONLY with: "Requires consultation — no public pricing listed."
- Be concise. Output 3–6 bullet points maximum.
- Do not include preamble like "Here is a summary". Just the bullets."""


def _parse_raw_tool_call(content: str) -> dict | None:
    """
    Some Ollama models emit tool calls as raw JSON text in msg.content instead
    of using the structured tool_calls field. This tries to extract and parse
    that JSON so we can execute the tool anyway.

    Returns a dict with 'name' and 'arguments' keys, or None if not detected.
    """
    if not content:
        return None
    # Strip markdown code fences if present
    cleaned = re.sub(r"```(?:json)?\s*|\s*```", "", content).strip()
    # Unescape doubled quotes (sometimes models double-escape)
    cleaned = cleaned.replace('""', '"')
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict) and "name" in parsed and "arguments" in parsed:
            return parsed
    except (json.JSONDecodeError, ValueError):
        pass
    return None


def analyze_pricing(url: str) -> str:
    """
    Runs the tool-use agent loop for a single URL.
    Returns a pricing summary string.
    """
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": f"Analyze the pricing strategy for this competitor: {url}",
        },
    ]

    print(f"\n  Analyzing: {url}")

    for iteration in range(6):  # max 6 tool calls per URL
        response = client.chat.completions.create(
            model=MODEL,
            messages=messages,
            tools=TOOLS,
            tool_choice="auto",
        )

        msg = response.choices[0].message

        # ── Structured tool call (preferred) ──────────────────────────────────
        if msg.tool_calls:
            messages.append(msg)
            for tool_call in msg.tool_calls:
                fn_name = tool_call.function.name
                fn_args = json.loads(tool_call.function.arguments)
                result = TOOL_REGISTRY.get(fn_name, lambda **_: f"Unknown tool: {fn_name}")(**fn_args)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": result,
                    }
                )
            continue

        # ── Fallback: model emitted raw JSON tool call in content ─────────────
        raw_call = _parse_raw_tool_call(msg.content or "")
        if raw_call:
            fn_name = raw_call["name"]
            fn_args = raw_call["arguments"] if isinstance(raw_call["arguments"], dict) else json.loads(raw_call["arguments"])
            print(f"    [fallback tool call] {fn_name}({fn_args})")
            result = TOOL_REGISTRY.get(fn_name, lambda **_: f"Unknown tool: {fn_name}")(**fn_args)
            # Inject as a synthetic assistant + tool turn so the model can continue
            messages.append({"role": "assistant", "content": msg.content})
            messages.append({"role": "user", "content": f"Tool result for {fn_name}:\n{result}\n\nNow provide your pricing summary."})
            continue

        # ── No tool call → final answer ────────────────────────────────────────
        return msg.content.strip()

    return "ERROR: Agent did not produce a summary within the iteration limit."

# ── Google Sheets integration ─────────────────────────────────────────────────

def get_sheet():
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_file(CREDENTIALS_FILE, scopes=scopes)
    gc = gspread.authorize(creds)
    return gc.open_by_key(SHEET_ID).sheet1


def run():
    print("Connecting to Google Sheets...")
    sheet = get_sheet()

    all_values = sheet.get_all_values()
    # Skip header row; collect (row_index, url) pairs where URL column is non-empty
    rows_to_process = [
        (i + 1 + HEADER_ROW, row[URL_COLUMN - 1].strip())
        for i, row in enumerate(all_values[HEADER_ROW:])
        if len(row) >= URL_COLUMN and row[URL_COLUMN - 1].strip()
    ]

    # Skip rows that already have a summary written
    rows_to_process = [
        (row_num, url)
        for row_num, url in rows_to_process
        if len(all_values[row_num - 1]) < SUMMARY_COLUMN
        or not all_values[row_num - 1][SUMMARY_COLUMN - 1].strip()
    ]

    print(f"Found {len(rows_to_process)} URLs to process.\n")

    for row_num, url in rows_to_process:
        try:
            summary = analyze_pricing(url)
        except Exception as e:
            summary = f"ERROR: {e}"

        print(f"  → Writing summary to row {row_num}")
        sheet.update_cell(row_num, SUMMARY_COLUMN, summary)
        time.sleep(1)  # avoid Sheets API rate limits

    print("\nDone.")


if __name__ == "__main__":
    run()
