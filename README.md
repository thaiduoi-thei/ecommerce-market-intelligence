# Ecommerce Market Intelligence V1 (Shopee Vietnam)

Commercial Market Research, Competitor Price Benchmarking, and Price Tracking workspace for Shopee Vietnam.

## Features
- **Market Research**: Live Addlivetag API search by Shop URL/ID, Category, or Product Keywords.
- **Competitor Benchmark**: Strict attribute-verified exact product matching, side-by-side price comparison, seller-deduped price charts, manual competitor URL mapping, and Excel export.
- **Price Tracking**: Multi-day historical price tracking, Reference vs Current prices, and BAU vs Campaign comparison.
- **Settings**: Product Master, Excel import/export roundtrip, refresh schedules, campaign calendar, and API diagnostics.

## Local Windows Setup & Usage
1. Copy `.env.example` to `.env` and set `ADDLIVETAG_API_KEY`.
2. Double-click `OPEN_DASHBOARD.bat` to launch the dashboard on `http://localhost:8501`.
3. Run tests: `py -3.12 -m pytest -v`.

## Cloud Deployment (Streamlit Community Cloud + MotherDuck Free Tier)
1. **Private GitHub Repository**: Push this sanitized repository to a **private** GitHub repo (`.env`, `.streamlit/secrets.toml`, `data/*.duckdb`, `data/excel/*.xlsx`, and browser profiles are excluded via `.gitignore`).
2. **Persistent Storage (Free Tier)**: Create a free MotherDuck account (<https://motherduck.com/>) and copy your service token. Set `DB_PATH = "md:ecommerce_market_intel?motherduck_token=YOUR_TOKEN"` so DuckDB persists across Streamlit Cloud restarts and GitHub Actions runs.
3. **Streamlit Community Cloud**:
   - Deploy `app/dashboard.py` as a **Private App** (authorized viewers only) from your private GitHub repo.
   - Add `ADDLIVETAG_API_KEY` and `DB_PATH` under **App Settings -> Secrets** (see `.streamlit/secrets.toml.example`).
4. **GitHub Actions Automation**:
   - Add `ADDLIVETAG_API_KEY` and `DB_PATH` under **Repository Settings -> Secrets and variables -> Actions -> Secrets**.
   - To avoid duplicate runs with local Windows Task Scheduler, scheduled cloud jobs only run when **Repository Variable** `CLOUD_AUTOMATION_ENABLED` is set to `true` (disable local `REMOVE_SCHEDULE.bat` when switching to cloud).
