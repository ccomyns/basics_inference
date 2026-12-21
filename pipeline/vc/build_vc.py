"""Turn scraped VC portfolio pages into one deduplicated company list with an operating status.

Identity: a company is its own web domain where it has one, otherwise its exact cleaned name.
Records that share a name but not a domain stay apart unless a redirect or near-identical description joins them.
Status: every signal is kept in status_evidence.csv; companies get the strongest one, with a confidence level.
"""
import collections as C
import csv
import functools
import hashlib
import html
import json
import math
import re
import sqlite3
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlparse

import tldextract

ROOT = Path(__file__).resolve().parents[2]
RAW, OUT = ROOT / "data/raw/vc", ROOT / "data/vc"
extract = tldextract.TLDExtract(suffix_list_urls=((RAW / "psl.dat").as_uri(),), cache_dir=None, include_psl_private_domains=True)

# hosts where a page says nothing about who owns the domain
PLATFORMS = set("""x.com twitter.com t.co linkedin.com facebook.com instagram.com youtube.com youtu.be tiktok.com medium.com substack.com crunchbase.com pitchbook.com
angel.co wellfound.com techcrunch.com businesswire.com prnewswire.com globenewswire.com finance.yahoo.com yahoo.com wikipedia.org google.com goo.gl bit.ly apple.com flic.kr
linktr.ee github.com github.io notion.site notion.so wixsite.com squarespace.com webflow.io wordpress.com weebly.com vercel.app netlify.app herokuapp.com framer.website
framer.ai carrd.co about.me forbes.com bloomberg.com reuters.com wsj.com nytimes.com venturebeat.com axios.com cnbc.com vimeo.com discord.gg discord.com t.me telegram.org
producthunt.com ycombinator.com kickstarter.com amazon.com etsy.com shopify.com myshopify.com typeform.com airtable.com docs.google.com web.archive.org archive.org wild.plus
finder.com geekwire.com eu-startups.com tech.eu fortune.com businessinsider.com theverge.com wired.com prweb.com marketwatch.com nasdaq.com nyse.com tracxn.com
steampowered.com play.google.com opensea.io hugedomains.com atom.com godaddy.com dan.com afternic.com sedo.com""".split())
# platforms that are also portfolio companies in their own right
PLATFORM_OWNERS = {"x.com": {"twitter", "x"}, "twitter.com": {"twitter"}, "facebook.com": {"facebook"}, "linkedin.com": {"linkedin"}, "google.com": {"google"}, "apple.com": {"apple"},
                   "instagram.com": {"instagram"}, "medium.com": {"medium"}, "substack.com": {"substack"}, "crunchbase.com": {"crunchbase"}, "pitchbook.com": {"pitchbook"}, "github.com": {"github"},
                   "producthunt.com": {"producthunt"}, "kickstarter.com": {"kickstarter"}, "amazon.com": {"amazon"}, "etsy.com": {"etsy"}, "shopify.com": {"shopify"}, "typeform.com": {"typeform"},
                   "airtable.com": {"airtable"}, "opensea.io": {"opensea"}, "webflow.io": {"webflow"}, "squarespace.com": {"squarespace"}, "weebly.com": {"weebly"}, "angel.co": {"angellist"},
                   "wellfound.com": {"wellfound"}, "discord.com": {"discord"}, "carrd.co": {"carrd"}, "finder.com": {"finder"}, "youtube.com": {"youtube"}, "notion.so": {"notion"}, "tracxn.com": {"tracxn"},
                   "linktr.ee": {"linktree"}, "venturebeat.com": {"venturebeat"}, "yahoo.com": {"yahoo"}, "atom.com": {"atom"}, "dan.com": {"dan"}, "afternic.com": {"afternic"}, "ycombinator.com": set()}
VC_MERGE = {"vc_firm_0620": "vc_firm_0651", "vc_firm_0157": "vc_firm_0158", "vc_firm_0449": "vc_firm_0209", "vc_firm_0063": "vc_firm_0062"}  # same site, same portfolio
VC_MERGE_NAMES = {"B Capital Group": "B Capital"}

LEGAL = re.compile(r"[\s,]+(?:inc|incorporated|llc|l\.?l\.?c|ltd|limited|corp|corporation|co|company|plc|gmbh|ag|s\.?a\.?s?|s\.?a\.?p\.?i\.? de c\.?v|s\.? de r\.?l\.? de c\.?v|s\.?r\.?l|s\.?l|b\.?v|n\.?v|a/?b|a/?s|aps|oy|pte|pty|pbc|pvt|"
                   r"private limited|ltda|l\.?p|lp|sdn\.? bhd|a\.?ş|san\. tic\. a\.ş|k\.?k)\.?$", re.I)
UNNAMED = re.compile(r"^(?:stealth\s+[-–—].*|\[?redacted\]?|\[?sin titulo\]?.*|acquired|[a-z ]+ company focused on .*|stealth(?: ?(?:mode|co|company|startup|bio))?\W*\d*|undisclosed.*|unidentified.*|unnamed.*|confidential.*|tbd|n/?a|coming soon|.*\(stealth(?: mode)?\)|new company|company)$", re.I)
JUNK = re.compile(r"^(?:www|home|portfolio|website|learn more|read more|visit (?:web)?site|view (?:web)?site|logo|untitled|image[-_ ]asset.*|.*funds? \d+ .*)$", re.I)
EXIT_WORD = re.compile(r"^(?:acquired|acq\.?|exit(?:ed)?|exited via (?:ipo|acquisition)|ipo|public|merged)$", re.I)
TICKER = re.compile(r"\b(?:nasdaq|nyse(?: american)?|nys|nas|amex|lse|tsx|asx|otc)\s*:?\s*([A-Z][A-Z.\-]{0,5})\b", re.I)


