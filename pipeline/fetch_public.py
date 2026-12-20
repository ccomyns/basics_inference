"""Download the non-SEC sources in parallel. No contact details are sent to these hosts."""
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

RAW = Path(__file__).resolve().parent.parent / "data" / "raw" / "public"
RAW.mkdir(parents=True, exist_ok=True)
UA = {"User-Agent": "company-list-script/1.0"}
GH = "https://raw.githubusercontent.com/"
FILES = {
    "nasdaqlisted.txt": "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
    "otherlisted.txt": "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt",
    "equities.bz2": GH + "JerBouma/FinanceDatabase/main/compression/equities.bz2",
    "cik_2025_02.csv": GH + "jadchaar/sec-cik-mapper/main/mappings/stocks/mappings.csv",
    "screener_commit.json": "https://api.github.com/repos/rreichel3/US-Stock-Symbols/commits?per_page=1",
    **{f"screener_{e}.json": GH + f"rreichel3/US-Stock-Symbols/main/{e}/{e}_full_tickers.json"
       for e in ("nasdaq", "nyse", "amex")},
}
SPARQL = {
    "wikidata_company.json": "SELECT ?c ?cik ?inc ?site WHERE { ?c wdt:P5531 ?cik. OPTIONAL{?c wdt:P571 ?inc} OPTIONAL{?c wdt:P856 ?site} }",
    "wikidata_employees.json": "SELECT ?c ?cik ?n ?d WHERE { ?c wdt:P5531 ?cik; p:P1128 ?e. ?e ps:P1128 ?n; pq:P585 ?d. }",
}


def fetch_lei(_):
    """GLEIF publishes a dated ISIN-to-LEI file; ask which one is current, then get it."""
    latest = requests.get("https://mapping.gleif.org/api/v2/isin-lei/latest", headers=UA, timeout=30).json()
    with requests.get(latest["data"]["attributes"]["downloadLink"], headers=UA, timeout=60, stream=True) as r:
        r.raise_for_status()
        tmp = RAW / "isin_lei.zip.part"
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    zipfile.ZipFile(tmp).close()  # a truncated archive fails here
    tmp.replace(RAW / "isin_lei.zip")
    return "isin_lei.zip", (RAW / "isin_lei.zip").stat().st_size


def fetch(item):
    if item[0] == "isin_lei.zip":
        return fetch_lei(item)
    name, url = item
    if name in SPARQL:
        r = requests.get("https://query.wikidata.org/sparql", params={"query": url, "format": "json"}, headers=UA, timeout=90)
    else:
        r = requests.get(url, headers=UA, timeout=90)
    r.raise_for_status()
    if name.endswith(".json"):
        json.loads(r.content)  # a query that times out midway is not valid JSON
    if name.endswith("listed.txt") and b"File Creation Time" not in r.content[-200:]:
        raise RuntimeError(f"Truncated: {name}")
    (RAW / name).write_bytes(r.content)
    return name, len(r.content)


with ThreadPoolExecutor(4) as pool:
    for done in pool.map(fetch, {**FILES, **SPARQL, "isin_lei.zip": None}.items()):
        print(*done)
