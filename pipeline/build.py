"""Build the company tables from data/raw.

The SEC CIK is the join key. Names are only used to vet FinanceDatabase rows, which are keyed by ticker.
"""
import bz2
import collections as C
import csv
import hashlib
import io
import json
import re
import sqlite3
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT, SEC, PUB = ROOT / "data", ROOT / "data/raw/sec", ROOT / "data/raw/public"
EXCHANGES = {"Q": "Nasdaq", "N": "NYSE", "A": "NYSE American", "P": "NYSE Arca", "Z": "Cboe BZX", "F": "TXSE"}
ANNUAL = {"10-K", "10-KT", "20-F", "40-F"}
STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND "
             "OH OK OR PA PR RI SC SD TN TX UT VT VA VI GU WA WV WI WY".split())
COMMON = {"common", "adr", "lp_units"}


def load(path):
    return json.loads(Path(path).read_text())


def num(x):
    try:
        return float(str(x).replace("$", "").replace(",", ""))
    except ValueError:
        return None


def tidy(s):
    return re.sub(r"\s+", " ", s).strip() or None if s else None


def title(s):
    s = tidy(s)
    return re.sub(r"(?<=[A-Za-z]')S\b", "s", s.title()) if s and s.isupper() else s


# ---------- names ----------
TAIL = re.compile(r"""\s*(?:\s-\s.*|\(?\bcommon\s+(?:stock|shares?|units?|stcok).*|\bcommon$|\bordinary\s+shares?.*
  |\bclass\s+[a-z](?:-\d)?\b.*|\b(?:sponsored\s+)?american\s+deposi?[a-z]*ry.*|\bdepositary\s+(?:shares?|units?|receipts?|sh\b).*
  |\bsubordinate\s+voting.*|\bcapital\s+stock.*|\bshares?\s+of\s+beneficial.*|\bsponsored\s+adr.*|\bADSs?\b(?!-).*|\bADRs?\b.*
  |\b(?:ny|new\s+york)\s+regist.*|\bredeemable\s+warr.*|\bwarrants?\b.*|\bunits?\b(?:,|\s+(?:rep|each|consist|\()|$).*)$""", re.I | re.X)
SUFFIX = {"the", "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "llc", "lp", "sa",
          "nv", "ag", "se", "and", "holdings", "holding", "group", "new", "de", "spa", "ab", "asa", "trust", "com", "adr", "md"}


def clean(name):
    n = (tidy(TAIL.sub("", name)) or name).strip(" ,-")
    n = re.sub(r"\s+(?:New|Voting|Unsponsored|Non-Voting|\(New\)|\(The\)|Series [A-Z0-9]{1,3}(?: Non-Voting| Operating Partnership)?)$", "", n)
    words = n.split()
    for i in range(2, len(words) - 1):  # some listings repeat the name
        if re.sub(r"\W", "", "".join(words[:i])).lower() == re.sub(r"\W", "", "".join(words[i:])).lower():
            n = " ".join(words[:i])
            break
    return n.strip(" ,-") or name


def key(name):
    n = name.lower().replace("&", " and ").replace("'", "").replace(".com", " com")
    n = re.sub(r"/[a-z]{2,3}/?$|\(.*?\)", "", n).replace(".", "")
    words = re.sub(r"[^a-z0-9]+", " ", n).split()
    return [w for w in words if w not in SUFFIX] or words


def same(a, b):
    a, b = key(a), key(b)
    if "".join(a) == "".join(b):
        return True
    m = min(len(a), len(b))
    return m > 0 and a[:m] == b[:m] and (m >= 2 or len(a[0]) >= 5)


# ---------- securities ----------
def sec_symbol(t):
    """Nasdaq Trader symbol to SEC symbol: ABR$D to ABR-PD, AAC.W to AAC-WT."""
    t = re.sub(r"\$([A-Z]?)", r"-P\1", t)
    t = re.sub(r"\.W([A-Z]?)$", r"-WT\1", t)
    return re.sub(r"\.R$", "-RI", re.sub(r"\.U$", "-UN", t)).replace(".", "-")


