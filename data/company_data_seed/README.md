# Company seed data

Four UTF-8 CSV files with header rows. Empty cells mean "not known" and should load as NULL. `manifest.json` has the row count, SHA-256 and longest value for each file.

| File | One row per | Key |
|---|---|---|
| `public_companies.csv` | company with US-traded securities, from SEC and Nasdaq data | `company_id` (`CIK…`, or `NOCIK-<ticker>` for a few banks) |
| `private_companies.csv` | company found on VC portfolio pages that isn't in the public file | `company_id` (`vcco_…`) |
| `investment_firms.csv` | investment firm; all are venture capital for now | `investment_firm_id` (`vc_firm_…`) |
| `investments.csv` | firm and company pair | `investment_firm_id` + `company_id` |

## Rules that hold in these files

- Keys are unique, and no `company_id` is in both company files.
- Every ID in `investments.csv` exists in the matching file. `company_kind` (`public` or `private`) says which company file to look in.
- Every private company has at least one investment firm. Many public companies have none.

## Notes on columns

- **IDs are text.** `cik`, `ein`, `sic`, `hq_postal_code`, `phone` and `lei` are also text, because numbers would lose leading zeros.
- **`private_companies.status`** is one of `active`, `acquired`, `acquired_or_renamed`, `shut_down`, `inactive`, `exited`, `formerly_public`, `public_unverified` or `unknown`.
  - `active` usually means only that the company's website loads.
  - `inactive` means the website is gone, so the company either closed or was absorbed.
- **`status_confidence`** is `high`, `medium`, `low` or empty.
- **`vc_firms` and `vc_count`** are for convenience. `investments.csv` is the source of truth.
- **Lists in one cell** are separated by ` | `: `vc_firms`, `other_names` and `investment_years`.
- **`possible_duplicate`** is 1 when the company may repeat another row with the same name.
- **`matched_by_name_only`** is 1 when the firm's page gave no usable website, so the link rests on the company's name.
- **Company names are not unique.** Never join or deduplicate on them.
