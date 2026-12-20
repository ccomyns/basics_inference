"""Download the SEC reference files used by the build."""
from sec_client import ROOT, download

RAW = ROOT / "data" / "raw" / "sec"
FILES = {
    "company_tickers_exchange.json": "https://www.sec.gov/files/company_tickers_exchange.json",
    "submissions.zip": "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip",
}
for name, url in FILES.items():
    path = download(url, RAW / name)
    print(name, path.stat().st_size, flush=True)