FUND_NAME = re.compile(r"(?:preferred|pfd) (?:and|&|securities (?:and|&)|income)|(?:bond|income|mortgage) (?:trust|fund|and income)|preferred bank|perpetuals\.com")
DESCRIPTORS = [
    ("warrant", r"\bwarrants?\b|\(adw\)"),
    ("unit", r"(?:equity|corporate) units?\b|\bunits?\b(?:\.?$|,? \(?(?:each )?consist|,? each)"),
    ("right", r"\brights?\b(?=,| to\b| each| that|\.?$)|contingent value"),
    ("etn", r"\betns?\b|exchange[- ]traded note"),
    ("structured_product", r"\bstrats\b|\bcorts\b|\bpplus\b|synthetic fixed|structured? products|corp backed"),
    ("debt", r"\bnotes?\b|debenture|mortgage bonds?|subordinated deb|\bbonds\b|\bzones\b"),
    ("preferred", r"\d%|preferred|preference|\bpfd\b|perpetual|capital trust|(?<!american )(?<!ordinary )(?<!global )deposit[ao]ry sh"),
    ("adr", r"(?:american|global) deposi?[a-z]*ry|\badss?\b(?!-)|\badrs?\b|depositary rec"),
    ("lp_units", r"limited partner|\bunits representing|common units|investment trust units"),
    ("common", r"(?:common|ordinary|ord|capital) (?:stock|shares?)|subordinate voting"),
]


TYPE_OVERRIDES = {"BNS": "common"}  # listed as "Pfd 3 Ordinary Shares"


def security_type(ticker, name):
    low = name.lower()
    if "$" in ticker:
        return "preferred"
    for pattern, kind in ((r"\.U$", "unit"), (r"\.W[A-Z]?$", "warrant"), (r"\.R$", "right")):
        if re.search(pattern, ticker):
            return kind
    if low.startswith("tennessee valley"):
        return "debt"
    if ticker in TYPE_OVERRIDES:
        return TYPE_OVERRIDES[ticker]
    if "common stock purchase warrant" in low or "(adw)" in low:
        return "warrant"
    fund = FUND_NAME.search(low)
    hits = []
    for kind, pattern in DESCRIPTORS:
        if fund and kind in ("preferred", "debt"):
            pattern = r"\d%"
        m = re.search(pattern, low)
        if m:
            hits.append((m.start(), kind))
    kind = min(hits)[1] if hits else "common"
    if kind == "preferred" and re.search(r"\d% .*\b(?:notes?|bonds|debentures?|subordinated)\b", low):
        return "debt"
    if kind == "unit" and re.search(r"\bl\.?p\.?\s+units$", low):
        return "lp_units"
    return kind


def otc_type(ticker, name):
    for pattern, kind in ((r"-P[A-Z]?$", "preferred"), (r"-W", "warrant"), (r"-U", "unit"), (r"-R", "right")):
        if re.search(pattern, ticker):
            return kind
    if name.upper().endswith("/ADR"):
        return "adr"
    fifth = {"Y": "adr", "P": "preferred", "O": "preferred", "N": "preferred", "M": "preferred", "W": "warrant", "U": "unit", "R": "right"}
    return fifth.get(ticker[4], "common") if len(ticker) == 5 else "common"


