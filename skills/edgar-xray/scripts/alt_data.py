"""Zero-key, entity-disambiguated public Alternative Data connectors (US equities)."""

from __future__ import annotations

from datetime import date, timedelta
import hashlib
import io
import json
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from edgar_client import (
    DEFAULT_CACHE_DIR,
    _http_get_bytes,
    fetch_live_risk_free_rate,
    get_sec_user_agent,
)


AMBIGUOUS_SINGLE_WORDS = {
    "apple",
    "block",
    "target",
    "visa",
    "meta",
    "square",
    "next",
    "unity",
    "snap",
    "match",
    "box",
    "toast",
    "affirm",
    "oracle",
    "ford",
    "shell",
    "zoom",
    "delta",
    "united",
    "southern",
    "dominion",
    "progressive",
    "travelers",
    "discover",
    "ally",
    "gap",
    "coach",
    "pool",
    "shift",
    "compass",
    "flex",
    "chase",
    "prime",
}

_CORPORATE_SUFFIX_RE = re.compile(
    r"(?:,\s*|\s+)(?:"
    r"INC(?:ORPORATED)?|CORP(?:ORATION)?|CO(?:MPANY)?|LTD|LIMITED|"
    r"PLC|HOLDINGS?|GROUP|N\.?V\.?|S\.?A\.?|L\.?P\.?|LLC|CLASS\s+[A-Z]"
    r")\.?\s*$",
    re.IGNORECASE,
)


def normalize_company_name(legal_name: str) -> str:
    """Strip SEC legal suffixes (/DE/, Inc., Corp., PLC) to obtain a clean brand/entity query string."""
    s = (legal_name or "").strip()
    s = re.sub(r"/[A-Z]{2,4}/?", " ", s)
    s = re.sub(r"\s*&\s*CO\.?$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"[,.;]+$", "", s).strip()
    for _ in range(4):
        nxt = _CORPORATE_SUFFIX_RE.sub("", s).strip(" ,.-")
        if nxt == s:
            break
        s = nxt
    s = re.sub(r"\s+", " ", s).strip()
    if s.isupper():
        tokens = []
        for tok in s.split():
            if len(tok) <= 3 and tok.isalpha() and tok not in {"THE", "AND", "FOR"}:
                tokens.append(tok)
            else:
                tokens.append(tok.capitalize())
        s = " ".join(tokens)
    return s


def is_ambiguous_query(name: str) -> bool:
    """Return True if a brand string is too short or a single common English noun prone to search noise."""
    cleaned = re.sub(r"[^a-z0-9\s]", "", (name or "").lower()).strip()
    if len(cleaned) < 3:
        return True
    parts = cleaned.split()
    return len(parts) == 1 and parts[0] in AMBIGUOUS_SINGLE_WORDS


def _alt_http_json(
    url: str,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
    ttl_seconds: int = 86400,
    use_cache: bool = True,
    timeout: int = 12,
) -> dict:
    """Fetch JSON from a public API with 24h TTL caching and POST-payload cache key disambiguation."""
    cache_file: Path | None = None
    if use_cache and cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        payload_sig = data.decode("utf-8", errors="ignore") if data else ""
        key_raw = f"{url}|{payload_sig}"
        digest = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:24]
        cache_file = cache_dir / f"alt_{digest}.cache"
        if cache_file.exists() and (time.time() - cache_file.stat().st_mtime) <= ttl_seconds:
            return json.loads(cache_file.read_bytes().decode("utf-8"))

    hdr = {"User-Agent": "EdgarXRay/4.0 (https://github.com/aw3703/edgar-xray)"}
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdr)
    raw: bytes | None = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            break
        except urllib.error.HTTPError as exc:
            if exc.code in {429, 500, 502, 503, 504} and attempt == 0:
                time.sleep(0.6)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == 0:
                time.sleep(0.6)
                continue
            raise
    if raw is None:
        raise RuntimeError(f"Empty response from {url}")

    if use_cache and cache_file is not None:
        try:
            cache_file.write_bytes(raw)
        except OSError:
            pass

    return json.loads(raw.decode("utf-8"))