def squash(s):
    s = unicodedata.normalize("NFKD", s.lower())
    return re.sub(r"[\W_]+", "", "".join(c for c in s if not unicodedata.combining(c)))


@functools.lru_cache(None)
def core(name):
    n = name.strip()
    for _ in range(3):
        shorter = LEGAL.sub("", n)
        if shorter == n or not squash(shorter):
            break
        n = shorter
    n = re.sub(r"^the\s+(?=\S)", "", n, flags=re.I)
    return squash(n) or n.strip().lower()


@functools.lru_cache(None)
def domain(url):
    """Registrable domain. None for missing, malformed and bare-IP addresses."""
    if not url:
        return None
    try:
        h = (urlparse(url.strip() if "//" in url else "//" + url.strip()).hostname or "").strip(".")
    except ValueError:
        return None
    e = extract(h)
    return f"{e.domain}.{e.suffix}".lower() if e.domain and e.suffix else None


def label(dom):
    return squash(dom.split(".")[0])


@functools.lru_cache(None)
def related(a, b):
    """Two squashed names that plausibly name the same thing on the same domain."""
    if not a or not b:
        return False
    short, long = sorted((a, b), key=len)
    return a == b or (len(short) >= 3 and (long.startswith(short) or (len(short) >= 5 and short in long))) or SequenceMatcher(None, a, b).ratio() >= 0.82


@functools.lru_cache(None)
def owns(name_core, dom):
    """Does this name belong on this domain? Allows getfoo.com, foohq.com, and br.iq for Briq."""
    lab, full = label(dom), squash(dom)
    stripped = re.sub(r"^(?:get|try|use|join|go|my|with|the|hello|hey|we|meet)(?=\w{3})|(?:hq|app|inc|labs?|io|ai|co|health|bio|tech|tx|games|energy)$", "", lab)
    if name_core in (lab, full, stripped) or related(name_core, lab) or related(name_core, stripped) or (len(full) <= 5 and related(name_core, full)):
        return True
    return len(lab) >= 3 and len(name_core) >= 3 and (lab in name_core or (len(name_core) >= 4 and name_core in full))


# ---------- reading one record ----------
INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u2028-\u202e\u2060\ufeff\ufffd]")


def clean(text):
    """Undo doubled escapes from the scrape and drop characters nobody can see."""
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), text or "")
    return INVISIBLE.sub("", html.unescape(html.unescape(text))).replace("\u00a0", " ")


def parse_name(raw):
    """Split 'Groq - Acquired by Nvidia' or 'Layup (fka Sweeps)' into a name, aliases and status notes."""
    n = clean(raw)
    n = re.sub(r"\s+(?:stacked |social |primary |full |horizontal )*logo\b.*$", "", n, flags=re.I)  # image file names used as names
    n = re.split(r"\s\|\s", n)[0]  # 'planqc | Neutral-Atom Quantum Computers'
    n = re.sub(r"\.(?:png|jpe?g|svg|webp)$", "", n, flags=re.I) if re.search(r"\.(?:png|jpe?g|svg|webp)$", n, re.I) else n
    n = re.sub(r"(?:[-_ ](?:logo|color|vertical|horizontal|fc|sq|white|black|png))+$", "", n, flags=re.I) if n != html.unescape(raw) else n
    n = re.sub(r"[™®†‡]|(?<=\w)\*+", "", n)
    if "_" in n:
        n = re.sub(r"_+", " ", n)
    n = re.sub(r"\s+", " ", n).strip()
    aliases, notes = [], []

    def note(text):
        text = text.strip(" .")
        m = re.match(r"(?:formerly(?: known as)?|f/?k/?a\.?|d/?b/?a\.?|a/?k/?a\.?|now(?: known as)?|previously)\s*:?\s+(.+)", text, re.I)
        if m:
            aliases.append(m[1])
        elif EXIT_WORD.match(text) or re.match(r"(?:acquired|acq\.?:?|exited|exit|ipo|merged|sold)\b", text, re.I) or TICKER.search(text):
            notes.append(text)
        elif not re.match(r"(?:yc|legacy|stealth)\b", text, re.I):
            notes.append("?" + text)  # could be an acquirer, a ticker or an old name

    m = re.match(r"(.+?)\s+<?(?:fka|f/k/a|a/k/a|aka)\s+([^>]+)>?$", n, re.I)
    if m:
        n = m[1]
        aliases.append(m[2])
    for _ in range(3):
        m = re.match(r"(.+?)\s*[(\[]\s*((?:[^()\[\]]|\([^()]*\))+?)\s*[)\]]\.?$", n)
        if not m:
            break
        n = m[1].strip()
        note(m[2])
    n = re.sub(r"\s+(?=(?:acq\.|acquired) by\s)", " - ", n, flags=re.I) if not re.search(r"[-–—|]\s+acq", n, re.I) else n
    m = re.match(r"(.+?)\s+[-–—|]+\s+((?:acquired|acq\b|exited|exit\b|ipo\b|merged|sold to).*)$", n, re.I)
    if m:
        n = m[1].strip()
        notes.append(m[2])
    return n.strip(" -–—|,") or raw.strip(), aliases, notes


YEAR = re.compile(r"\b(19[89]\d|20[0-2]\d)\b")


def years(value):
    found = [int(y) for y in YEAR.findall(value or "")]
    return [y for y in found if 1980 <= y <= 2026]