def load_securities():
    tickers = load(SEC / "company_tickers_exchange.json")
    sec_rows = [dict(zip(tickers["fields"], r)) for r in tickers["data"]]
    by_ticker = {r["ticker"]: r for r in sec_rows}
    screener = {}
    for e in ("nasdaq", "nyse", "amex"):
        for r in load(PUB / f"screener_{e}.json"):
            screener[re.sub(r"\.WS", ".W", r["symbol"].strip().replace("/", ".").replace("^", "$"))] = r
    out, all_listed = [], set()
    for f in ("nasdaqlisted.txt", "otherlisted.txt"):
        with open(PUB / f) as fh:
            for r in csv.DictReader(fh, delimiter="|", quoting=csv.QUOTE_NONE):
                t = r.get("Symbol") or r.get("ACT Symbol")
                if not t or t.startswith("File Creation"):
                    continue
                sym = {"NE.A": "NE-WTA"}.get(t) or sec_symbol(t)
                all_listed.add(sym)
                if r["Test Issue"] == "Y" or r["ETF"] == "Y":
                    continue
                hit = by_ticker.get(sym)
                name = r["Security Name"].strip()
                out.append(dict(ticker=t, sec_ticker=sym if hit else None, cik=hit and hit["cik"], security_name=name,
                                security_type="warrant" if t == "NE.A" else security_type(t, name),
                                exchange=EXCHANGES[r.get("Exchange") or "Q"], q=screener.get(t, {})))
    for r in sec_rows:
        if r["exchange"] == "OTC" and r["ticker"] not in all_listed:
            out.append(dict(ticker=r["ticker"], sec_ticker=r["ticker"], cik=r["cik"], security_name=r["name"],
                            security_type=otc_type(r["ticker"], r["name"]), exchange="OTC", q={}))
    stats = {
        "sec_tickers_with_no_exchange_excluded": sum(r["exchange"] is None for r in sec_rows),
        "sec_exchange_tickers_not_in_current_listings_excluded": sum(
            r["exchange"] not in (None, "OTC") and r["ticker"] not in all_listed for r in sec_rows),
    }
    return out, stats


# ---------- SEC submissions ----------
def filings(z, names, sub):
    """Yield (form, date, file number), newest first, reading older pages only if the caller gets that far."""
    r = sub["filings"]["recent"]
    yield from zip(r["form"], r["filingDate"], r["fileNumber"])
    for page in sub["filings"]["files"]:
        if page["name"] in names:
            p = json.loads(z.read(page["name"]))
            yield from zip(p["form"], p["filingDate"], p["fileNumber"])


PERIODIC = {"10-K", "10-KT", "10-Q", "20-F", "40-F", "6-K"}
REGISTRANT = ("S-", "F-", "10-", "8-K", "8-A", "6-K", "20FR", "40FR", "N-", "425", "424B")


def filing_profile(z, names, sub, today, listed):
    annual = dereg = fund = periodic = None
    registered = False
    for form, day, number in filings(z, names, sub):
        base = form.split("/")[0]
        if (number or "").startswith("814-") and base not in ("3", "4", "5"):  # those are ownership reports about a fund the company holds
            fund = fund or "Business development company"
        elif base in ("N-CSR", "N-CSRS", "NPORT-P"):
            fund = fund or "Closed-end or registered fund"
        if base in PERIODIC:
            periodic = periodic or day
        registered = registered or base.startswith(REGISTRANT)
        if base.startswith(("15-", "15F-")):
            dereg = dereg or day
        if base in ANNUAL:
            annual = (form, day)
            break
    recent = sub["filings"]["recent"]["filingDate"]
    cutoff = (today - timedelta(days=548)).isoformat()
    grace = (date.fromisoformat(dereg) + timedelta(days=30)).isoformat() if dereg else None
    if dereg and not (periodic and periodic > grace) and not (listed and recent and recent[0] > grace):
        status = "deregistration_filed" if listed else "deregistered"  # a Form 15 for one class does not count while the company keeps reporting
    elif (annual and annual[1] >= cutoff) or fund == "Closed-end or registered fund":
        status = "current"
    elif annual:
        status = "delinquent"
    elif not listed:
        status = "no_annual_report"
    else:
        status = "new_registrant" if registered else "files_with_bank_regulator"
    return annual or (None, None), recent[0] if recent else None, status, fund


COUNTRY_NAMES = {"Korea, Republic of": "South Korea", "Virgin Islands, British": "British Virgin Islands", "I9": "Cote d'Ivoire", "Czech Republic": "Czechia"}


def address(sub):
    for kind in ("business", "mailing"):
        a = (sub["addresses"] or {}).get(kind) or {}
        code = a.get("stateOrCountry") or a.get("countryCode")
        if a.get("city") or code:
            break
    desc = a.get("country") or a.get("stateOrCountryDescription") or ""
    desc = COUNTRY_NAMES.get(desc, desc)
    if code in STATES:
        region, country = code, "United States"
    elif desc.endswith(", Canada"):
        region, country = desc[:-8], "Canada"
    else:
        region, country = title(a.get("foreignStateTerritory")), "Canada" if desc.startswith("Canada") else desc or None
    return dict(hq_street=title(", ".join(x for x in (a.get("street1"), a.get("street2")) if x)), hq_city=re.sub(r",\s*\S*\d.*$", "", title(a.get("city")) or "") or None,
                hq_region=region, hq_postal_code=tidy(a.get("zipCode")), hq_country=country, hq_source="SEC business address",
                us_based=int(country == "United States") if country else None)


