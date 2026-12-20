"""Annual IFRS facts for 20-F/40-F filers. SEC frames do not cover IFRS, so this goes company by company.

Keeps only the concepts the build uses. Safe to stop and rerun: finished companies are skipped.
"""
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor

from sec_client import ROOT, get

RAW = ROOT / "data" / "raw" / "sec"
OUT = RAW / "ifrs"
OUT.mkdir(exist_ok=True)
CONCEPTS = ("Revenue", "RevenueFromContractsWithCustomers", "ProfitLoss", "ProfitLossAttributableToOwnersOfParent",
            "Assets", "Equity", "EquityAttributableToOwnersOfParent")
tickers = json.loads((RAW / "company_tickers_exchange.json").read_text())
ciks = sorted({row[0] for row in tickers["data"]})


def wanted(z, cik):
    forms = json.loads(z.read(f"CIK{cik:010d}.json"))["filings"]["recent"]["form"]
    return any(f.startswith(("20-F", "40-F")) for f in forms)


def fetch(cik):
    dest = OUT / f"{cik:010d}.json"
    if dest.exists():
        return 0
    try:
        facts = get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json").json()["facts"].get("ifrs-full", {})
    except RuntimeError as e:
        if "404" not in str(e):
            raise
        facts = {}
    dest.write_text(json.dumps({c: facts[c]["units"] for c in CONCEPTS if c in facts}))
    return 1


with zipfile.ZipFile(RAW / "submissions.zip") as z:
    todo = [c for c in ciks if wanted(z, c)]
print(len(todo), "foreign annual filers", flush=True)
with ThreadPoolExecutor(6) as pool:
    print("fetched", sum(pool.map(fetch, todo)))
