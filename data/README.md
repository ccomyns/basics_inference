# US public companies: seed data

Companies whose securities trade in the US, keyed by SEC CIK.

## Files

| File | One row per | Key |
|---|---|---|
| `companies.csv` | company | `company_id` |
| `securities.csv` | ticker | `ticker`, with `company_id` |
| `financials.csv` | reported figure | `company_id`, `metric`, `period_end`, `unit` |
| `company_former_names.csv` | earlier name | `company_id` |
| `companies.db` | the same four tables in SQLite, with keys enforced | |
| `manifest.json` | build time, source checksums, row counts | |

Column types are in `pipeline/schema.sql`. Load `cik`, `sic`, `ein` and postal codes as text to keep leading zeros.

## Who is included

`listing_tier`:

- `exchange`: common shares, ADRs or partnership units listed on a US exchange. Also SPACs that have only listed units so far.
- `exchange_non_common_only`: only bonds, preferred shares or similar are listed, such as Georgia Power.
- `otc`: quoted over the counter, according to the SEC ticker file.

ETFs are excluded. So are companies that have registered with the SEC but have no exchange yet. OTC companies unknown to the SEC are missing.

Tickers get reused and companies change them. Use `company_id` for joins, never `ticker`.

## Columns to read before using

| Column | Meaning |
|---|---|
| `company_id` | `CIK` plus the 10-digit SEC ID. `NOCIK-<ticker>` for banks that file with a bank regulator instead of the SEC |
| `sec_reporting_status` | `current`, `new_registrant` (no annual report yet), `delinquent` (none in 18 months), `deregistration_filed`, `deregistered`, `no_annual_report` (mostly foreign companies quoted OTC), `files_with_bank_regulator` |
| `sector`, `industry` | FinanceDatabase. `sic` is the SEC's own code, `nasdaq_sector` is Nasdaq's |
| `hq_*` | Business address given to the SEC. `hq_source` says where this was replaced because a foreign company gave a US agent's address |
| `country_conflict` | 1 when Nasdaq names a different country |
| `market_cap_usd` | Nasdaq's figure. The snapshot time is in `manifest.json` |
| `market_cap_from_sec_shares_usd` | Last price times the SEC share count, for US filers with one listed class |
| `market_cap_check` | Whether those two agree within 10%. Review `mismatch` rows before relying on either |
| `revenue`, `net_income` | Latest annual figures, always the same period and currency. See `financials_currency` and `financials_period_end` |
| `financials_review` | `older_than_18_months` or `net_income_exceeds_revenue`. The second can be real or a sign error in the filing |
| `total_assets` | Latest available balance sheet, which can be newer than the annual figures |
| `predecessor_cik`, `financials_cik` | After a reorganisation a company gets a new CIK. Where the new one has no annual figures, they come from the old one |
| `financials.quality_flag` | `implausible_vs_assets`: likely a scale error in the filing. Kept here, never used in `companies` |
| `employees` | Wikidata, only about 2% of listed companies |

Blank means unknown. Some foreign ADRs are typed `common` because the exchange file does not label them as ADRs.

## Rebuild

Needs Python 3.11+, `requests`, and `SEC_CONTACT` in `.env`.

    python3 pipeline/fetch_sec.py       # 1.6 GB
    python3 pipeline/fetch_frames.py    # skips files it already has
    python3 pipeline/fetch_ifrs.py      # skips files it already has
    python3 pipeline/fetch_public.py
    python3 pipeline/build.py
    python3 pipeline/validate.py --live

To refresh financials, first delete `data/raw/sec/frames` and `data/raw/sec/ifrs`. The periods to fetch are listed at the top of `fetch_frames.py` and need extending each year.

## Sources

- SEC EDGAR: identity, addresses, filing status, financials, share counts
- Nasdaq Trader symbol files: the official list of what is listed
- github.com/rreichel3/US-Stock-Symbols: prices and market cap, copied from Nasdaq's screener
- github.com/JerBouma/FinanceDatabase (MIT): sector, website, description, ISIN
- GLEIF: LEI, matched through ISIN
- Wikidata (CC0): founding year, employees
- github.com/jadchaar/sec-cik-mapper, February 2025: used only to find predecessor CIKs

Check the terms for Nasdaq data and for ISINs before redistributing them in a commercial product.
