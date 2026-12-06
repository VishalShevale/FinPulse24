# FinPulse24 — Zero-Cost Automated 24-Category AI Finance Platform

Git-as-a-Database (JAMstack) automated finance intelligence platform:

- **`data/categories.json`** — 24 categories grouped into 4 hubs with RSS & Google News feeds.
- **`scripts/run_pipeline.py`** — Python 3.12 ETL + AI curation pipeline (`gemini-2.5-flash` primary, Groq fallback) outputting `data/feeds/<slug>.json` and `data/pulse.json`.
- **`.github/workflows/scrape-and-curate.yml`** — Runs every 12 hours (`30 1,13 * * *`, 07:00 & 19:00 IST) and commits updated JSONs to `data/`.
- **`web/`** — Static Astro + Tailwind CSS terminal frontend ready for Cloudflare Pages (`npm run build` -> `web/dist`).

## Local Verification

```bash
# Python syntax check
python -m py_compile scripts/run_pipeline.py scripts/schemas.py

# Pipeline test mode (first 3 categories)
GEMINI_API_KEY=your_key python scripts/run_pipeline.py --test

# Frontend build
cd web
npm install
npm run build
```