# ---------- financials ----------
METRICS = {"Revenues": "revenue", "RevenueFromContractWithCustomerExcludingAssessedTax": "revenue",
           "RevenueFromContractWithCustomerIncludingAssessedTax": "revenue", "RevenuesNetOfInterestExpense": "revenue", "RegulatedAndUnregulatedOperatingRevenue": "revenue",
           "NetIncomeLoss": "net_income", "ProfitLoss": "net_income", "Assets": "total_assets", "StockholdersEquity": "equity",
           "EntityCommonStockSharesOutstanding": "shares_outstanding"}
IFRS = [("revenue", ("Revenue", "RevenueFromContractsWithCustomers")),
        ("net_income", ("ProfitLossAttributableToOwnersOfParent", "ProfitLoss")),
        ("total_assets", ("Assets",)), ("equity", ("EquityAttributableToOwnersOfParent", "Equity"))]


def rank(fact):
    # several revenue tags can coexist: net-of-interest is the headline for banks, otherwise the largest is the total
    if fact["metric"] == "net_income":
        return fact["concept"] == "NetIncomeLoss", 0  # attributable to the parent, where reported
    return fact["concept"] in ("RevenuesNetOfInterestExpense", BANK_SUM), fact["value"]


BANK_SUM = "InterestIncomeExpenseNet+NoninterestIncome"
CONTRACT = "RevenueFromContractWithCustomer"


def load_financials(ciks, financial_firms):
    """{cik: {metric: [fact, ...]}} with one fact per metric, period end and unit."""
    best, parts = {}, C.defaultdict(dict)
    for f in sorted((SEC / "frames").glob("*.json")):
        tax, concept, unit, _ = f.stem.split("__")
        if concept in ("InterestIncomeExpenseNet", "NoninterestIncome"):
            for r in load(f)["data"]:
                if r["cik"] in financial_firms:
                    parts[(r["cik"], r["start"], r["end"])][concept] = r
            continue
        metric = METRICS[concept]
        for r in load(f)["data"]:
            if concept.startswith(CONTRACT) and r["cik"] in financial_firms:
                continue  # for banks, insurers and REITs this tag covers fees only, not total revenue
            if r["cik"] in ciks:
                k = (r["cik"], metric, r["end"], unit)
                new = dict(metric=metric, start=r.get("start"), end=r["end"], value=r["val"], unit=unit, taxonomy=tax, concept=concept, accn=r["accn"])
                if k not in best or rank(new) > rank(best[k]):
                    best[k] = new
    for (cik, start, end), p in parts.items():
        k = (cik, "revenue", end, "USD")
        if len(p) == 2 and best.get(k, {}).get("concept") != "RevenuesNetOfInterestExpense":
            best[k] = dict(metric="revenue", start=start, end=end, value=sum(x["val"] for x in p.values()), unit="USD", taxonomy="us-gaap", concept=BANK_SUM,
                           accn=p["InterestIncomeExpenseNet"]["accn"])
    for f in (SEC / "ifrs").glob("*.json"):
        cik = int(f.stem)
        if cik not in ciks:
            continue
        facts = load(f)
        for metric, concepts in IFRS:
            found = {}
            for concept in reversed(concepts):  # preferred concept last, so it overwrites
                for unit, vals in facts.get(concept, {}).items():
                    if not re.fullmatch("[A-Z]{3}", unit):
                        continue
                    for v in sorted(vals, key=lambda v: v["filed"]):  # the latest filing wins, so restatements apply
                        if not v["form"].startswith(("20-F", "40-F")) or v["end"] < "2024-01-01":
                            continue
                        if "start" in v and not 350 <= (date.fromisoformat(v["end"]) - date.fromisoformat(v["start"])).days <= 380:
                            continue
                        found[(cik, metric, v["end"], unit)] = dict(metric=metric, start=v.get("start"), end=v["end"], value=v["val"], unit=unit,
                                                                    taxonomy="ifrs-full", concept=concept, accn=v["accn"])
            best.update(found)
    out = C.defaultdict(lambda: C.defaultdict(list))
    today = date.today().isoformat()
    best = {k: v for k, v in best.items() if v["end"] <= today}
    assets = {}
    for (cik, metric, _, unit), fact in best.items():
        if metric == "total_assets":
            assets[cik, unit] = max(assets.get((cik, unit), 0), fact["value"])
    for (cik, metric, _, unit), fact in best.items():
        top = assets.get((cik, unit))
        # a filer that tagged thousands as units, or the reverse, shows up as profit far above everything it owns
        fact["flag"] = "implausible_vs_assets" if metric in ("net_income", "revenue") and top and abs(fact["value"]) > max(100 * top, 1e9) else None
        if metric == "net_income" and top and top > 1e6 and abs(fact["value"]) > max(5 * top, 1e9):
            fact["flag"] = "implausible_vs_assets"
        fact["cik"] = cik
        out[cik][metric].append(fact)
    return out