def summarize_sec_alt_data(sec_events: dict, cik10: str = "") -> dict:
    """Extract CIK-exact ownership & pre-sale signals (Form 144, SC 13D/G, IPO lockup) with zero extra HTTP calls."""
    own = sec_events.get("ownership_alt_events") or {}
    ipo = sec_events.get("ipo_lockup") or {}
    f144_90 = int(own.get("form144_90d") or 0)
    f144_prior = int(own.get("form144_prior_275d") or 0)
    f144_365 = int(own.get("form144_365d") or 0)
    f144_accel = bool(own.get("form144_accel_flag"))
    sc13d = own.get("sc13d_365d") or []
    sc13g_cnt = int(own.get("sc13g_365d_count") or 0)

    notes: list[str] = []
    if f144_accel:
        notes.append(
            f"Form 144 pre-sale notices accelerated ({f144_90} in 90d vs {f144_prior} in prior 275d)."
        )
    if sc13d:
        notes.append(f"Active SC 13D activist ownership filing(s) detected ({len(sc13d)} in 365d).")
    if ipo.get("lockup_window_alert"):
        notes.append(
            f"Within active IPO 180-day lockup window (IPO {ipo.get('ipo_date')}, est. expiry {ipo.get('est_lockup_expiry')})."
        )

    return {
        "available": True,
        "source": "SEC EDGAR Submissions (CIK-exact)",
        "query": f"CIK {cik10 or 'issuer'} Forms 144, SC 13D/13G, S-1/424B4",
        "window": "Trailing 90d vs prior 275d (365d total)",
        "form144_90d": f144_90,
        "form144_prior_275d": f144_prior,
        "form144_365d": f144_365,
        "form144_accel_flag": f144_accel,
        "form144_recent": own.get("form144_recent") or [],
        "sc13d_365d": sc13d,
        "sc13g_365d_count": sc13g_cnt,
        "ipo_lockup": ipo,
        "flag": bool(f144_accel or sc13d or ipo.get("lockup_window_alert")),
        "notes": notes,
    }


