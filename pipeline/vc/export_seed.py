"""Write the four files the data platform loads, and stop if any of them breaks a rule the loader relies on."""
import collections as C
import csv
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VC, OUT = ROOT / "data/vc", ROOT / "data/company_data_seed"
read = lambda p: list(csv.DictReader(open(p, encoding="utf-8")))
public = read(ROOT / "data/companies.csv")
private, listed, links, firms = (read(VC / f"{n}.csv") for n in ("private_companies", "now_public", "investments", "vc_firms"))
KEEP = "company_id name website status status_confidence status_source status_evidence acquirer vc_count vc_firms description first_investment_year latest_investment_year other_names match_basis possible_duplicate".split()

private_out = [{k: c[k] for k in KEEP} for c in private]
to_public = {c["company_id"]: c["public_company_id"] for c in listed if c["public_company_id"]}
private_ids, public_ids = {c["company_id"] for c in private}, {c["company_id"] for c in public}
merged = {}
for link in links:
    cid = to_public.get(link["company_id"], link["company_id"])
    if cid not in private_ids and cid not in public_ids:
        continue  # listed only outside the US, or a fund
    row = merged.setdefault((link["vc_firm_id"], cid), dict(investment_firm_id=link["vc_firm_id"], company_id=cid, company_kind="private" if cid in private_ids else "public", years=set(), name_only=[]))
    row["years"] |= set(filter(None, link["investment_years"].split(" | ")))
    row["name_only"].append(link["matched_by_name_only"] == "1")
investments = [dict(investment_firm_id=r["investment_firm_id"], company_id=r["company_id"], company_kind=r["company_kind"], investment_years=" | ".join(sorted(r["years"])), matched_by_name_only=int(all(r["name_only"])))
               for _, r in sorted(merged.items())]
n_private = C.Counter(i["investment_firm_id"] for i in investments if i["company_kind"] == "private")
n_public = C.Counter(i["investment_firm_id"] for i in investments if i["company_kind"] == "public")
firms_out = [dict(investment_firm_id=f["vc_firm_id"], name=f["name"], firm_type="venture_capital", website=f["website"], description=f["description"], private_company_count=n_private[f["vc_firm_id"]], public_company_count=n_public[f["vc_firm_id"]]) for f in firms]
tables = dict(public_companies=public, private_companies=private_out, investment_firms=firms_out, investments=investments)

unique = lambda rows, *k: len({tuple(r[x] for x in k) for r in rows}) == len(rows)
firm_ids = {f["investment_firm_id"] for f in firms_out}
assert unique(public, "company_id") and unique(private_out, "company_id") and unique(firms_out, "investment_firm_id") and unique(investments, "investment_firm_id", "company_id")
assert not private_ids & public_ids
assert all(i["investment_firm_id"] in firm_ids for i in investments)
assert {i["company_id"] for i in investments if i["company_kind"] == "private"} == private_ids, "every private company needs a VC firm"
assert all(r["name"].strip() for t in (public, private_out, firms_out) for r in t)
assert len({c["website"] for c in private_out if c["website"]}) == sum(bool(c["website"]) for c in private_out)
hidden = re.compile("[\x00-\x08\x0b-\x1f\u00ad\u200b-\u200f\ufeff\ufffd]")
assert not [r for t in (private_out, firms_out) for r in t if any(hidden.search(str(v)) for v in r.values())], "invisible characters"

OUT.mkdir(exist_ok=True)
manifest = {}
for name, rows in tables.items():
    path = OUT / f"{name}.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, rows[0].keys(), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    back = read(path)
    assert len(back) == len(rows)
    manifest[path.name] = dict(rows=len(rows), sha256=hashlib.sha256(path.read_bytes()).hexdigest(), columns=list(rows[0]), max_length={k: max(len(r[k] or "") for r in back) for k in rows[0]})
(OUT / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
print({k: v["rows"] for k, v in manifest.items()}, C.Counter(i["company_kind"] for i in investments), "status", C.Counter(c["status"] for c in private_out))