def headline(facts):
    """Latest unflagged fact, preferring the home currency over a same-date US dollar convenience translation."""
    return max((f for f in facts if not f["flag"]), key=lambda f: (f["end"], f["unit"] != "USD"), default=None)


def annual_figures(facts):
    """Revenue, net income and assets that share a currency. Revenue and net income also share a period."""
    rev, ni = headline(facts.get("revenue", [])), headline(facts.get("net_income", []))
    lead = rev or ni
    if rev and ni and (rev["end"], rev["unit"]) != (ni["end"], ni["unit"]):
        ni = next((x for x in facts["net_income"] if (x["end"], x["unit"]) == (rev["end"], rev["unit"]) and not x["flag"]), None)
    assets = headline([a for a in facts.get("total_assets", []) if not lead or a["unit"] == lead["unit"]])
    unit = (lead or assets or {}).get("unit")
    review = None
    if lead and lead["end"] < (date.today() - timedelta(days=548)).isoformat():
        review = "older_than_18_months"
    elif rev and ni and rev["value"] > 0 and ni["value"] > rev["value"]:
        review = "net_income_exceeds_revenue"  # real for one-off gains, but also how sign errors look
    return dict(financials_review=review, revenue=rev and rev["value"], net_income=ni and ni["value"], financials_currency=unit, financials_period_end=lead and lead["end"],
                total_assets=assets and assets["value"], total_assets_as_of=assets and assets["end"])


# ---------- other sources ----------
def wikidata():
    info = {}
    for r in load(PUB / "wikidata_company.json")["results"]["bindings"]:
        d = info.setdefault(r["cik"]["value"].strip().lstrip("0"), {"q": set(), "inc": set(), "site": set()})
        d["q"].add(r["c"]["value"])
        if "inc" in r and re.match(r"\d{4}-", r["inc"]["value"]):
            d["inc"].add(int(r["inc"]["value"][:4]))
        if "site" in r:
            d["site"].add(r["site"]["value"])
    for r in load(PUB / "wikidata_employees.json")["results"]["bindings"]:
        d = info.get(r["cik"]["value"].strip().lstrip("0"))
        n = num(r["n"]["value"])
        e = (r["d"]["value"][:10], int(n or 0))
        if d and n and re.match(r"\d{4}-", e[0]) and e > d.get("emp", ("", 0)):
            d["emp"] = e
    return {k: v for k, v in info.items() if len(v["q"]) == 1}  # one SEC ID on several entities is ambiguous


def lei_ok(lei):
    """Format and ISO 7064 check digits. The SEC field is typed in by filers and holds phone numbers and tax IDs."""
    return bool(re.fullmatch(r"[A-Z0-9]{18}\d{2}", lei or "")) and int("".join(str(int(c, 36)) for c in lei)) % 97 == 1


def drop_shared(rows, column):
    """Blank an identifier claimed by more than one company: at most one is right and we cannot tell which."""
    owners = C.defaultdict(set)
    for r in rows:
        if r[column]:
            owners[r[column]].add(r["company_id"])
    shared = {k for k, v in owners.items() if len(v) > 1}
    for r in rows:
        if r[column] in shared:
            r[column] = None
    return len(shared)