def trim_org(s):
    s = re.split(r"\s+(?:in|for|on|and|to|after|during|at|as|with|from|following|which|who|where|through|via|a|an|is|our|the)\s+(?=\S)|[.;,()\[\]|\n–—]|\s-\s", s.strip(), maxsplit=1)[0]
    s = re.sub(r"\s+(?:in|for|on|and|to|for an?)$", "", s.strip())
    s = re.sub(r"^the\s+", "", s, flags=re.I)
    # the scrape often glues the next sentence on: 'UiPathSimplifies cloud application integrations'
    s = re.split(r"(?<=[a-z])(?=(?:[A-Z][a-z\u2019'-]+\s+(?:[A-Z][a-z]+\s+)?|An?\s+)[a-z]{2,})|(?<=[A-Z]{2})(?=(?:Provider|Developer|Provides|Operator|Trading|An?\s))", s)[0].strip()
    if len(re.findall(r"(?:^|\s)[a-z]{5,}", s)) >= 2:
        return None
    return s if 1 < len(s) <= 60 and (s[0].isupper() or s[0].isdigit() or any(c.isupper() for c in s.split()[0])) else None


def text_signals(name, desc, date_text, notes):
    """(status, acquirer, evidence) from what the VC itself wrote. Only statements about this company count."""
    out = []
    for text in notes:
        if text.startswith("?"):
            continue
        m = re.search(r"(?:acquired by|acq(?:\.|uired)?(?: by|:)|sold to|merged (?:with|into))\s+(.+)", text, re.I)
        if m:
            out.append(("acquired", trim_org(m[1].split("- Acquired")[0]), text))
        elif re.match(r"acq|merged|sold", text, re.I):
            out.append(("acquired", None, text))
        elif (m := re.match(r"(.{3,60}?)\s*\((?:nyse|nasdaq)\s*:", text, re.I)) and not related(core(m[1]), core(name)):
            out.append(("acquired", trim_org(m[1]), text))  # the ticker is the buyer's
        elif re.search(r"\bipo\b|public", text, re.I) or TICKER.search(text):
            out.append(("public", None, text))
        elif re.match(r"exit", text, re.I):
            out.append(("exited", None, text))
    text = re.sub(r"\s+", " ", html.unescape(desc or "")).strip()
    me = re.escape(name)
    subject = rf"(?:{me}|the company|it)(?: \([^)]*\))?"
    clauses = [
        ("acquired", r"^\W*(?:exit(?:ed)?[:,. ]+)?acq(?:uired|\.|:)?(?: in \w+ ?\d*)?(?: by:?|:)\s+(?P<by>.+)"),
        ("acquired", r"[(;\[]\s*(?:successfully )?acq(?:uired|\.|:)?(?: in \d{4})?(?: by:?|:)\s+(?P<by>[^)\];]+)"),
        ("acquired", r"[.!]\s*Acquired by (?P<by>.+)"),
        ("acquired", rf"\b{subject} (?:was|has been|got|is being) (?:successfully )?acquired(?: in (?:\w+ )?\d{{4}})?(?: by (?P<by>.+))?"),
        ("acquired", rf"\b{subject} (?:was )?(?:merged with|merged into|sold to) (?P<by>.+)"),
        ("acquired", r"^\W*acquired(?:\W*$|[;./|]|\s+in\s+\d{4})|[;(/|]\s*acquired\W*$|[;.(]\s*acquired (?:in )?\d{4}"),
        ("shut_down", r"^killed in action\W*$|^(?:shut ?down|closed|defunct|inactive|out of business|ceased operations)\W*$"),
        ("shut_down", rf"\b{subject} (?:has |have )?(?:since )?(?:ceased operations|shut down|closed down|went out of business|filed for bankruptcy|went bankrupt|wound down)"),
        ("shut_down", r"has since ceased operations"),
        ("public", r"^\W*(?:ipo\b|went public|exited via ipo)|[;(]\s*(?:exited via |exited, )?ipo\b|\bipo'?d\)"),
        ("public", rf"\b{subject} (?:went public|completed (?:its|an|a) (?:ipo|initial public offering|public listing)|is (?:now )?(?:a )?publicly[- ](?:traded|listed))"),
        ("public", rf"^\W*(?:{me})?\W*\(?(?:nasdaq|nyse)\s*:\s*[a-z]{1,5}"),
        ("exited", r"^\W*exited\b|[;(\[]\s*exited\b"),
    ]
    for status, pattern in clauses:
        m = re.search(pattern, text, re.I)
        if m:
            by = trim_org(m.groupdict().get("by") or "") if "by" in m.groupdict() else None
            if by and squash(by) == squash(name):
                continue
            out.append((status, by, text[max(0, m.start() - 20):m.end()][:200].strip()))
    m = re.match(r"acquired(?: by (.+))?", date_text or "", re.I)
    if m:
        out.append(("acquired", trim_org(m[1] or "") if m[1] else None, date_text))
    return out


# ---------- outside sources ----------
def load_bindings(name):
    return [{k: v["value"] for k, v in b.items()} for b in json.loads((RAW / name).read_text(), strict=False)["results"]["bindings"]]


