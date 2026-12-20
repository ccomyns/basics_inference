"""Download SEC XBRL frames: one value per company for a concept, unit and period.

Finished files are skipped. Delete data/raw/sec/frames to refresh them all.
"""
from concurrent.futures import ThreadPoolExecutor

from sec_client import ROOT, download

RAW = ROOT / "data" / "raw" / "sec" / "frames"
YEARS = ("CY2024", "CY2025", "CY2026")  # fiscal years ending mid-2026 are in CY2026
QUARTERS = ("CY2025Q3I", "CY2025Q4I", "CY2026Q1I", "CY2026Q2I", "CY2026Q3I", "CY2026Q4I")
FOREIGN = ("CNY", "JPY", "CAD", "EUR", "GBP", "CHF", "HKD", "KRW", "TWD", "INR", "ILS", "AUD", "SGD", "BRL", "MXN")
REVENUE = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax")
US_ONLY = ("RevenuesNetOfInterestExpense", "RegulatedAndUnregulatedOperatingRevenue", "InterestIncomeExpenseNet", "NoninterestIncome")

WANTED = [("us-gaap", c, "USD", p) for c in REVENUE + US_ONLY + ("NetIncomeLoss", "ProfitLoss") for p in YEARS]
WANTED += [("us-gaap", c, "USD", p) for c in ("Assets", "StockholdersEquity") for p in QUARTERS]
WANTED += [("us-gaap", c, u, p) for c in REVENUE[:2] + ("NetIncomeLoss",) for u in FOREIGN for p in YEARS]
WANTED += [("us-gaap", c, u, p) for c in ("Assets", "StockholdersEquity") for u in FOREIGN for p in ("CY2025Q4I", "CY2026Q1I", "CY2026Q2I")]
WANTED += [("dei", "EntityCommonStockSharesOutstanding", "shares", p) for p in QUARTERS[1:]]


def fetch(item):
    tax, concept, unit, period = item
    dest = RAW / f"{tax}__{concept}__{unit}__{period}.json"
    if dest.exists():
        return "kept"
    try:
        download(f"https://data.sec.gov/api/xbrl/frames/{tax}/{concept}/{unit}/{period}.json", dest)
        return "fetched"
    except RuntimeError as e:
        if "404" in str(e):  # nobody reported this combination
            return "empty"
        raise


with ThreadPoolExecutor(4) as pool:
    results = list(pool.map(fetch, WANTED))
print({r: results.count(r) for r in sorted(set(results))})