def load_lei(isins):
    with zipfile.ZipFile(PUB / "isin_lei.zip") as z, z.open(z.namelist()[0]) as f:
        rows = (line.decode().strip().replace('"', "").split(",") for line in f)
        found = C.defaultdict(set)
        for r in rows:
            if r[1] in isins:
                found[r[1]].add(r[0])
    return {k: v.pop() for k, v in found.items() if len(v) == 1}


def finance_database():
    with bz2.open(PUB / "equities.bz2") as f:
        rows = csv.DictReader(io.TextIOWrapper(f, encoding="utf-8"))
        return {r["symbol"]: r for r in rows if "." not in r["symbol"]}


def company_type(sic, fund, nasdaq_industry):
    if sic == "6770" or (nasdaq_industry == "Blank Checks" and not sic):
        return "SPAC or shell"
    if fund:
        return fund
    return {"6221": "Commodity or currency trust", "6189": "Asset-backed or structured issuer", "6798": "REIT"}.get(sic, "Operating company")


def pick_primary(ss, listed, spac):
    """Most traded listed common class; then SPAC units, OTC common, and anything else."""
    commons = [s for s in listed if s["security_type"] in COMMON]
    if commons:
        return max(commons, key=lambda s: ((num(s["q"].get("marketCap")) or 0) > 0, num(s["q"].get("volume")) or 0)), "exchange"
    units = [s for s in listed if s["security_type"] == "unit"]
    if spac and units:
        return units[0], "exchange"
    otc_common = [s for s in ss if s["exchange"] == "OTC" and s["security_type"] in COMMON]
    return (listed or otc_common or ss)[0], "exchange_non_common_only" if listed else "otc"


def market_cap(quotes, commons, primary, shares, foreign, today):
    """Nasdaq's figure, our own from SEC share counts, and whether they agree within 10%."""
    caps = [c for c in (num(q.get("marketCap")) for q in quotes) if c]
    cap, price, own = int(max(caps)) if caps and commons else None, num(primary["q"].get("lastsale")), None
    fresh = shares and shares["value"] and shares["end"] >= (today - timedelta(days=270)).isoformat()
    if fresh and price and len(commons) == 1 and primary["security_type"] == "common" and not foreign:
        own = int(shares["value"] * price)
    if not cap:
        return cap, "no_nasdaq_value", own
    return cap, "not_checkable" if not own else "ok" if abs(cap / own - 1) <= 0.1 else "mismatch", own


# ---------- build ----------
def fees_only(sic):
    """Banks, lenders, brokers, insurers, landlords and REITs, but not exchanges or insurance agents."""
    return bool(sic) and (sic[:2] in ("60", "61", "63") or sic in ("6211", "6282", "6512", "6513", "6798"))


