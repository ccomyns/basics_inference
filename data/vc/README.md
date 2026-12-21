# VC portfolio companies

Built from `crunchmini_all_data.json`, a scrape of VC firms' portfolio pages. The raw file is never changed.

## Files

| File | One row per | Use it for |
|---|---|---|
| `private_companies.csv` | company | The main list: deduplicated, with VC firms and operating status |
| `now_public.csv` | company | Portfolio companies that are now listed on a stock exchange. US ones link to `data/companies.csv` through `public_company_id` |
| `portfolio_funds.csv` | fund | Portfolio entries that are investment funds, not companies. Chosen by hand in `pipeline/vc/investment_funds_reviewed.csv` |
| `investments.csv` | company and VC firm | Joins between the two. `source_record_ids` points back to the raw scrape |
| `vc_firms.csv` | VC firm | Firm details and number of companies found |
| `status_evidence.csv` | piece of evidence | Every status signal found, including those that lost |
| `excluded_records.csv` | raw record | Records that name no company, such as "Stealth" |

Join on `company_id` and `vc_firm_id`. Lists inside a cell, such as `vc_firms`, are separated by ` | `.

`company_id` is made from the website's domain, or from the name if there is no website. It stays the same between runs unless the chosen website changes.

## Status values

| `status` | Meaning |
|---|---|
| `active` | The website loads under the company's own domain, or Y Combinator lists it as active, and nothing contradicts that |
| `acquired` | A source says it was bought, or its website now leads to a known buyer |
| `acquired_or_renamed` | Its website leads to a different name; the evidence can't tell a sale from a rebrand |
| `shut_down` | A source says it closed |
| `inactive` | Its website is gone, parked or reused. It may have closed or been absorbed by a buyer |
| `exited` | The investor exited or the company was dissolved, with no detail on how |
| `formerly_public` | It was on Nasdaq or the NYSE but isn't in the current US listings. Usually bought or delisted |
| `public_unverified` | A source says it went public, but no current listing was found |
| `unknown` | No usable evidence, often because the scrape had no website |

`status_confidence`, `status_source` and `status_evidence` show why each status was chosen. `signals_conflict` is 1 where sources disagree.

Evidence comes from the VC's own text, the company's homepage, Y Combinator's directory, Wikidata and the current US listings in `data/companies.csv`.

## How companies are matched

1. Records with the same website domain are one company, provided the name fits that domain. If it doesn't, the VC was usually linking to the buyer, so the record stays separate.
2. Two domains are joined if one redirects to the other under a similar name, or if the names match exactly and either the descriptions are similar or the name is long and fits both domains.
3. Records with no website are matched on exact name, only where there is one clear candidate. Otherwise they stay separate with `possible_duplicate` = 1.

Companies that match the public list automatically are moved to `now_public.csv`. Same-name and former-name pairs that the rules couldn't settle were checked by hand; those decisions are in `pipeline/vc/public_matches_reviewed.csv`.

## Known limits

- `active` means the website works. It doesn't prove that the business is trading.
- Companies that share a name are kept apart unless something ties them together, so some duplicates remain.
- `match_basis` = `name` rows rest on the name alone and could combine two companies with the same name.
- Investment years are missing for most companies, because most portfolio pages don't give them.
- Acquirer names are copied from free text and are not standardised.
- Funds were removed by name and description, so a few may remain, along with some crypto tokens.

## Rebuild

```
python3 pipeline/vc/check_sites.py          # visit homepages; resumes if stopped
python3 pipeline/vc/check_sites.py --retry  # second attempt for failures
python3 pipeline/vc/build_vc.py
python3 pipeline/vc/validate_vc.py
python3 pipeline/vc/export_seed.py          # files for the data platform, in data/company_data_seed/
```

The scripts need `tldextract`, `aiohttp` and `certifi`, plus the downloaded Y Combinator, Wikidata and public suffix files in `data/raw/vc/`, which git ignores. No script downloads those files yet.