def outside_sources():
    yc, wd, public, sites = C.defaultdict(list), C.defaultdict(list), {}, {}
    for y in json.loads((RAW / "yc.json").read_text()):
        names = {core(n) for n in [y["name"], *y["former_names"]]}
        rec = dict(status=y["status"], names=names, name=y["name"], url=y["url"])
        if domain(y["website"]):
            yc[domain(y["website"])].append(rec)
        for n in names:
            yc["name:" + n].append(rec)
    for file, status in (("wd_dissolved.json", "shut_down"), ("wd_parent.json", "acquired"), ("wd_listed.json", "public")):
        for b in load_bindings(file):
            dom = domain(b["site"])
            if dom and b.get("cLabel") and not (status == "public" and b.get("end")):
                wd[dom].append(dict(status=status, name=b["cLabel"], parent=b.get("pLabel"), when=b.get("d", "")[:4], exchange=b.get("exLabel"), url=b["c"]))
    db = sqlite3.connect(f"file:{ROOT / 'data/companies.db'}?mode=ro", uri=True)
    former = C.defaultdict(set)
    for cid, old in db.execute("SELECT company_id, former_name FROM company_former_names"):
        former[cid].add(core(old))
    for cid, name, sec_name, ticker, exchange, web, tier in db.execute(
            "SELECT company_id,name,sec_name,primary_ticker,primary_exchange,website,listing_tier FROM companies WHERE listing_tier<>'exchange_non_common_only' AND sec_reporting_status<>'deregistered' AND company_type IN ('Operating company','REIT')"):
        rec = dict(id=cid, name=name, ticker=ticker, exchange=exchange, tier=tier, former=former[cid])
        dom = domain(web)
        if dom and dom not in PLATFORMS | {"apple.com"} or dom in PLATFORM_OWNERS:
            public.setdefault(dom, rec)
        public["ticker:" + ticker.upper()] = rec
        rec["has_site"] = bool(dom)
        for n in {core(name), core(sec_name or name), core(re.sub(r"[ ,]+(?:holdings?|group)\b.*$", "", name, flags=re.I))}:
            public.setdefault("name:" + n, rec)
        public.setdefault("short:" + core(re.sub(r"[ ,]+(?:holdings?|group|health|technologies|global|markets|international|systems|therapeutics|pharmaceuticals)\b.*$", "", name, flags=re.I)), rec)
    failures = C.Counter()
    with open(RAW / "sites.jsonl") as f:
        for line in f:
            try:
                s = json.loads(line)
            except ValueError:
                continue  # last line of a run still in progress
            failures[s["host"]] += "http" not in s
            if "http" in s or s["host"] not in sites:
                sites[s["host"]] = s
    for h, s in list(sites.items()):
        if "http" not in s:
            other = sites.get(h.removeprefix("www.") if h.startswith("www.") else "www." + h, {})
            if "http" in other:
                sites[h] = {**other, "host": h}
            s["confirmed"] = failures[h] >= 3  # failed lookups can be our own connection, so it must fail on every pass
    return yc, wd, public, sites