def build():
    today = date.today()
    secs, stats = load_securities()
    groups = C.OrderedDict()
    for s in secs:
        s["company_id"] = f"CIK{s['cik']:010d}" if s["cik"] else f"NOCIK-{s['ticker']}"
        groups.setdefault(s["company_id"], []).append(s)
    live = {s["cik"] for s in secs if s["cik"]}
    old = {}
    with open(PUB / "cik_2025_02.csv") as f:
        for r in csv.DictReader(f):
            old[r["Ticker"]] = (int(r["CIK"]), r["Name"])
    lei = load_lei({r["isin"] for r in finance_database().values() if r["isin"]})
    fd, wd = finance_database(), wikidata()
    companies, former, financials = [], [], []
    with zipfile.ZipFile(SEC / "submissions.zip") as z:
        names = set(z.namelist())
        sics = {c: json.loads(z.read(f"CIK{c:010d}.json"))["sic"] for c in live | {c for c, _ in old.values() if f"CIK{c:010d}.json" in names}}
        fins = load_financials(set(sics), {c for c, v in sics.items() if fees_only(v)})
        for cid, ss in groups.items():
            cik = ss[0]["cik"]
            sub = json.loads(z.read(f"CIK{cik:010d}.json")) if cik else None
            get = (sub or {}).get
            sic = get("sic") or None
            listed = [s for s in ss if s["exchange"] != "OTC"]
            commons = [s for s in listed if s["security_type"] in COMMON]
            primary, tier = pick_primary(ss, listed, sic == "6770")
            for s in ss:
                s["is_primary"] = int(s is primary)
            annual, latest, status, fund = filing_profile(z, names, sub, today, bool(listed)) if sub else ((None, None), None, "files_with_bank_regulator", None)

            sec_name = get("name")
            aliases = [sec_name] + [n["name"] for n in get("formerNames")] if sub else []
            listing_name = clean(primary["security_name"])
            name = re.sub(r"/(ADR|[A-Z]{2,3})/?$", "", sec_name or "").strip()

            f = {}
            for s in sorted(ss, key=lambda s: -s["is_primary"]):
                row = fd.get(s["sec_ticker"] or s["ticker"])
                if row and any(same(row["name"], a) for a in aliases + [clean(s["security_name"])]):
                    if s["security_type"] != "adr" or row["isin"].startswith("US"):  # some ADR rows carry the home-market ISIN
                        s["isin"] = row["isin"] or None
                    f = f or row
            if tier == "exchange" and len(listing_name) <= 70 and (not sec_name or same(listing_name, sec_name) or (f and same(listing_name, f["name"]))):
                name = listing_name
            w = wd.get(str(cik), {})
            quotes = [s["q"] for s in sorted(listed, key=lambda s: -s["is_primary"]) if s["q"] and s["security_type"] in COMMON | {"unit"}]
            nas = {k: next((q[k].strip() for q in quotes if q.get(k, "").strip()), None) for k in ("sector", "industry", "country", "ipoyear")}
            if sub:
                addr = address(sub)
            else:
                country = f.get("country") or nas["country"]
                addr = dict(hq_street=None, hq_city=f.get("city") or None, hq_region=f.get("state") or None, hq_postal_code=f.get("zipcode") or None,
                            hq_country=country, hq_source="FinanceDatabase", us_based=int(country == "United States") if country else None)
            if sub and addr["us_based"] and (annual[0] or "").startswith(("20-F", "40-F")) and f.get("country") not in (None, "", "United States") and nas["country"] != "United States":
                # foreign issuers often give the SEC a US agent's address
                addr = dict(hq_street=None, hq_city=f["city"] or None, hq_region=f["state"] or None, hq_postal_code=f["zipcode"] or None,
                            hq_country=f["country"], hq_source="FinanceDatabase", us_based=0)
            facts, predecessor = fins.get(cik, {}), None
            prior = old.get(primary["sec_ticker"])
            if cik and prior and prior[0] != cik and prior[0] not in live and any(same(prior[1], a) for a in aliases + [listing_name]):
                predecessor = prior[0]
                if not facts.get("revenue") and not facts.get("net_income"):  # new registrant after a reorganisation, with no annual figures yet
                    facts = {**fins.get(predecessor, {}), **{k: v for k, v in facts.items() if v}}
            fin_cik = predecessor if predecessor and any(x["cik"] == predecessor for k in ("revenue", "net_income") for x in facts.get(k, [])) else cik
            shares = max(facts.get("shares_outstanding", []), key=lambda x: x["end"], default=None)
            cap, check, own_cap = market_cap(quotes, commons, primary, shares, (annual[0] or "").startswith(("20-F", "40-F")), today)
            emp = w.get("emp", ("", None))
            if emp[0] < str(today.year - 3):
                emp = (None, None)
            fye, ein = get("fiscalYearEnd"), get("ein")
            companies.append(dict(
                company_id=cid, cik=f"{cik:010d}" if cik else None, name=name, sec_name=sec_name, listing_tier=tier,
                primary_ticker=primary["ticker"], primary_exchange=primary["exchange"], company_type=company_type(sic, fund, nas["industry"]),
                sec_reporting_status=status, latest_annual_form=annual[0], latest_annual_filing_date=annual[1], latest_filing_date=latest,
                filer_category=re.sub(r"\s*<br>\s*", "; ", get("category") or "").strip("; ") or None,
                sic=sic, sic_description=tidy(get("sicDescription")), sector=f.get("sector") or None, industry=f.get("industry") or None,
                nasdaq_sector=nas["sector"], nasdaq_industry=nas["industry"], state_of_incorporation=get("stateOfIncorporationDescription") or None,
                ein=ein if ein and ein.strip("0") else None, lei=next((lei[s["isin"]] for s in ss if s.get("isin") in lei), None) or (get("lei") if lei_ok(get("lei")) else None), fiscal_year_end=f"{fye[:2]}-{fye[2:]}" if fye else None,
                **addr, nasdaq_country=nas["country"],
                country_conflict=int(addr["hq_country"] != nas["country"]) if addr["hq_country"] and nas["country"] else None,
                phone=tidy(get("phone")), website=f.get("website") or (min(w["site"], key=len) if w.get("site") else None),
                description=tidy(f.get("summary")), ipo_year=int(nas["ipoyear"]) if nas["ipoyear"] else None,
                founded_year=min(w["inc"]) if w.get("inc") else None, employees=emp[1], employees_as_of=emp[0],
                market_cap_usd=cap, market_cap_check=check, market_cap_from_sec_shares_usd=own_cap, shares_outstanding=shares and shares["value"], shares_outstanding_as_of=shares and shares["end"],
                **annual_figures(facts), predecessor_cik=f"{predecessor:010d}" if predecessor else None,
                financials_cik=f"{fin_cik:010d}" if fin_cik and facts else None))
            for n in get("formerNames") or []:
                former.append(dict(company_id=cid, former_name=n["name"], from_date=(n["from"] or "")[:10] or None, to_date=(n["to"] or "")[:10] or None))
            for group in facts.values():
                for x in sorted(group, key=lambda x: x["end"]):
                    financials.append(dict(company_id=cid, metric=x["metric"], period_start=x["start"], period_end=x["end"], value=x["value"], unit=x["unit"],
                                           taxonomy=x["taxonomy"], concept=x["concept"], accession_number=x["accn"], source_cik=f"{x['cik']:010d}", quality_flag=x["flag"]))
    companies.sort(key=lambda r: (-(r["market_cap_usd"] or 0), r["company_id"]))
    securities = [dict(ticker=s["ticker"], sec_ticker=s["sec_ticker"], company_id=s["company_id"], security_name=s["security_name"],
                       security_type=s["security_type"], exchange=s["exchange"], is_primary=s["is_primary"], isin=s.get("isin"),
                       last_price_usd=num(s["q"].get("lastsale")), volume=int(num(s["q"].get("volume")) or 0) if s["q"] else None,
                       nasdaq_market_cap_usd=int(num(s["q"].get("marketCap")) or 0) or None) for s in secs]
    stats["shared_isins_blanked"] = drop_shared(securities, "isin")
    stats["shared_leis_blanked"] = drop_shared(companies, "lei")
    return dict(companies=companies, securities=securities, financials=financials, company_former_names=former), stats


