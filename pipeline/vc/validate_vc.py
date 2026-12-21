"""Check data/vc/*.csv against the raw scrape and measure how often each status rule agrees with Y Combinator's own labels."""
import collections as C
import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VC = ROOT / "data/vc"
read = lambda n: list(csv.DictReader(open(VC / f"{n}.csv", encoding="utf-8")))
private, public, inv, firms, evidence, excluded = (read(n) for n in ("private_companies", "now_public", "investments", "vc_firms", "status_evidence", "excluded_records"))
funds = read("portfolio_funds")
raw = json.loads((ROOT / "crunchmini_all_data.json").read_text())
every = private + public + funds
failed = 0


def check(label, bad):
    global failed
    bad = list(bad)
    failed += bool(bad)
    print("FAIL" if bad else "ok  ", label, f"({len(bad)}) {bad[:5]}" if bad else "")


squash = lambda s: re.sub(r"[\W_]+", "", (s or "").lower())
ids = {c["company_id"] for c in every}
used = [x for i in inv for x in i["source_record_ids"].split(" | ")] + [e["portfolio_record_id"] for e in excluded]
rawids = {r["portfolio_record_id"] for r in raw["portfolio_records"]}
repeats = lambda values: [k for k, n in C.Counter(values).items() if n > 1]
check("company ids are unique", repeats(c["company_id"] for c in every))
check("each website appears on one company", repeats(c["website"] for c in every if c["website"]))
check("each raw record is used exactly once", repeats(used) + sorted(rawids ^ set(used)))
check("each (company, VC) pair appears once", repeats((i["company_id"], i["vc_firm_id"]) for i in inv))
check("investments point to known companies", {i["company_id"] for i in inv} ^ ids)
check("investments point to known VC firms", {i["vc_firm_id"] for i in inv} - {f["vc_firm_id"] for f in firms})
per = C.defaultdict(set)
for i in inv:
    per[i["company_id"]].add(i["vc_firm"])
check("VC lists and counts match the investments table", [c["name"] for c in every if set(c["vc_firms"].split(" | ")) != per[c["company_id"]] or int(c["vc_count"]) != len(per[c["company_id"]])])
check("no company is listed as its own acquirer", [c["name"] for c in every if c["acquirer"] and squash(c["acquirer"]) == squash(c["name"])])
check("only acquired companies have an acquirer", [c["name"] for c in every if c["acquirer"] and not c["status"].startswith("acquired")])
check("status values are from the documented set", {c["status"] for c in private} - {"active", "acquired", "acquired_or_renamed", "shut_down", "inactive", "exited", "formerly_public", "public_unverified", "unknown"})
check("every status except unknown has a source", [c["name"] for c in every if (c["status"] != "unknown") != bool(c["status_source"] and c["status_evidence"])])
check("no company name is blank or still HTML-escaped", [c["name"] for c in every if not c["name"].strip() or re.search(r"&(?:amp|#\d+);", c["name"])])
sec = {c["company_id"] for c in csv.DictReader(open(ROOT / "data/companies.csv"))}
check("US-listed companies link to the public company table", [c["name"] for c in public if c["status"] == "public" and c["public_company_id"] not in sec])

print("\nAgreement with Y Combinator labels (evidence rule -> what YC says):")
by = C.defaultdict(list)
for e in evidence:
    by[e["company_id"]].append(e)
table = C.defaultdict(C.Counter)
for rows in by.values():
    yc = [e["status"] for e in rows if e["source"] == "y_combinator" and e["confidence"] == "high"]
    for e in rows if yc else []:
        if e["source"] != "y_combinator":
            table[e["status"], e["source"]][yc[0]] += 1
for k, n in sorted(table.items()):
    print("  ", *k, dict(n.most_common()))
sys.exit(bool(failed))
