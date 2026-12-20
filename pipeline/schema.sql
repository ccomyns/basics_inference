CREATE TABLE companies (
  company_id TEXT PRIMARY KEY, cik TEXT UNIQUE, name TEXT NOT NULL, sec_name TEXT, listing_tier TEXT NOT NULL
    CHECK (listing_tier IN ('exchange','exchange_non_common_only','otc')),
  primary_ticker TEXT NOT NULL, primary_exchange TEXT NOT NULL, company_type TEXT NOT NULL,
  sec_reporting_status TEXT NOT NULL, latest_annual_form TEXT, latest_annual_filing_date TEXT, latest_filing_date TEXT,
  filer_category TEXT, sic TEXT, sic_description TEXT, sector TEXT, industry TEXT, nasdaq_sector TEXT, nasdaq_industry TEXT,
  state_of_incorporation TEXT, ein TEXT, lei TEXT, fiscal_year_end TEXT,
  hq_street TEXT, hq_city TEXT, hq_region TEXT, hq_postal_code TEXT, hq_country TEXT, hq_source TEXT, us_based INTEGER, nasdaq_country TEXT, country_conflict INTEGER,
  phone TEXT, website TEXT, description TEXT, ipo_year INTEGER, founded_year INTEGER, employees INTEGER, employees_as_of TEXT,
  market_cap_usd INTEGER, market_cap_check TEXT, market_cap_from_sec_shares_usd INTEGER, shares_outstanding INTEGER, shares_outstanding_as_of TEXT,
  financials_review TEXT, revenue NUMERIC, net_income NUMERIC, financials_currency TEXT, financials_period_end TEXT, total_assets NUMERIC, total_assets_as_of TEXT,
  predecessor_cik TEXT, financials_cik TEXT
);
CREATE TABLE securities (
  ticker TEXT PRIMARY KEY, sec_ticker TEXT, company_id TEXT NOT NULL REFERENCES companies(company_id), security_name TEXT,
  security_type TEXT NOT NULL, exchange TEXT NOT NULL, is_primary INTEGER NOT NULL CHECK (is_primary IN (0,1)),
  isin TEXT, last_price_usd NUMERIC, volume INTEGER, nasdaq_market_cap_usd INTEGER
);
CREATE TABLE financials (
  company_id TEXT NOT NULL REFERENCES companies(company_id), metric TEXT NOT NULL, period_start TEXT, period_end TEXT NOT NULL,
  value NUMERIC NOT NULL, unit TEXT NOT NULL, taxonomy TEXT NOT NULL, concept TEXT NOT NULL, accession_number TEXT NOT NULL,
  source_cik TEXT NOT NULL, quality_flag TEXT,
  PRIMARY KEY (company_id, metric, period_end, unit)
);
CREATE TABLE company_former_names (
  company_id TEXT NOT NULL REFERENCES companies(company_id), former_name TEXT NOT NULL, from_date TEXT, to_date TEXT
);