def main():
    tables, stats = build()
    tmp = OUT / "companies.db.part"
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript((ROOT / "pipeline/schema.sql").read_text())
    for name, rows in tables.items():  # keys are enforced here, before any existing output is replaced
        cols = list(rows[0])
        db.executemany(f"INSERT INTO {name} ({','.join(cols)}) VALUES ({','.join(':' + c for c in cols)})", rows)
    db.commit()
    db.close()
    tmp.replace(OUT / "companies.db")
    for name, rows in tables.items():
        with open(OUT / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, rows[0].keys(), lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
    sources = {}
    for p in sorted([*PUB.glob("*"), SEC / "submissions.zip", SEC / "company_tickers_exchange.json"]):
        with open(p, "rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        stamp = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
        sources[p.name] = dict(retrieved=stamp, bytes=p.stat().st_size, sha256=digest)
    commit = load(PUB / "screener_commit.json")[0]
    manifest = dict(built=datetime.now(timezone.utc).isoformat(timespec="seconds"), screener_snapshot=commit["commit"]["committer"]["date"],
                    screener_commit=commit["sha"], rows={k: len(v) for k, v in tables.items()}, notes=stats, sources=sources)
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    print(manifest["rows"], stats, manifest["screener_snapshot"])


if __name__ == "__main__":
    main()