def fetch_macro_rate(
    skip_quote: bool = False,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Fetch live 10-Year US Treasury Yield (^TNX) as macro risk-free benchmark."""
    if skip_quote:
        return {
            "available": False,
            "skipped": True,
            "source": "Yahoo Finance (^TNX)",
            "query": "^TNX",
            "window": "5d daily",
            "reason": "Skipped (--no-quote enabled).",
        }
    rate = fetch_live_risk_free_rate(use_cache=use_cache, cache_dir=cache_dir)
    if rate is None:
        return {
            "available": False,
            "source": "Yahoo Finance (^TNX)",
            "query": "^TNX",
            "window": "5d daily",
            "reason": "Unable to retrieve valid ^TNX yield quote.",
        }
    return {
        "available": True,
        "source": "Yahoo Finance (^TNX 10Y Treasury Yield)",
        "query": "^TNX",
        "window": "Latest 5d close",
        "risk_free_rate": rate,
        "flag": False,
        "note": f"Live 10Y Treasury Yield = {rate:.2%}",
    }


def fetch_usaspending_contracts(
    legal_name: str,
    sic_int: int | None,
    force_all: bool = False,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Query USASpending.gov annual federal prime contract obligations for defense/gov-tech/semi SICs."""
    in_scope = bool(
        sic_int is not None
        and ((3500 <= sic_int <= 3899) or (4800 <= sic_int <= 4899) or (7370 <= sic_int <= 7379) or (8700 <= sic_int <= 8799))
    )
    brand = normalize_company_name(legal_name)
    if not in_scope and not force_all:
        return {
            "available": False,
            "skipped": True,
            "source": "USASpending.gov",
            "query": brand,
            "reason": f"SIC {sic_int} outside federal contractor target sectors (pass --alt-data-all to override).",
        }
    if is_ambiguous_query(brand):
        return {
            "available": False,
            "skipped_ambiguous": True,
            "source": "USASpending.gov",
            "query": brand,
            "reason": "Skipped generic single-word query to prevent false-positive federal recipient matches.",
        }

    query_term = brand.upper()
    today = date.today()
    start_str = (today - timedelta(days=730)).isoformat()
    end_str = today.isoformat()
    url = "https://api.usaspending.gov/api/v2/search/spending_over_time/"
    payload = json.dumps(
        {
            "group": "month",
            "filters": {
                "recipient_search_text": [query_term],
                "time_period": [{"start_date": start_str, "end_date": end_str}],
                "award_type_codes": ["A", "B", "C", "D"],
            },
        }
    ).encode("utf-8")

    try:
        data = _alt_http_json(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            cache_dir=cache_dir,
            ttl_seconds=86400,
            use_cache=use_cache,
            timeout=15,
        )
    except Exception as exc:
        return {
            "available": False,
            "source": "USASpending.gov",
            "query": query_term,
            "window": f"{start_str} to {end_str}",
            "reason": f"API unavailable or timed out: {exc}",
        }

    by_month: dict[tuple[int, int], float] = {}
    by_fy: dict[int, float] = {}
    for row in data.get("results") or []:
        tp = row.get("time_period") or {}
        fy_raw = tp.get("fiscal_year")
        mo_raw = tp.get("month")
        amt = float(row.get("aggregated_amount") or 0.0)
        if fy_raw and str(fy_raw).isdigit():
            fy_i = int(fy_raw)
            by_fy[fy_i] = by_fy.get(fy_i, 0.0) + amt
            if mo_raw and str(mo_raw).isdigit():
                mo_i = int(mo_raw)
                if 1 <= mo_i <= 12:
                    by_month[(fy_i, mo_i)] = amt

    if not by_month and not by_fy:
        return {
            "available": True,
            "source": "USASpending.gov",
            "query": query_term,
            "window": f"{start_str} to {end_str}",
            "by_fiscal_year": {},
            "latest_fy": None,
            "latest_amount": 0.0,
            "prior_amount": None,
            "yoy_pct": None,
            "flag": False,
            "note": "No federal contract obligations recorded in window.",
        }

    if len(by_month) >= 13:
        sorted_months = sorted(by_month.keys())
        tail_24 = sorted_months[-24:]
        recent_keys = tail_24[-12:]
        prior_keys = tail_24[:-12]
        latest_amt = sum(by_month[k] for k in recent_keys)
        raw_prior = sum(by_month[k] for k in prior_keys)
        prior_amt = raw_prior * (12.0 / len(prior_keys)) if len(prior_keys) >= 6 else None
        yoy_pct = (latest_amt - prior_amt) / prior_amt if (prior_amt is not None and prior_amt >= 1_000_000.0) else None

        flag = False
        note = f"Trailing 12M obligations = ${latest_amt / 1e6:,.1f}M"
        if yoy_pct is not None and prior_amt is not None:
            note += f" (YoY {yoy_pct:+.1%} vs prior 12M ${prior_amt / 1e6:,.1f}M)"
            if prior_amt >= 25_000_000.0 and yoy_pct <= -0.20:
                flag = True
                note += " [FEDERAL CONTRACT DECELERATION / CLIFF]"
            elif latest_amt >= 25_000_000.0 and yoy_pct >= 0.30:
                note += " [STRONG FEDERAL CONTRACT EXPANSION]"

        return {
            "available": True,
            "source": "USASpending.gov",
            "query": query_term,
            "window": f"{start_str} to {end_str} (Rolling T12M vs Prior 12M)",
            "by_fiscal_year": {str(k): v for k, v in sorted(by_fy.items())},
            "trailing_12m_amount": latest_amt,
            "prior_12m_amount": prior_amt,
            "latest_fy": sorted(by_fy.keys())[-1] if by_fy else None,
            "latest_amount": latest_amt,
            "prior_amount": prior_amt,
            "yoy_pct": yoy_pct,
            "flag": flag,
            "note": note,
        }

    sorted_fys = sorted(by_fy.keys())
    cur_fed_fy = today.year + 1 if today.month >= 10 else today.year
    if len(sorted_fys) >= 3 and sorted_fys[-1] == cur_fed_fy and (today.month >= 10 or today.month <= 7):
        sorted_fys = sorted_fys[:-1]
    latest_fy = sorted_fys[-1]
    latest_amt = by_fy[latest_fy]
    prior_amt = by_fy[sorted_fys[-2]] if len(sorted_fys) >= 2 else None
    yoy_pct = (latest_amt - prior_amt) / prior_amt if (prior_amt is not None and prior_amt >= 1_000_000.0) else None

    flag = False
    note = f"FY{latest_fy} obligations = ${latest_amt / 1e6:,.1f}M"
    if yoy_pct is not None:
        note += f" (YoY {yoy_pct:+.1%} vs FY{sorted_fys[-2]} ${prior_amt / 1e6:,.1f}M)"
        if prior_amt and prior_amt >= 25_000_000.0 and yoy_pct <= -0.20:
            flag = True
            note += " [FEDERAL CONTRACT DECELERATION / CLIFF]"
        elif latest_amt >= 25_000_000.0 and yoy_pct >= 0.30:
            note += " [STRONG FEDERAL CONTRACT EXPANSION]"

    return {
        "available": True,
        "source": "USASpending.gov",
        "query": query_term,
        "window": f"{start_str} to {end_str} (Gov FY Oct-Sep)",
        "by_fiscal_year": {str(k): v for k, v in sorted(by_fy.items())},
        "latest_fy": latest_fy,
        "latest_amount": latest_amt,
        "prior_amount": prior_amt,
        "yoy_pct": yoy_pct,
        "flag": flag,
        "note": note,
    }


_CORP_WIKI_RE = re.compile(
    r"\b(?:inc|corp|company|corporation|nasdaq|nyse|manufacturer|software|"
    r"semiconductor|retailer|bank|pharmaceutical|restaurant|financial|technology|"
    r"cloud|cybersecurity|founded|headquartered|publicly traded|chips|platform)\b",
    re.IGNORECASE,
)


def fetch_wikipedia_attention(
    legal_name: str,
    ticker: str,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Resolve verified corporate Wikipedia article and measure 3M YoY monthly pageview momentum."""
    brand = normalize_company_name(legal_name)
    search_q = f"{brand} company"
    search_url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {
            "action": "query",
            "list": "search",
            "srsearch": search_q,
            "srlimit": 3,
            "format": "json",
        }
    )

    try:
        sdata = _alt_http_json(
            search_url,
            cache_dir=cache_dir,
            ttl_seconds=86400 * 7,
            use_cache=use_cache,
            timeout=10,
        )
    except Exception as exc:
        return {
            "available": False,
            "source": "Wikimedia Pageviews",
            "query": search_q,
            "reason": f"Wikipedia search failed: {exc}",
        }

    hits = (sdata.get("query") or {}).get("search") or []
    lead_tok = re.sub(r"[^a-z0-9]", "", brand.split()[0].lower()) if brand.split() else ""
    chosen_title = None
    for h in hits:
        title = str(h.get("title") or "")
        snip = re.sub(r"<[^>]+>", " ", str(h.get("snippet") or ""))
        combined = f"{title} {snip}"
        has_corp = bool(_CORP_WIKI_RE.search(combined))
        has_entity = bool(
            (lead_tok and lead_tok in combined.lower()) or (ticker and ticker.lower() in combined.lower())
        )
        exact_title = title.lower() == brand.lower()
        if (has_corp and has_entity) or exact_title:
            chosen_title = title
            break

    if not chosen_title:
        return {
            "available": False,
            "source": "Wikimedia Pageviews",
            "query": search_q,
            "reason": "No verified corporate Wikipedia article matched.",
        }

    today = date.today()
    first_of_this_month = today.replace(day=1)
    last_completed = first_of_this_month - timedelta(days=1)
    end_ym = last_completed.strftime("%Y%m0100")
    start_dt = (last_completed.replace(day=1) - timedelta(days=480)).replace(day=1)
    start_ym = start_dt.strftime("%Y%m0100")

    enc_title = urllib.parse.quote(chosen_title.replace(" ", "_"), safe="")
    pv_url = (
        f"https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/"
        f"en.wikipedia/all-access/user/{enc_title}/monthly/{start_ym}/{end_ym}"
    )

    try:
        pdata = _alt_http_json(
            pv_url,
            cache_dir=cache_dir,
            ttl_seconds=86400,
            use_cache=use_cache,
            timeout=10,
        )
    except Exception as exc:
        return {
            "available": False,
            "source": "Wikimedia Pageviews",
            "query": chosen_title,
            "reason": f"Pageviews lookup failed: {exc}",
        }

    items = pdata.get("items") or []
    views = [int(it.get("views") or 0) for it in items]
    if len(views) < 6:
        return {
            "available": False,
            "source": "Wikimedia Pageviews",
            "query": chosen_title,
            "reason": f"Insufficient monthly pageview history ({len(views)} months).",
        }

    latest_3m = sum(views[-3:]) / 3.0
    prev_3m = sum(views[-6:-3]) / 3.0
    qoq_pct = (latest_3m - prev_3m) / prev_3m if prev_3m >= 1000.0 else None

    prior_yr_3m = sum(views[-15:-12]) / 3.0 if len(views) >= 15 else None
    yoy_pct = (
        (latest_3m - prior_yr_3m) / prior_yr_3m
        if (prior_yr_3m is not None and prior_yr_3m >= 1000.0)
        else None
    )

    flag = bool(
        (yoy_pct is not None and prior_yr_3m and prior_yr_3m >= 10000.0 and yoy_pct <= -0.25)
    )
    note = f"Article '{chosen_title}': 3M avg = {latest_3m:,.0f} views/mo"
    if yoy_pct is not None:
        note += f" (YoY {yoy_pct:+.1%} vs prior year {prior_yr_3m:,.0f}/mo)"
    elif qoq_pct is not None:
        note += f" (QoQ {qoq_pct:+.1%})"

    return {
        "available": True,
        "source": "Wikimedia Pageviews (REST v1)",
        "query": search_q,
        "article_title": chosen_title,
        "article_url": f"https://en.wikipedia.org/wiki/{enc_title}",
        "window": f"{start_ym[:6]} to {end_ym[:6]} ({len(views)}M)",
        "latest_3m_avg_views": latest_3m,
        "prior_yr_3m_avg_views": prior_yr_3m,
        "yoy_pct": yoy_pct,
        "qoq_pct": qoq_pct,
        "flag": flag,
        "note": note,
    }


def fetch_hn_developer_mindshare(
    legal_name: str,
    sic_int: int | None,
    force_all: bool = False,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Measure 90d vs prior-90d Hacker News story volume for tech/software/semiconductor issuers."""
    in_scope = bool(
        sic_int is not None and ((3570 <= sic_int <= 3699) or (7370 <= sic_int <= 7389) or (4810 <= sic_int <= 4899))
    )
    brand = normalize_company_name(legal_name)
    if not in_scope and not force_all:
        return {
            "available": False,
            "skipped": True,
            "source": "Hacker News Algolia",
            "query": brand,
            "reason": f"SIC {sic_int} outside tech/software developer-mindshare scope (pass --alt-data-all to override).",
        }
    if is_ambiguous_query(brand):
        return {
            "available": False,
            "skipped_ambiguous": True,
            "source": "Hacker News Algolia",
            "query": brand,
            "reason": "Skipped ambiguous generic single-word brand name to avoid noisy HN matches.",
        }

    # Align window boundaries to UTC day so 24h cache hits stay stable across consecutive runs
    now_day = int(time.time() // 86400) * 86400
    t_90 = now_day - 90 * 86400
    t_180 = now_day - 180 * 86400

    base = "https://hn.algolia.com/api/v1/search?"
    u_recent = base + urllib.parse.urlencode(
        {
            "query": brand,
            "tags": "story",
            "hitsPerPage": 3,
            "numericFilters": f"created_at_i>{t_90},created_at_i<={now_day}",
        }
    )
    u_prior = base + urllib.parse.urlencode(
        {
            "query": brand,
            "tags": "story",
            "hitsPerPage": 1,
            "numericFilters": f"created_at_i>{t_180},created_at_i<={t_90}",
        }
    )

    try:
        hn_hdr = {"Accept": "application/json"}
        r_recent = _alt_http_json(
            u_recent, headers=hn_hdr, cache_dir=cache_dir, ttl_seconds=86400, use_cache=use_cache, timeout=18
        )
        r_prior = _alt_http_json(
            u_prior, headers=hn_hdr, cache_dir=cache_dir, ttl_seconds=86400, use_cache=use_cache, timeout=18
        )
    except Exception as exc:
        return {
            "available": False,
            "source": "Hacker News Algolia",
            "query": brand,
            "window": "Trailing 90d vs prior 90d",
            "reason": f"HN Algolia API failed: {exc}",
        }

    hits_rec = int(r_recent.get("nbHits") or 0)
    hits_pri = int(r_prior.get("nbHits") or 0)
    delta_pct = (hits_rec - hits_pri) / hits_pri if hits_pri >= 5 else None
    sample_titles = [
        {
            "title": str(h.get("title") or ""),
            "created_at": str(h.get("created_at") or "")[:10],
        }
        for h in (r_recent.get("hits") or [])[:2]
        if h.get("title")
    ]
    note = f"HN 90d stories = {hits_rec} vs prior 90d = {hits_pri}"
    if delta_pct is not None:
        note += f" ({delta_pct:+.1%})"
    flag = bool(delta_pct is not None and hits_pri >= 10 and delta_pct <= -0.35)
    if flag:
        note += " [SHARP DEVELOPER MINDSHARE COOLING]"

    return {
        "available": True,
        "source": "Hacker News Algolia API",
        "query": brand,
        "window": "Trailing 90d vs prior 90d",
        "hits_recent_90d": hits_rec,
        "hits_prior_90d": hits_pri,
        "delta_pct": delta_pct,
        "sample_stories": sample_titles,
        "flag": flag,
        "note": note,
    }


def _extract_es_total(payload: dict) -> int:
    total = (payload.get("hits") or {}).get("total")
    if isinstance(total, dict):
        return int(total.get("value") or 0)
    if isinstance(total, (int, float)):
        return int(total)
    return 0


def fetch_cfpb_complaints(
    legal_name: str,
    sic_int: int | None,
    force_all: bool = False,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Query CFPB Consumer Complaint Database for financial/fintech firms (SIC 6000-6999, 7389)."""
    in_scope = bool(sic_int is not None and ((6000 <= sic_int <= 6999) or sic_int == 7389))
    brand = normalize_company_name(legal_name)
    if not in_scope and not force_all:
        return {
            "available": False,
            "skipped": True,
            "source": "CFPB Consumer Complaints API",
            "query": brand,
            "reason": f"SIC {sic_int} outside financial/consumer-credit sector (pass --alt-data-all to override).",
        }
    if is_ambiguous_query(brand):
        return {
            "available": False,
            "skipped_ambiguous": True,
            "source": "CFPB Consumer Complaints API",
            "query": brand,
            "reason": "Skipped generic single-word brand name to prevent CFPB search ambiguity.",
        }

    today = date.today()
    rec_min = (today - timedelta(days=180)).isoformat()
    rec_max = today.isoformat()
    pri_min = (today - timedelta(days=360)).isoformat()
    pri_max = (today - timedelta(days=181)).isoformat()

    base = "https://www.consumerfinance.gov/data-research/consumer-complaints/search/api/v1/?"
    u_rec = base + urllib.parse.urlencode(
        {"search_term": brand, "size": 0, "date_received_min": rec_min, "date_received_max": rec_max}
    )
    u_pri = base + urllib.parse.urlencode(
        {"search_term": brand, "size": 0, "date_received_min": pri_min, "date_received_max": pri_max}
    )

    cfpb_hdr = {
        "Accept": "application/json",
        "User-Agent": "EdgarXRay/3.6 (https://github.com/aw3703/edgar-xray)",
    }
    try:
        d_rec = _alt_http_json(
            u_rec, headers=cfpb_hdr, cache_dir=cache_dir, ttl_seconds=86400, use_cache=use_cache, timeout=18
        )
        d_pri = _alt_http_json(
            u_pri, headers=cfpb_hdr, cache_dir=cache_dir, ttl_seconds=86400, use_cache=use_cache, timeout=18
        )
    except Exception as exc:
        return {
            "available": False,
            "source": "CFPB Consumer Complaints API",
            "query": brand,
            "window": f"{pri_min} to {rec_max}",
            "reason": f"CFPB API failed: {exc}",
        }

    cnt_rec = _extract_es_total(d_rec)
    cnt_pri = _extract_es_total(d_pri)
    hoh_pct = (cnt_rec - cnt_pri) / cnt_pri if cnt_pri >= 10 else None
    flag = bool(cnt_rec >= 50 and hoh_pct is not None and hoh_pct > 0.25)
    note = f"CFPB 180d complaints = {cnt_rec:,} vs prior 180d = {cnt_pri:,}"
    if hoh_pct is not None:
        note += f" ({hoh_pct:+.1%})"
    if flag:
        note += " [CONSUMER COMPLAINT SURGE > +25%]"

    return {
        "available": True,
        "source": "CFPB Consumer Complaints API",
        "query": brand,
        "window": f"{rec_min}..{rec_max} vs {pri_min}..{pri_max}",
        "complaints_recent_180d": cnt_rec,
        "complaints_prior_180d": cnt_pri,
        "half_over_half_pct": hoh_pct,
        "flag": flag,
        "note": note,
    }


def _openfda_total(endpoint: str, firm_query: str, cache_dir: Path | None, use_cache: bool) -> int:
    url = f"https://api.fda.gov/{endpoint}?" + urllib.parse.urlencode(
        {"search": f'recalling_firm:"{firm_query}"', "limit": 1}
    )
    try:
        res = _alt_http_json(url, cache_dir=cache_dir, ttl_seconds=86400, use_cache=use_cache, timeout=10)
        return int((((res.get("meta") or {}).get("results") or {}).get("total")) or 0)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return 0
        raise


def fetch_fda_and_trials(
    legal_name: str,
    sic_int: int | None,
    force_all: bool = False,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Query ClinicalTrials.gov v2 recruiting studies and OpenFDA enforcement/recalls for healthcare/medtech."""
    in_scope = bool(sic_int is not None and ((2830 <= sic_int <= 2839) or (3840 <= sic_int <= 3859)))
    brand = normalize_company_name(legal_name)
    if not in_scope and not force_all:
        return {
            "available": False,
            "skipped": True,
            "source": "ClinicalTrials.gov v2 & OpenFDA",
            "query": brand,
            "reason": f"SIC {sic_int} outside pharma/biotech/medtech sector (pass --alt-data-all to override).",
        }
    if is_ambiguous_query(brand):
        return {
            "available": False,
            "skipped_ambiguous": True,
            "source": "ClinicalTrials.gov v2 & OpenFDA",
            "query": brand,
            "reason": "Skipped ambiguous query.",
        }

    trials_cnt = None
    fda_recalls = None
    errors: list[str] = []

    ct_url = "https://clinicaltrials.gov/api/v2/studies?" + urllib.parse.urlencode(
        {
            "query.spons": brand,
            "filter.overallStatus": "RECRUITING",
            "pageSize": 1,
            "countTotal": "true",
        }
    )
    try:
        ct = _alt_http_json(ct_url, cache_dir=cache_dir, ttl_seconds=86400, use_cache=use_cache, timeout=10)
        trials_cnt = int(ct.get("totalCount") or 0)
    except Exception as exc:
        errors.append(f"ClinicalTrials: {exc}")

    try:
        dev_tot = _openfda_total("device/recall.json", brand, cache_dir, use_cache)
        drug_tot = _openfda_total("drug/enforcement.json", brand, cache_dir, use_cache)
        fda_recalls = dev_tot + drug_tot
    except Exception as exc:
        errors.append(f"OpenFDA: {exc}")

    if trials_cnt is None and fda_recalls is None:
        return {
            "available": False,
            "source": "ClinicalTrials.gov v2 & OpenFDA",
            "query": brand,
            "reason": "; ".join(errors) or "Healthcare APIs unavailable.",
        }

    flag = bool(fda_recalls is not None and fda_recalls >= 10)
    note_parts = []
    if trials_cnt is not None:
        note_parts.append(f"Recruiting Clinical Trials = {trials_cnt:,}")
    if fda_recalls is not None:
        note_parts.append(f"Historical OpenFDA Recall/Enforcement records = {fda_recalls:,}")
    if flag:
        note_parts.append("[ELEVATED RECALL HISTORY]")

    return {
        "available": True,
        "source": "ClinicalTrials.gov v2 & OpenFDA",
        "query": brand,
        "window": "Active recruiting trials / cumulative OpenFDA archive",
        "recruiting_trials_count": trials_cnt,
        "fda_recalls_total": fda_recalls,
        "flag": flag,
        "note": " | ".join(note_parts),
    }


def _parse_sec_ftd_zip_bytes(zbytes: bytes, ticker: str) -> tuple[set[str], dict[str, tuple[int, float]]]:
    """Parse one SEC cnsfailsYYYYMM[a|b].zip archive in memory, returning (all_dates, {date: (shares, usd)})."""
    tk_up = (ticker or "").strip().upper().replace("-", ".")
    tk_alt = (ticker or "").strip().upper()
    all_dates: set[str] = set()
    by_date: dict[str, tuple[int, float]] = {}

    with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
        for name in zf.namelist():
            if not name.lower().endswith(".txt"):
                continue
            for line in zf.read(name).decode("latin-1", errors="ignore").splitlines():
                parts = line.split("|")
                if len(parts) < 6 or not parts[0].isdigit() or len(parts[0]) != 8:
                    continue
                dt_s = parts[0]
                all_dates.add(dt_s)
                sym = parts[2].strip().upper()
                if sym not in {tk_up, tk_alt}:
                    continue
                try:
                    qty = int(parts[3].strip())
                except ValueError:
                    continue
                try:
                    px = float(parts[5].strip())
                except ValueError:
                    px = 0.0
                prev_q, prev_usd = by_date.get(dt_s, (0, 0.0))
                by_date[dt_s] = (prev_q + qty, prev_usd + (qty * px if px > 0 else 0.0))
    return all_dates, by_date


def fetch_sec_ftd_and_regsho(
    ticker: str,
    adtv_20d_usd: float | None = None,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Query official SEC Fails-to-Deliver (FTD) half-month archives & Nasdaq Reg SHO Threshold List."""
    tk_up = (ticker or "").strip().upper()
    if not tk_up:
        return {"available": False, "source": "SEC FTD & Nasdaq Reg SHO", "query": "", "reason": "Empty ticker."}

    sec_hdr = {"User-Agent": get_sec_user_agent(), "Accept-Encoding": "identity"}
    all_dates: set[str] = set()
    by_date: dict[str, tuple[int, float]] = {}
    scanned_files: list[str] = []
    errors: list[str] = []

    try:
        idx_raw = _http_get_bytes(
            "https://www.sec.gov/data-research/sec-markets-data/fails-deliver-data",
            headers=sec_hdr,
            cache_dir=cache_dir,
            ttl_seconds=86400,
            use_cache=use_cache,
            is_sec=True,
        ).decode("utf-8", errors="ignore")
        zip_paths: list[str] = []
        seen_z: set[str] = set()
        for zp in re.findall(r"/files/data/fails-deliver-data/cnsfails\d{6}[ab]\.zip", idx_raw, re.IGNORECASE):
            if zp not in seen_z:
                seen_z.add(zp)
                zip_paths.append(zp)
        for zp in zip_paths[:2]:
            zbytes = _http_get_bytes(
                f"https://www.sec.gov{zp}",
                headers=sec_hdr,
                cache_dir=cache_dir,
                ttl_seconds=86400,
                use_cache=use_cache,
                is_sec=True,
            )
            d_set, d_map = _parse_sec_ftd_zip_bytes(zbytes, tk_up)
            all_dates.update(d_set)
            for k_d, (q_v, u_v) in d_map.items():
                pq, pu = by_date.get(k_d, (0, 0.0))
                by_date[k_d] = (pq + q_v, pu + u_v)
            scanned_files.append(zp.rsplit("/", 1)[-1])
    except Exception as exc:
        errors.append(f"SEC FTD: {exc}")

    # Check Nasdaq Reg SHO Threshold List across recent weekdays (last 7 calendar days)
    reg_sho_checked = False
    reg_sho_flag = False
    reg_sho_date: str | None = None
    today_dt = date.today()
    for d_off in range(0, 7):
        cand_dt = today_dt - timedelta(days=d_off)
        if cand_dt.weekday() >= 5:
            continue
        ymd = cand_dt.strftime("%Y%m%d")
        reg_url = f"https://www.nasdaqtrader.com/dynamic/symdir/regsho/nasdaqth{ymd}.txt"
        try:
            reg_raw = _http_get_bytes(
                reg_url,
                headers={"User-Agent": "EdgarXRay/4.0"},
                cache_dir=cache_dir,
                ttl_seconds=86400,
                use_cache=use_cache,
                is_sec=False,
            ).decode("utf-8", errors="ignore")
            if "Symbol|Security Name" in reg_raw:
                reg_sho_checked = True
                reg_sho_date = cand_dt.isoformat()
                reg_sho_flag = any(
                    ln.split("|", 1)[0].strip().upper() == tk_up for ln in reg_raw.splitlines()[1:]
                )
                break
        except Exception:
            continue

    if not scanned_files and not reg_sho_checked:
        return {
            "available": False,
            "source": "SEC FTD & Nasdaq Reg SHO",
            "query": tk_up,
            "reason": "; ".join(errors) or "SEC FTD and Nasdaq Reg SHO endpoints unavailable.",
        }

    # Compute consecutive FTD streak across actual market settlement dates in scanned files
    max_consec = 0
    cur_consec = 0
    for dt_s in sorted(all_dates):
        q_day, _u_day = by_date.get(dt_s, (0, 0.0))
        if q_day >= 100:
            cur_consec += 1
            if cur_consec > max_consec:
                max_consec = cur_consec
        else:
            cur_consec = 0

    peak_shares = max((v[0] for v in by_date.values()), default=0)
    peak_usd = max((v[1] for v in by_date.values()), default=0.0)
    total_usd = sum(v[1] for v in by_date.values())
    peak_pct_adtv = (peak_usd / adtv_20d_usd) if (adtv_20d_usd and adtv_20d_usd > 0 and peak_usd > 0) else None
    latest_ftd_raw = max(by_date.keys()) if by_date else None
    latest_ftd_iso = (
        f"{latest_ftd_raw[:4]}-{latest_ftd_raw[4:6]}-{latest_ftd_raw[6:]}"
        if latest_ftd_raw and len(latest_ftd_raw) == 8
        else None
    )

    flag = bool(
        reg_sho_flag
        or (max_consec >= 5 and peak_usd >= 1_000_000.0)
        or (peak_pct_adtv is not None and peak_pct_adtv >= 0.05)
    )
    note_parts: list[str] = []
    if by_date:
        adtv_s = f" ({peak_pct_adtv:.1%} of 20d ADTV)" if peak_pct_adtv is not None else ""
        note_parts.append(
            f"Peak FTD = {peak_shares:,} sh (${peak_usd / 1e6:,.2f}M){adtv_s}, {len(by_date)}d (max streak {max_consec}d)"
        )
    else:
        note_parts.append(f"0 FTD records in {len(scanned_files)} latest SEC archive(s)")
    if reg_sho_checked:
        note_parts.append(f"Nasdaq Reg SHO Threshold ({reg_sho_date}): {'YES' if reg_sho_flag else 'No'}")
    if flag:
        note_parts.append("[ELEVATED SETTLEMENT / SQUEEZE STRESS]")

    return {
        "available": True,
        "source": "SEC FTD & Nasdaq Reg SHO",
        "query": tk_up,
        "window": ", ".join(scanned_files) or (reg_sho_date or "recent"),
        "files_scanned": scanned_files,
        "ftd_days_count": len(by_date),
        "max_consecutive_ftd_days": max_consec,
        "peak_ftd_shares": peak_shares,
        "peak_ftd_usd": peak_usd,
        "total_ftd_usd": total_usd,
        "peak_ftd_pct_adtv": peak_pct_adtv,
        "latest_ftd_date": latest_ftd_iso,
        "reg_sho_checked": reg_sho_checked,
        "reg_sho_date": reg_sho_date,
        "reg_sho_threshold_flag": reg_sho_flag,
        "flag": flag,
        "note": " | ".join(note_parts),
    }


def collect_public_alt_data(
    metadata: dict,
    sec_events: dict,
    quote: dict,
    skip_external: bool = False,
    force_all: bool = False,
    skip_quote: bool = False,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Aggregate zero-cost SEC ownership alt-data + optional SIC-routed public API alt-data signals."""
    ticker = metadata.get("ticker", "")
    legal_name = metadata.get("name") or ticker
    sic_int = metadata.get("sic_int")
    cik10 = metadata.get("cik10", "")

    sec_alt = summarize_sec_alt_data(sec_events, cik10=cik10)
    signals: dict[str, dict] = {
        "sec_ownership": sec_alt,
        "liquidity_adtv": {
            "available": quote.get("adtv_20d_usd") is not None,
            "source": "Market Volume Feed (20d ADTV)",
            "query": ticker,
            "window": "Last 20 trading days",
            "adtv_20d_usd": quote.get("adtv_20d_usd"),
            "days_to_liquidate_10m": quote.get("days_to_liquidate_10m"),
            "liquidity_tier": quote.get("liquidity_tier"),
            "flag": bool(quote.get("adtv_20d_usd") is not None and quote["adtv_20d_usd"] < 20_000_000.0),
            "note": (
                f"20d ADTV = ${quote['adtv_20d_usd'] / 1e6:,.1f}M ({quote.get('liquidity_tier')})"
                if quote.get("adtv_20d_usd") is not None
                else "Liquidity ADTV unavailable (no volume data)."
            ),
        },
    }

    if not skip_external:
        signals["macro_10y_yield"] = fetch_macro_rate(skip_quote=skip_quote, use_cache=use_cache, cache_dir=cache_dir)
        signals["usaspending"] = fetch_usaspending_contracts(
            legal_name, sic_int, force_all=force_all, use_cache=use_cache, cache_dir=cache_dir
        )
        signals["wikipedia_attention"] = fetch_wikipedia_attention(
            legal_name, ticker, use_cache=use_cache, cache_dir=cache_dir
        )
        signals["hn_mindshare"] = fetch_hn_developer_mindshare(
            legal_name, sic_int, force_all=force_all, use_cache=use_cache, cache_dir=cache_dir
        )
        signals["cfpb_complaints"] = fetch_cfpb_complaints(
            legal_name, sic_int, force_all=force_all, use_cache=use_cache, cache_dir=cache_dir
        )
        signals["fda_and_trials"] = fetch_fda_and_trials(
            legal_name, sic_int, force_all=force_all, use_cache=use_cache, cache_dir=cache_dir
        )
        signals["sec_ftd_regsho"] = fetch_sec_ftd_and_regsho(
            ticker,
            adtv_20d_usd=quote.get("adtv_20d_usd"),
            use_cache=use_cache,
            cache_dir=cache_dir,
        )

    active_alt_flags: list[str] = list(sec_alt.get("notes") or [])
    skipped_sources: list[dict] = []
    for name, sig in signals.items():
        if name == "sec_ownership":
            continue
        if sig.get("available"):
            if sig.get("flag") and sig.get("note"):
                active_alt_flags.append(f"{sig['source']}: {sig['note']}")
        else:
            skipped_sources.append(
                {
                    "name": name,
                    "source": sig.get("source", name),
                    "reason": sig.get("reason", "Unavailable"),
                }
            )

    return {
        "external_enabled": not skip_external,
        "signals": signals,
        "active_alt_flags": active_alt_flags,
        "skipped_sources": skipped_sources,
    }
