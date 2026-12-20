"""Check the built tables. Exits non-zero if any hard check fails.

python3 pipeline/validate.py          local checks against the raw files
python3 pipeline/validate.py --live   also compares a random sample with the SEC's live API
"""
import csv
import json
import random
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from build import OUT, PUB, SEC, lei_ok

db = sqlite3.connect(f"file:{OUT / 'companies.db'}?mode=ro", uri=True)
failures = 0


def rows(sql, *args):
    return db.execute(sql, args).fetchall()


def check(label, bad):
    global failures
    failures += bool(bad)
    print(f"{'FAIL' if bad else 'ok  '} {label}" + (f": {len(bad)} e.g. {bad[:5]}" if bad else ""))


def isin_ok(isin):
    if len(isin) != 12 or not isin.isalnum():
        return False
    digits = "".join(str(int(c, 36)) for c in isin)
    total = sum(sum(divmod(int(d) * (2 if i % 2 else 1), 10)) for i, d in enumerate(reversed(digits)))
    return total % 10 == 0


def local():
    check("foreign keys resolve", rows("PRAGMA foreign_key_check"))
    check("every company has exactly one primary security", rows("SELECT company_id FROM securities GROUP BY 1 HAVING sum(is_primary)<>1"))
    check("every company has a security", rows("SELECT company_id FROM companies WHERE company_id NOT IN (SELECT company_id FROM securities)"))
    check("primary ticker matches the securities table", rows(
        "SELECT c.company_id FROM companies c LEFT JOIN securities s ON s.ticker=c.primary_ticker AND s.company_id=c.company_id AND s.is_primary=1 WHERE s.ticker IS NULL"))
    have = {t for (t,) in rows("SELECT ticker FROM securities")}
    listed = set()
    for f in ("nasdaqlisted.txt", "otherlisted.txt"):
        with open(PUB / f) as fh:
            for r in csv.DictReader(fh, delimiter="|", quoting=csv.QUOTE_NONE):
                t = r.get("Symbol") or r.get("ACT Symbol")
                if t and not t.startswith("File Creation") and r["Test Issue"] != "Y" and r["ETF"] != "Y":
                    listed.add(t)
    check("every listed non-ETF security is present", sorted(listed - have))
    sec = {r[2]: r[0] for r in json.loads((SEC / "company_tickers_exchange.json").read_text())["data"]}
    check("ticker to CIK agrees with the SEC file", [
        (t, c) for t, c in rows("SELECT sec_ticker, company_id FROM securities WHERE sec_ticker IS NOT NULL") if f"CIK{sec[t]:010d}" != c])
    check("unmapped securities are only known bank-regulator filers", rows(
        "SELECT s.ticker FROM securities s JOIN companies c USING(company_id) WHERE c.cik IS NULL AND c.sec_reporting_status<>'files_with_bank_regulator'"))
    check("ISIN check digits", [i for (i,) in rows("SELECT isin FROM securities WHERE isin IS NOT NULL") if not isin_ok(i)])
    check("one company per ISIN", rows("SELECT isin, group_concat(ticker) FROM securities WHERE isin IS NOT NULL GROUP BY 1 HAVING count(DISTINCT company_id)>1"))
    check("one company per LEI", rows("SELECT lei, group_concat(primary_ticker) FROM companies WHERE lei IS NOT NULL GROUP BY 1 HAVING count(*)>1"))
    check("LEI check digits", [x for (x,) in rows("SELECT lei FROM companies WHERE lei IS NOT NULL") if not lei_ok(x)])
    check("no future dates", rows(
        "SELECT company_id FROM companies WHERE max(coalesce(latest_filing_date,''),coalesce(financials_period_end,''),coalesce(total_assets_as_of,''),coalesce(shares_outstanding_as_of,''))>?", date.today().isoformat()))
    check("us_based agrees with hq_country", rows("SELECT company_id FROM companies WHERE us_based<>(hq_country='United States')"))
    check("headline financials use no flagged value", rows(
        "SELECT c.company_id FROM companies c JOIN financials f ON f.company_id=c.company_id AND f.period_end=c.financials_period_end AND f.unit=c.financials_currency "
        "WHERE f.quality_flag IS NOT NULL AND ((f.metric='revenue' AND f.value=c.revenue) OR (f.metric='net_income' AND f.value=c.net_income))"))
    check("revenue is not negative for operating companies above $1B", rows(
        "SELECT primary_ticker FROM companies WHERE revenue<0 AND market_cap_usd>1e9 AND company_type='Operating company'"))
    for table in ("companies", "securities", "financials", "company_former_names"):
        with open(OUT / f"{table}.csv", newline="", encoding="utf-8") as f:
            n = sum(1 for _ in csv.reader(f)) - 1
        check(f"{table}.csv has the same rows as the database", [] if n == rows(f"SELECT count(*) FROM {table}")[0][0] else [n])


def live(n=60):
    from sec_client import get
    random.seed(date.today().isoformat())
    sample = random.sample(rows("SELECT cik, sec_name, primary_ticker, sic FROM companies WHERE cik IS NOT NULL"), n)

    def company(r):
        s = get(f"https://data.sec.gov/submissions/CIK{r[0]}.json").json()
        return [] if s["name"] == r[1] and s["sic"] == (r[3] or "") and s["tickers"] else [(r[2], s["name"], s["sic"], s["tickers"])]

    facts = random.sample(rows(
        "SELECT c.primary_ticker, f.source_cik, f.taxonomy, f.concept, f.unit, f.period_start, f.period_end, f.value FROM companies c JOIN financials f "
        "ON f.company_id=c.company_id AND f.metric='revenue' AND f.period_end=c.financials_period_end AND f.unit=c.financials_currency WHERE f.concept NOT LIKE '%+%'"), n)

    def fact(r):
        data = get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{r[1]}/{r[2]}/{r[3]}.json").json()["units"][r[4]]
        same = [x for x in data if x.get("start") == r[5] and x["end"] == r[6]]
        newest = max(same, key=lambda x: x["filed"], default=None)
        return [] if newest and newest["val"] == r[7] else [(r[0], r[3], r[6], r[7], newest and newest["val"])]

    with ThreadPoolExecutor(6) as pool:
        check(f"live SEC profile matches for {n} random companies", sum(pool.map(company, sample), []))
        check(f"live SEC revenue matches for {n} random companies", sum(pool.map(fact, facts), []))


local()
if "--live" in sys.argv:
    live()
print("failed checks:", failures)
sys.exit(bool(failures))