# ---------- entity resolution ----------
class Groups:
    def __init__(self):
        self.parent = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def join(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.parent[max(a, b)] = min(a, b)


WORD = re.compile(r"[a-z]{3,}")


def similar_text(a, b, idf):
    """Cosine similarity of two descriptions, with common words weighted down."""
    a, b = set(WORD.findall(a.lower())), set(WORD.findall(b.lower()))
    if min(len(a), len(b)) < 4:
        return 0
    w = lambda s: math.sqrt(sum(idf[t] ** 2 for t in s)) or 1
    return sum(idf[t] ** 2 for t in a & b) / (w(a) * w(b))


def host_of(url):
    try:
        return (urlparse(url.strip() if "//" in url else "//" + url.strip()).hostname or "").lower().strip(".")
    except ValueError:
        return ""


def resolve(obs, public, sites, corporate, vc_domains):
    g = Groups()
    by_dom = C.defaultdict(list)
    for o in obs:
        if o["dom"]:
            by_dom[o["dom"]].append(o)
    # 1. within a domain: who owns it, and who merely links to it (usually bought by the owner)
    owner_names = C.defaultdict(set)
    for dom, rows in by_dom.items():
        cores = C.Counter(o["core"] for o in rows)
        if dom in vc_domains and dom not in PLATFORMS:
            owners = {c for c in cores if owns(c, dom) or cores[c] >= 3}  # e.g. coinbase.com, which is both a company and an investor
        elif dom in PLATFORMS:
            allowed = PLATFORM_OWNERS.get(dom, set())
            owners = {c for c in cores if c in allowed}
        else:
            owners = {c for c in cores if owns(c, dom) or (dom in public and (related(c, core(public[dom]["name"])) or c in public[dom]["former"]))}
            if not owners and not dom in corporate:
                if len(cores) == 1:
                    owners = set(cores)  # nothing else claims this domain
                else:
                    top, n = cores.most_common(1)[0]
                    owners = {c for c in cores if related(c, top)} if n > 1 or any(related(top, c) for c in cores if c != top) else set()
            grown = True
            while grown:  # pull in spelling variants and stated former names
                grown = False
                for o in rows:
                    linked = {o["core"], *o["alias_cores"]}
                    if o["core"] not in owners and (linked & owners or (dom not in corporate and any(related(o["core"], c) for c in owners))):
                        owners.add(o["core"])
                        grown = True
        for o in rows:
            if o["core"] in owners:
                o["node"] = "d:" + dom
                owner_names[dom] |= {o["core"], *o["alias_cores"]}
            else:
                if owners and dom not in corporate and dom not in PLATFORMS and dom not in vc_domains and LEGAL.search(o["name"]):
                    o["node"] = "d:" + dom  # a registered legal name on the trading brand's site is the same company
                    owner_names[dom].add(o["core"])
                    continue
                o["points_to"], o["node"] = dom, None
    g.join("d:twitter.com", "d:x.com")
    # 2. domains that redirect to each other under the same name
    for dom, rows in by_dom.items():
        if "d:" + dom not in {o["node"] for o in rows}:
            continue
        for o in rows:
            s = sites.get(host_of(o["url"]), {})
            final = domain(s.get("final"))
            if final and final != dom and final not in PLATFORMS and not s.get("parked"):
                o["final"] = final
                if any(related(a, b) for a in owner_names[dom] for b in owner_names.get(final, ())):
                    g.join("d:" + dom, "d:" + final)
    # 3. same exact name on different domains: join if the name is long and fits both domains, or the descriptions match
    docs = C.Counter(t for o in obs if o["desc"] for t in set(WORD.findall(o["desc"].lower())))
    total = len(obs)
    idf = C.defaultdict(lambda: math.log(total), {t: math.log(total / n) for t, n in docs.items()})
    named = C.defaultdict(lambda: C.defaultdict(list))
    for o in obs:
        if o["node"]:
            named[o["core"]][o["node"]].append(o)
    for name, nodes in named.items():
        keys = sorted(nodes)
        if 1 < len(keys) <= 12:
            for i, a in enumerate(keys):
                for b in keys[:i]:
                    distinctive = len(name) >= 10 and owns(name, a[2:]) and owns(name, b[2:])
                    if g.find(a) != g.find(b) and (distinctive or any(similar_text(x["desc"], y["desc"], idf) >= 0.3 for x in nodes[a] for y in nodes[b] if x["desc"] and y["desc"])):
                        g.join(a, b)
    # 4. records without a usable domain attach by exact name, if there is one clear candidate
    index = C.defaultdict(C.Counter)
    for o in obs:
        if o["node"]:
            for c in {o["core"], *o["alias_cores"]}:
                index[c][g.find(o["node"])] += 1
    for o in obs:
        if o["node"]:
            continue
        options = index.get(o["core"]) or next((index[c] for c in o["alias_cores"] if c in index), None)
        if options:
            ranked = options.most_common(2)
            if len(ranked) == 1 or (ranked[0][1] >= 3 and ranked[0][1] >= 4 * ranked[1][1]):
                o["node"], o["name_only"] = ranked[0][0], True
                continue
            if o["desc"]:
                best = max(((max((similar_text(o["desc"], x["desc"], idf) for x in named[o["core"]].get(k, []) if x["desc"]), default=0), k) for k in named[o["core"]]), default=(0, None))
                if best[0] >= 0.3:
                    o["node"] = best[1]
                    continue
            o["ambiguous"] = True
        o["node"], o["name_only"] = "n:" + o["core"], True
    groups = C.defaultdict(list)
    for o in obs:
        groups[g.find(o["node"])].append(o)
    return groups


# ---------- status ----------
RANK = {"high": 3, "medium": 2, "low": 1}
NOISE = re.compile(r"casino|\bbet(?:ting)?\b|\bslots?\b|togel|porn|\bgacor\b|judi|viagra|bongda|bóng đá|xoilac|1xbet|mostbet|poker online|lottery", re.I)


def site_signals(g, sites, known):
    """What the company's own website shows today."""
    out = []
    names = {n for o in g["rows"] for n in (o["core"], *o["alias_cores"])}
    checked = {}
    for o in g["rows"]:
        if o["node"].startswith("d:") and not o.get("points_to") and o["url"] and o["dom"] not in PLATFORMS:
            s = sites.get(host_of(o["url"]))
            if s:
                checked[s["host"]] = s
    gambling = any(NOISE.search(o["desc"]) or NOISE.search(o["name"]) or re.search(r"gambl|wager|sportsbook|fantasy sport|gaming", o["desc"], re.I) for o in g["rows"])
    alive, lapsed = False, []
    for h, s in checked.items():
        title = s.get("title") or ""
        for text in s.get("signals") or []:
            low = text.lower()
            if not any(len(n) >= 3 and squash(low).startswith(n) for n in names) and not (re.match(r"\W*(?:we|we've|the company|our (?:team|service))\b", low) and any(owns(n, domain(h)) for n in names)):
                continue  # news about someone else on the page
            verb = re.search(r"\b(?:is|was|has|have|are|joins|no longer|we've)\b", text, re.I)
            lead = text[:verb.start()] if verb else text
            if re.search(r"[\u2019']s?\s", lead) or len(lead) > 60:
                continue  # 'Foo's film was acquired by ...' is not about Foo
            m = re.search(r"(?:acquired by|now (?:a )?part of|now owned by)\s+(.+)", text, re.I)
            if m:
                by = trim_org(m[1])
                if by and core(by) not in names:
                    out.append(("acquired", "high", "company_website", by, f"{h}: {text}"))
            elif re.search(r"(?:has|have|is|are|we're) (?:now |officially |permanently )?(?:shut(?:ting)?(?: down)?|winding down|wound down|ceas\w+ operations|sunset\w*)\b|no longer (?:in business|operating|in operation)|ceased operations|out of business", low):
                out.append(("shut_down", "high", "company_website", None, f"{h}: {text}"))
            elif re.search(r"\b(?:joins|has joined|have joined)\s+[A-Z]", text) and any(squash(text).startswith(n) for n in names if len(n) >= 3):
                out.append(("acquired", "medium", "company_website", trim_org(re.split(r"joins|joined", text, maxsplit=1)[1]), f"{h}: {text}"))
        final = domain(s.get("final"))
        if s.get("parked") or (not gambling and NOISE.search(f"{title} {(final or '').replace('.', ' ')}")) or (final in PLATFORMS and final not in (domain(h),) and final in {"hugedomains.com", "atom.com", "godaddy.com", "dan.com", "afternic.com", "sedo.com"}):
            lapsed.append(("inactive", "medium", "domain_lapsed", None, f"{h} is parked, for sale or reused ({title[:60] or 'no title'})"))
        elif s.get("error") in ("dns_not_found", "ClientConnectorDNSError") and "http" not in s and s.get("confirmed"):
            if h.removeprefix("www.") == domain(h):  # a missing subdomain proves nothing
                lapsed.append(("inactive", "medium", "domain_lapsed", None, f"{h} no longer resolves"))
        elif final and final != domain(h) and final not in PLATFORMS and not any(owns(n, final) for n in names):
            buyer = known.get(final)
            if buyer and not any(related(core(buyer), n) for n in names):
                out.append(("acquired", "medium", "website_redirect", buyer, f"{h} redirects to {final}"))
            elif s.get("http") == 200:
                out.append(("acquired_or_renamed", "medium", "website_redirect", None, f"{h} redirects to {final}"))
        elif s.get("http") in (200, 202, 401, 403, 406, 409, 429, 451) and (s.get("http") != 200 or s.get("text_length", 0) >= 20 or title):
            alive = True
            if re.search(r"coming soon|under construction|account suspended|default web page|welcome to nginx|index of /", title, re.I):
                alive = False
    if not alive:
        out += lapsed
    if alive:
        out.append(("active", "medium", "website_up", None, "homepage loads under the company's own domain"))
    return out, checked


def decide(signals):
    """Strongest signal wins. 'active' only means nothing contradicts a working website or a directory listing."""
    order = {"us_public_companies": 0, "company_website": 1, "y_combinator": 2, "vc_website": 3, "wikidata": 4, "shared_url": 5, "website_redirect": 5, "domain_lapsed": 6, "website_up": 7}
    ends = [s for s in signals if s[0] != "active"]
    listed = [s for s in ends if s[2] == "us_public_companies"]
    if listed:
        return listed[0]
    active = [s for s in signals if s[0] == "active"]
    explicit = [s for s in ends if s[0] in ("acquired", "shut_down") and s[2] in ("company_website", "y_combinator", "vc_website")]
    pool = explicit or ends
    if not explicit and any(s[1] == "high" for s in active):
        pool = []  # Y Combinator says it is active; a moved website does not outweigh that
    if pool:
        # an IPO claim with no current listing usually means it was bought or delisted later
        return min(pool, key=lambda s: (s[0] == "exited", -RANK[s[1]], order[s[2]], s[3] is None))
    return min(active, key=lambda s: (-RANK[s[1]], order[s[2]])) if active else ("unknown", "", "", None, "")


def status_signals(g, yc, wd, public, sites, known, corporate, vc_domains):
    sig = []
    rows, dom = g["rows"], g["dom"]
    names = {n for o in rows for n in (o["core"], *o["alias_cores"])}
    domains = {o["dom"] for o in rows if o["dom"] and not o.get("points_to")} | ({dom} if dom else set())
    tickers = {m.upper() for o in rows for n in o["notes"] for m in TICKER.findall(n)}
    for d in sorted(domains):
        if d in public and (d not in PLATFORMS or names & PLATFORM_OWNERS.get(d, set())):
            p = public[d]
            same_name = any(related(core(p["name"]), n) for n in names) or bool(names & p["former"])
            if same_name or any(owns(n, d) for n in names):
                sig.append(("public", "high" if same_name else "medium", "us_public_companies", None, f"{p['exchange']}: {p['ticker']} ({p['name']})"))
                g["public_id"] = p["id"]
    claimed = any(s[0] == "public" for o in rows for s in o["signals"]) or any(w["status"] == "public" and any(related(core(w["name"]), n) for n in names) for d in domains for w in wd.get(d, []))
    if domains and "public_id" not in g:  # the public list has no website for this company, so the name needs backing
        for n in names:
            p = public.get("name:" + n) or public.get("short:" + n)
            if p and p["tier"] == "exchange" and claimed:
                sig.append(("public", "medium", "us_public_companies", None, f"{p['exchange']}: {p['ticker']} ({p['name']}), matched by name and a reported listing"))
                g["public_id"] = p["id"]
                break
    if not domains:
        for n in names:
            p = public.get("name:" + n)
            if p and p["tier"] == "exchange" and (len(n) >= 9 or p["ticker"] in tickers or claimed and len(n) >= 5):
                sig.append(("public", "medium", "us_public_companies", None, f"{p['exchange']}: {p['ticker']} ({p['name']}), matched by name"))
                g["public_id"] = p["id"]
                break
    for t in tickers:
        p = public.get("ticker:" + t)
        if p and any(related(core(p["name"]), n) for n in names) and "public_id" not in g:
            sig.append(("public", "high", "us_public_companies", None, f"{p['exchange']}: {p['ticker']} ({p['name']})"))
            g["public_id"] = p["id"]
    hits = [y for d in domains for y in yc.get(d, []) if names & y["names"] or any(related(a, b) for a in names for b in y["names"])]
    level = "high"
    if not hits and not domains:
        hits = [y for n in names if len(n) >= 6 for y in yc.get("name:" + n, [])]
        level = "low"
        hits = hits if len({y["url"] for y in hits}) == 1 else []
    for y in hits[:1]:
        status = {"Active": "active", "Inactive": "shut_down", "Acquired": "acquired", "Public": "public"}[y["status"]]
        sig.append((status, level, "y_combinator", None, f"{y['status']} on {y['url']}"))
    for o in rows:
        for status, by, text in o["signals"]:
            if by and core(by) in names:
                by = None
            sig.append((status, "high" if status != "exited" else "medium", "vc_website", by, f"{o['vc_name']}: {text}"))
    for d in sorted(domains):
        for w in wd.get(d, []):
            if any(related(core(w["name"]), n) for n in names):
                if w["status"] == "acquired" and (not w["parent"] or any(related(core(w["parent"]), n) for n in names) or re.search(r"holding|alphabet|group$", w["parent"], re.I) and related(core(w["parent"]), core(w["name"]))):
                    continue
                detail = {"shut_down": f"dissolved {w['when']}", "acquired": f"owned by {w['parent']}", "public": f"listed on {w['exchange']}"}[w["status"]]
                status = {"shut_down": "exited"}.get(w["status"], w["status"])  # 'dissolved' there usually means absorbed by a buyer
                if status == "public":
                    if not w["exchange"] or re.search(r"binance|coin|kraken|crypto|bitfinex|uniswap", w["exchange"], re.I):
                        continue
                    status = "formerly_public" if re.search(r"nasdaq|new york stock|nyse", w["exchange"], re.I) else "public_abroad"
                sig.append((status, "medium", "wikidata", w["parent"], f"{detail} ({w['url']})"))
    for o in rows:
        d = o.get("points_to")
        if d and d not in PLATFORMS and d not in vc_domains and d not in domains and known.get(d):
            if d in public and names & public[d]["former"]:
                continue
            big = d in corporate
            sig.append(("acquired" if big else "acquired_or_renamed", "medium" if big else "low", "shared_url", known[d], f"{o['vc_name']} links this company to {d}"))
    site, _ = site_signals(g, sites, known)
    if any(s[0] == "active" for s in site):
        sig = [s for s in sig if not (s[0] == "exited" and s[2] == "wikidata")]
    return sig + site


# ---------- build ----------
LISTED = {"public", "public_abroad"}


def best_name(rows):
    """Most used spelling, avoiding shouting, bare domains and legal suffixes where a cleaner one exists."""
    names = C.Counter(o["name"] for o in rows)

    def score(n):
        ugly = (n.isupper() and len(squash(n)) > 5) + (n.islower() and len(n) > 3) + bool(re.search(r"\.(?:com|net|org|co)$", n, re.I)) + bool(LEGAL.search(n))
        return names[n] - 2.5 * ugly, names[n], n
    return max(names, key=score)


def main():
    data = json.loads((ROOT / "crunchmini_all_data.json").read_text())
    yc, wd, public, sites = outside_sources()
    fix = lambda s: s.replace("√©", "é") if s else s
    vcs = {v["venture_capital_firm_id"]: {**v, "name": fix(v["name"])} for v in data["vc_firms"]}
    merge = dict(VC_MERGE)
    by_name = {v["name"]: k for k, v in vcs.items()}
    merge.update({by_name[a]: by_name[b] for a, b in VC_MERGE_NAMES.items()})

    obs, excluded = [], []
    for r in data["portfolio_records"]:
        vc = merge.get(r["venture_capital_firm_id"], r["venture_capital_firm_id"])
        dom = domain(r["company_website_url"])
        raw = r["company_name"].strip()
        name, aliases, notes = parse_name(raw)
        if JUNK.match(name) and name.lower() != "home":
            if dom and dom not in PLATFORMS and name.lower() == "www":  # the scraper read the link text; the domain still identifies the company
                name = re.sub(r"^(?:get|try|join)(?=\w{4})|(?<=\w{3})hq$", "", dom.split(".")[0]).title()
            else:
                excluded.append(dict(reason="not_a_company_name", vc=vcs[vc]["name"], **{k: r[k] for k in ("portfolio_record_id", "company_name", "description", "company_website_url")}))
                continue
        elif UNNAMED.match(raw) or UNNAMED.match(name):
            excluded.append(dict(reason="company_not_named", vc=vcs[vc]["name"], **{k: r[k] for k in ("portfolio_record_id", "company_name", "description", "company_website_url")}))
            continue
        desc = re.sub(r"\s+", " ", clean(r["description"]).split('","')[0]).strip()  # some rows carry a tail of page code
        desc = "" if desc.lower() in ("none", "team", "n/a", "null") else desc
        m = re.search(r"\((?:formerly(?: known as)?|f/?k/?a\.?)\s+([^)]{2,40})\)", desc[:160], re.I)
        if m:
            aliases.append(m[1])
        obs.append(dict(id=r["portfolio_record_id"], vc=vc, vc_name=vcs[vc]["name"], raw=raw, name=name, core=core(name), aliases=aliases,
                        alias_cores=tuple(sorted({core(a) for a in aliases if len(core(a)) >= 3} - {core(name)})), notes=notes, dom=dom, url=r["company_website_url"], desc=desc,
                        years=years(r["investment_date"]), node=None, signals=text_signals(name, desc, r["investment_date"], notes)))
    vc_domains = {domain(v["website_url"]) for v in vcs.values()} - {None}
    pointing = C.defaultdict(set)
    for o in obs:
        if o["dom"] and not owns(o["core"], o["dom"]):
            pointing[o["dom"]].add(o["core"])
    corporate = {d for d in public if ":" not in d} | {d for d, rows in wd.items() if any(w["status"] == "public" for w in rows)} | {d for d, n in pointing.items() if len(n) >= 3}
    corporate -= PLATFORMS | vc_domains
    groups = resolve(obs, public, sites, corporate, vc_domains)

    # who owns each domain, so links and redirects to it can name the buyer
    known = {}
    for k, rows in groups.items():
        for o in rows:
            if o["dom"] and not o.get("points_to"):
                known.setdefault(o["dom"], best_name([x for x in rows if x["dom"] == o["dom"]]))
    known.update({d: p["name"] for d, p in public.items() if ":" not in d})
    for d, rows in wd.items():
        if any(w["status"] == "public" for w in rows):
            known.setdefault(d, rows[0]["name"])

    review = {r["company_id"]: r["public_company_id"] for r in csv.DictReader(open(Path(__file__).with_name("public_matches_reviewed.csv")))}
    funds = {r["company_id"] for r in csv.DictReader(open(Path(__file__).with_name("investment_funds_reviewed.csv")))}
    by_id = {p["id"]: p for p in public.values()}
    companies, investments, evidence, used = [], [], [], {}
    for k, rows in groups.items():
        doms = C.Counter(o["dom"] for o in rows if o["dom"] and not o.get("points_to"))
        dom = max(doms, key=lambda d: (any(o.get("final") == d for o in rows), doms[d], d)) if doms else None
        g = dict(rows=rows, dom=dom)
        signals = status_signals(g, yc, wd, public, sites, known, corporate, vc_domains)
        base = "vcco_" + hashlib.sha256((dom or k).encode()).hexdigest()[:12]
        if review.get(base) == "none":  # checked by hand: only shares a name with the listed company
            signals = [s for s in signals if s[2] != "us_public_companies"]
            g.pop("public_id", None)
        elif base in review:
            p = by_id.get(review[base])
            g["public_id"] = review[base]
            signals.append(("public", "high", "us_public_companies", None, f"{p['exchange']}: {p['ticker']} ({p['name']}), checked by hand" if p else "checked by hand"))
        status, conf, source, by, why = decide(signals)
        if status == "public" and source != "us_public_companies":
            # the VC or Y Combinator says it went public, but it is not on a US exchange today
            status, conf = ("formerly_public" if re.search(r"nasdaq|nyse", why, re.I) else "public_unverified"), "medium" if re.search(r"nasdaq|nyse", why, re.I) else "low"
        name = best_name(rows)
        if not by and status in ("acquired", "acquired_or_renamed"):
            by = next((s[3] for s in signals if s[0] == "acquired" and s[3]), None)
        if by and core(by) in {n for o in rows for n in (o["core"], *o["alias_cores"])} | {core(name)}:
            by = None
        kinds = {s[0] for s in signals}
        firms = sorted({o["vc"] for o in rows}, key=lambda v: vcs[v]["name"].lower())
        ys = [y for o in rows for y in o["years"]]
        if base in used:
            raise RuntimeError(f"id collision: {k} and {used[base]}")
        used[base] = k
        variants = sorted({o["name"] for o in rows} | {a for o in rows for a in o["aliases"]}, key=str.lower)
        descs = C.Counter(o["desc"] for o in rows if o["desc"])
        desc = max(descs, key=lambda d: (40 <= len(d) <= 400, descs[d], -abs(len(d) - 180))) if descs else None
        companies.append(dict(
            company_id=base, name=name, website=f"https://{dom}/" if dom else None, status=status, status_confidence=conf or None, status_source=source or None, acquirer=by if status.startswith("acquired") else None,
            status_evidence=why[:300] or None, vc_count=len(firms), vc_firms=" | ".join(vcs[v]["name"] for v in firms), description=desc,
            first_investment_year=min(ys) if ys else None, latest_investment_year=max(ys) if ys else None, other_names=" | ".join(v for v in variants if v != name) or None,
            match_basis="domain" if dom else "name", possible_duplicate=int(any(o.get("ambiguous") for o in rows)), signals_conflict=int(len(kinds - {"active", "exited", "inactive", "acquired_or_renamed", "formerly_public", "public_unverified"}) > 1 or any(s[0] == "active" and s[1] == "high" for s in signals) and status != "active"), source_records=len(rows),
            public_company_id=g.get("public_id")))
        seen = C.defaultdict(list)
        for o in rows:
            seen[o["vc"]].append(o)
        for v, os in seen.items():
            y = [y for o in os for y in o["years"]]
            investments.append(dict(company_id=base, vc_firm_id=v, vc_firm=vcs[v]["name"], investment_years=" | ".join(map(str, sorted(set(y)))) or None, matched_by_name_only=int(all(o.get("name_only") for o in os)),
                                    source_record_ids=" | ".join(o["id"] for o in os)))
        for s in dict.fromkeys(signals):
            evidence.append(dict(company_id=base, name=name, status=s[0], confidence=s[1], source=s[2], acquirer=s[3], evidence=s[4][:400]))
    # names shared by several companies that could not be told apart or joined
    shared = C.Counter(core(c["name"]) for c in companies)
    for c in companies:
        c["possible_duplicate"] = int(c["possible_duplicate"] or (shared[core(c["name"])] > 1 and c["match_basis"] == "name"))
    companies.sort(key=lambda c: (-c["vc_count"], c["name"].lower(), c["company_id"]))
    counts = C.Counter(i["vc_firm_id"] for i in investments)
    firms = [dict(vc_firm_id=k, name=v["name"], website=v["website_url"], companies=counts.get(k, 0), merged_ids=" | ".join(a for a, b in merge.items() if b == k) or None, description=v["description"]) for k, v in vcs.items() if k not in merge]
    OUT.mkdir(parents=True, exist_ok=True)
    for c in companies:
        c["_fund"] = c["company_id"] in funds and c["status"] not in LISTED
    for stale in sorted((set(review) | funds) - set(used)):
        print("reviewed id no longer exists:", stale)
    private = [{k: v for k, v in c.items() if k not in ("public_company_id", "_fund")} for c in companies if c["status"] not in LISTED and not c["_fund"]]
    fund_rows = [{k: v for k, v in c.items() if k not in ("public_company_id", "_fund")} for c in companies if c["_fund"]]
    for c in companies:
        del c["_fund"]
    tables = dict(private_companies=private, portfolio_funds=fund_rows, now_public=[c for c in companies if c["status"] in LISTED], investments=investments, vc_firms=firms, status_evidence=evidence, excluded_records=excluded)
    for t, rows in tables.items():
        with open(OUT / f"{t}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, rows[0].keys(), lineterminator="\n")
            w.writeheader()
            w.writerows({k: re.sub(r"[\x00-\x1f\s]+", " ", INVISIBLE.sub("", v)).strip() if isinstance(v, str) else v for k, v in r.items()} for r in rows)
    # nothing may be lost between input and output
    assert sum(c["source_records"] for c in companies) + len(excluded) == len(data["portfolio_records"])
    assert len({c["company_id"] for c in companies}) == len(companies)
    print({t: len(r) for t, r in tables.items()}, "sites checked:", len(sites))


if __name__ == "__main__":
    main()
