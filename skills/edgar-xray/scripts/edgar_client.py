"""Zero-dependency SEC EDGAR XBRL, Submissions, Form 4, and Market Quote client."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


DEFAULT_USER_AGENT = "EdgarXRay/4.0 (contact@edgar-xray.local)"
DEFAULT_CACHE_DIR = Path.home() / ".cache" / "edgar-xray"

ANNUAL_FORMS = {"10-K", "10-K/A", "20-F", "20-F/A"}
QUARTERLY_OR_ANNUAL_FORMS = ANNUAL_FORMS | {"10-Q", "10-Q/A"}

_LAST_SEC_REQUEST_TS = 0.0
_SEC_MIN_INTERVAL_SEC = 0.16
_SEC_WARNED_NO_UA = False
_RETRYABLE_HTTP_CODES = {429, 502, 503, 504}


def get_sec_user_agent() -> str:
    """Return compliant SEC EDGAR User-Agent string from env or default."""
    ua = os.environ.get("SEC_EDGAR_USER_AGENT", "").strip()
    return ua if ua else DEFAULT_USER_AGENT


def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _http_get_bytes(
    url: str,
    headers: dict[str, str],
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
    ttl_seconds: int = 86400,
    use_cache: bool = True,
    is_sec: bool = False,
) -> bytes:
    """Fetch URL bytes with optional filesystem TTL cache, polite SEC throttling, and retry/backoff."""
    global _LAST_SEC_REQUEST_TS, _SEC_WARNED_NO_UA

    cache_file: Path | None = None
    if use_cache and cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        cache_file = cache_dir / f"{digest}.cache"
        if cache_file.exists():
            age = time.time() - cache_file.stat().st_mtime
            if age <= ttl_seconds:
                return cache_file.read_bytes()

    if is_sec and not os.environ.get("SEC_EDGAR_USER_AGENT", "").strip() and not _SEC_WARNED_NO_UA:
        _SEC_WARNED_NO_UA = True
        print(
            "[edgar-xray] Note: SEC_EDGAR_USER_AGENT is not set; using default header. "
            "Per SEC Fair Access Policy, please export SEC_EDGAR_USER_AGENT=\"YourApp/1.0 (you@domain.com)\".",
            file=sys.stderr,
        )

    max_attempts = 4  # 1 initial request + up to 3 polite retries on 429/5xx
    data: bytes = b""
    for attempt in range(max_attempts):
        if is_sec:
            elapsed = time.time() - _LAST_SEC_REQUEST_TS
            if elapsed < _SEC_MIN_INTERVAL_SEC:
                time.sleep(_SEC_MIN_INTERVAL_SEC - elapsed)

        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read()
            if is_sec:
                _LAST_SEC_REQUEST_TS = time.time()
            break
        except urllib.error.HTTPError as exc:
            if is_sec:
                _LAST_SEC_REQUEST_TS = time.time()
            if exc.code in _RETRYABLE_HTTP_CODES and attempt < max_attempts - 1:
                retry_hdr = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    wait_sec = min(5.0, float(retry_hdr)) if retry_hdr else min(5.0, 0.5 * (2**attempt))
                except ValueError:
                    wait_sec = min(5.0, 0.5 * (2**attempt))
                time.sleep(max(0.1, wait_sec))
                continue
            raise

    if use_cache and cache_file is not None:
        try:
            cache_file.write_bytes(data)
        except OSError:
            pass

    return data


def _http_get_json(
    url: str,
    headers: dict[str, str],
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
    ttl_seconds: int = 86400,
    use_cache: bool = True,
    is_sec: bool = False,
) -> dict:
    raw = _http_get_bytes(
        url,
        headers=headers,
        cache_dir=cache_dir,
        ttl_seconds=ttl_seconds,
        use_cache=use_cache,
        is_sec=is_sec,
    )
    return json.loads(raw.decode("utf-8"))


def resolve_entity(
    identifier: str,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Resolve US ticker or direct SEC CIK (e.g. 'CIK0001577552' or '1577552') to CIK metadata."""
    raw = identifier.strip()
    upper = raw.upper()
    digits = upper[3:] if upper.startswith("CIK") else upper
    if digits.isdigit():
        cik_int = int(digits)
        return {
            "ticker": f"CIK{cik_int:010d}",
            "cik10": f"{cik_int:010d}",
            "cik_int": cik_int,
            "title": "",
            "resolved_via": "direct_cik",
        }
    return lookup_cik(raw, use_cache=use_cache, cache_dir=cache_dir)


def lookup_cik(
    ticker: str,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Resolve US ticker symbol to zero-padded 10-digit SEC CIK and official title."""
    norm = ticker.strip().upper()
    alt_hyphen = norm.replace(".", "-")
    alt_dot = norm.replace("-", ".")
    headers = {"User-Agent": get_sec_user_agent(), "Accept-Encoding": "identity"}
    data = _http_get_json(
        "https://www.sec.gov/files/company_tickers.json",
        headers=headers,
        cache_dir=cache_dir,
        ttl_seconds=86400,
        use_cache=use_cache,
        is_sec=True,
    )
    candidates = {norm, alt_hyphen, alt_dot}
    for entry in data.values():
        t = str(entry.get("ticker", "")).upper()
        if t in candidates:
            cik_int = int(entry["cik_str"])
            return {
                "ticker": t,
                "cik10": f"{cik_int:010d}",
                "cik_int": cik_int,
                "title": str(entry.get("title", "")),
            }
    raise ValueError(f"Ticker '{ticker}' not found in SEC company_tickers.json")


def hydrate_submissions_history(
    submissions: dict,
    as_of_date: str | None = None,
    min_annual: int = 2,
    max_overflow_files: int = 3,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Extend SEC submissions recent arrays with overflow submissions-NNN.json files when needed."""
    filings = submissions.get("filings") or {}
    recent = filings.get("recent") or {}
    overflow_files = filings.get("files") or []
    if not overflow_files or not recent:
        return submissions

    cutoff_dt = _parse_iso_date(as_of_date) if as_of_date else None
    cutoff_str = cutoff_dt.isoformat() if cutoff_dt else "9999-12-31"

    def _annual_dates_and_earliest(rec_dict: dict) -> tuple[list[date], str | None]:
        forms_l = rec_dict.get("form") or []
        dates_l = rec_dict.get("filingDate") or []
        seen_dts: list[date] = []
        earliest: str | None = None
        for frm, fdt in zip(forms_l, dates_l):
            if not fdt:
                continue
            ds = str(fdt)[:10]
            if earliest is None or ds < earliest:
                earliest = ds
            if ds > cutoff_str:
                continue
            if str(frm).upper() in {"10-K", "20-F"}:
                dt = _parse_iso_date(ds)
                if dt and all(abs((dt - p).days) >= 180 for p in seen_dts):
                    seen_dts.append(dt)
        seen_dts.sort(reverse=True)
        return seen_dts, earliest

    ann_dts, earliest_dt = _annual_dates_and_earliest(recent)
    need_older_window = bool(cutoff_dt and earliest_dt and earliest_dt > cutoff_str)
    if len(ann_dts) >= min_annual and not need_older_window:
        return submissions

    headers = {"User-Agent": get_sec_user_agent(), "Accept-Encoding": "identity"}
    new_recent: dict = {k: list(v) if isinstance(v, list) else v for k, v in recent.items()}

    # Prioritize overflow shards whose [filingFrom, filingTo] covers target windows (prior annual or as_of cutoff)
    prioritized: list[tuple[int, dict]] = []
    target_prior_dt = (ann_dts[-1] - timedelta(days=365)) if ann_dts else None
    for idx_f, entry in enumerate(overflow_files):
        f_from = str(entry.get("filingFrom") or "")[:10]
        f_to = str(entry.get("filingTo") or "")[:10]
        if cutoff_dt and f_from and f_from > cutoff_str:
            continue
        score = idx_f + 100
        d_from = _parse_iso_date(f_from)
        d_to = _parse_iso_date(f_to)
        if d_from and d_to:
            if cutoff_dt and earliest_dt and earliest_dt > cutoff_str:
                if d_from <= cutoff_dt <= d_to or (cutoff_dt - timedelta(days=400)) <= d_to <= cutoff_dt:
                    score = abs((cutoff_dt - d_to).days) // 30
            elif target_prior_dt:
                win_lo = target_prior_dt - timedelta(days=60)
                win_hi = target_prior_dt + timedelta(days=60)
                if not (d_to < win_lo or d_from > win_hi):
                    score = 0
        prioritized.append((score, entry))
    prioritized.sort(key=lambda x: x[0])

    fetched = 0
    for _prio, entry in prioritized:
        if fetched >= max_overflow_files:
            break
        fname = entry.get("name")
        if not fname:
            continue
        try:
            ov_data = _http_get_json(
                f"https://data.sec.gov/submissions/{fname}",
                headers=headers,
                cache_dir=cache_dir,
                ttl_seconds=86400,
                use_cache=use_cache,
                is_sec=True,
            )
            fetched += 1
        except Exception:
            continue

        ov_rec = (ov_data.get("filings") or {}).get("recent", ov_data)
        ov_dates = ov_rec.get("filingDate") or []
        n_ov = len(ov_dates)
        if not isinstance(ov_dates, list) or n_ov == 0:
            continue
        for k, cur_list in new_recent.items():
            ov_list = ov_rec.get(k)
            if isinstance(cur_list, list) and isinstance(ov_list, list) and len(ov_list) == n_ov:
                cur_list.extend(ov_list)

        ann_dts, earliest_dt = _annual_dates_and_earliest(new_recent)
        need_older_window = bool(cutoff_dt and earliest_dt and earliest_dt > cutoff_str)
        if len(ann_dts) >= min_annual and not need_older_window:
            break

    out = dict(submissions)
    out_filings = dict(filings)
    out_filings["recent"] = new_recent
    out["filings"] = out_filings
    return out


def fetch_submissions(
    cik10: str,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
    as_of_date: str | None = None,
) -> dict:
    """Fetch SEC EDGAR submissions JSON for a 10-digit CIK, hydrating overflow history when needed."""
    headers = {"User-Agent": get_sec_user_agent(), "Accept-Encoding": "identity"}
    raw = _http_get_json(
        f"https://data.sec.gov/submissions/CIK{cik10}.json",
        headers=headers,
        cache_dir=cache_dir,
        ttl_seconds=21600,
        use_cache=use_cache,
        is_sec=True,
    )
    return hydrate_submissions_history(raw, as_of_date=as_of_date, use_cache=use_cache, cache_dir=cache_dir)


def fetch_company_facts(
    cik10: str,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Fetch SEC EDGAR XBRL companyfacts JSON for a 10-digit CIK."""
    headers = {"User-Agent": get_sec_user_agent(), "Accept-Encoding": "identity"}
    return _http_get_json(
        f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik10}.json",
        headers=headers,
        cache_dir=cache_dir,
        ttl_seconds=86400,
        use_cache=use_cache,
        is_sec=True,
    )


def _fetch_yahoo_chart_json(
    path_and_query: str,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
    ttl_seconds: int = 300,
    use_cache: bool = True,
) -> dict:
    """Fetch Yahoo Finance /v8/finance/chart payload with automatic query1 -> query2 failover."""
    hdr = {"User-Agent": "Mozilla/5.0"}
    last_exc: Exception | None = None
    for host in ("https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com"):
        try:
            return _http_get_json(
                f"{host}{path_and_query}",
                headers=hdr,
                cache_dir=cache_dir,
                ttl_seconds=ttl_seconds,
                use_cache=use_cache,
                is_sec=False,
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Yahoo Finance chart fetch failed across both query1 and query2 hosts.")


def fetch_market_quote(
    ticker: str,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
    as_of_date: str | None = None,
) -> dict:
    """Fetch price, range, 6M return, ADTV, and realized vol (point-in-time bounded if as_of_date is set)."""
    sym = urllib.parse.quote(ticker.strip().upper().replace(".", "-"))
    as_of_dt = _parse_iso_date(as_of_date) if as_of_date else None
    if as_of_date and as_of_dt is None:
        raise ValueError(f"Invalid --as-of date '{as_of_date}'; expected YYYY-MM-DD.")
    if as_of_dt is not None:
        p1 = int(datetime.combine(as_of_dt - timedelta(days=190), datetime.min.time(), tzinfo=timezone.utc).timestamp())
        p2_dt = max(as_of_dt + timedelta(days=1), date.today() + timedelta(days=1))
        p2 = int(datetime.combine(p2_dt, datetime.min.time(), tzinfo=timezone.utc).timestamp())
        path_q = f"/v8/finance/chart/{sym}?period1={p1}&period2={p2}&interval=1d&events=splits"
        cache_ttl = 86400
    else:
        path_q = f"/v8/finance/chart/{sym}?range=6mo&interval=1d&events=splits"
        cache_ttl = 300
    data = _fetch_yahoo_chart_json(
        path_q,
        cache_dir=cache_dir,
        ttl_seconds=cache_ttl,
        use_cache=use_cache,
    )
    results = data.get("chart", {}).get("result") or []
    if not results:
        raise ValueError(f"No market chart data returned for {ticker}")
    res = results[0]
    meta = res.get("meta", {})
    timestamps = res.get("timestamp") or []
    closes_raw = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    vols_raw = (res.get("indicators", {}).get("quote") or [{}])[0].get("volume") or []

    parsed_splits: list[dict] = []
    raw_splits = (res.get("events") or {}).get("splits") or {}
    if isinstance(raw_splits, dict):
        for sp_key, sp in raw_splits.items():
            if not isinstance(sp, dict):
                continue
            try:
                num = float(sp.get("numerator") or 0.0)
                den = float(sp.get("denominator") or 0.0)
            except (TypeError, ValueError):
                continue
            if num <= 0 or den <= 0:
                continue
            raw_dt = sp.get("date") if sp.get("date") is not None else sp_key
            sp_dt: date | None = None
            if isinstance(raw_dt, (int, float)):
                sp_dt = datetime.fromtimestamp(int(raw_dt), tz=timezone.utc).date()
            elif isinstance(raw_dt, str):
                sp_dt = _parse_iso_date(raw_dt[:10])
            if sp_dt is None:
                continue
            parsed_splits.append(
                {
                    "date": sp_dt.isoformat(),
                    "ratio": num / den,
                    "split_ratio": str(sp.get("splitRatio") or f"{num:g}:{den:g}"),
                }
            )
    parsed_splits.sort(key=lambda s: s["date"])

    if as_of_dt is not None:
        filt_c: list[float | None] = []
        filt_v: list[float | None] = []
        for idx, close_val in enumerate(closes_raw):
            ts = timestamps[idx] if idx < len(timestamps) else None
            if ts is not None:
                bar_dt = datetime.fromtimestamp(int(ts), tz=timezone.utc).date()
                if bar_dt > as_of_dt:
                    continue
            filt_c.append(close_val)
            filt_v.append(vols_raw[idx] if idx < len(vols_raw) else None)
        closes_raw = filt_c
        vols_raw = filt_v
        closes = [float(c) for c in closes_raw if c is not None and float(c) > 0]
        if not closes:
            raise ValueError(f"No market bars found for {ticker} on or before {as_of_dt.isoformat()}")
        price = closes[-1]
        high_52w = max(closes)
        low_52w = min(closes)
    else:
        price = meta.get("regularMarketPrice")
        closes = [float(c) for c in closes_raw if c is not None and float(c) > 0]
        if price is None and closes:
            price = closes[-1]
        high_52w = meta.get("fiftyTwoWeekHigh")
        low_52w = meta.get("fiftyTwoWeekLow")

    cutoff_dt = as_of_dt or date.today()
    splits_up_to_cutoff = [s for s in parsed_splits if (_parse_iso_date(s["date"]) or cutoff_dt) <= cutoff_dt]
    post_asof_split_factor = 1.0
    if as_of_dt is not None:
        for sp in parsed_splits:
            sp_dt_parsed = _parse_iso_date(sp["date"])
            if sp_dt_parsed is not None and sp_dt_parsed > as_of_dt:
                post_asof_split_factor *= sp["ratio"]
        if abs(post_asof_split_factor - 1.0) > 1e-6:
            price = float(price) * post_asof_split_factor if price is not None else None
            high_52w = float(high_52w) * post_asof_split_factor if high_52w is not None else None
            low_52w = float(low_52w) * post_asof_split_factor if low_52w is not None else None

    valid_dv_pairs = [
        (float(c), float(v))
        for c, v in zip(closes_raw, vols_raw)
        if c is not None and v is not None and float(c) > 0 and float(v) > 0
    ]
    adtv_20d_usd = None
    days_to_liquidate_10m = None
    liquidity_tier = None
    if valid_dv_pairs:
        tail_20 = valid_dv_pairs[-20:]
        adtv_20d_usd = sum(c * v for c, v in tail_20) / len(tail_20)
        if adtv_20d_usd > 0:
            days_to_liquidate_10m = 10_000_000.0 / (0.10 * adtv_20d_usd)
            if adtv_20d_usd >= 100_000_000.0:
                liquidity_tier = "Deep Institutional Liquidity (ADTV >= $100M)"
            elif adtv_20d_usd >= 20_000_000.0:
                liquidity_tier = "Moderate Institutional Liquidity ($20M-$100M ADTV)"
            elif adtv_20d_usd >= 5_000_000.0:
                liquidity_tier = "Thin Liquidity ($5M-$20M ADTV — elevated impact cost)"
            else:
                liquidity_tier = "Illiquid / Micro-Liquidity (<$5M ADTV — high exit & squeeze hazard)"

    pct_from_high = None
    if price and high_52w and float(high_52w) > 0:
        pct_from_high = (float(price) - float(high_52w)) / float(high_52w)

    six_mo_return = None
    annualized_vol = None
    six_mo_vol = None
    max_drawdown_6m = None
    downside_vol_ann = None
    daily_skewness = None
    hist_cvar_95_daily = None
    if len(closes) >= 20:
        six_mo_return = (closes[-1] - closes[0]) / closes[0]
        running_peak = closes[0]
        max_dd = 0.0
        for c in closes:
            if c > running_peak:
                running_peak = c
            dd = (c - running_peak) / running_peak
            if dd < max_dd:
                max_dd = dd
        max_drawdown_6m = max_dd

        log_rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
        mean_r = sum(log_rets) / len(log_rets)
        var = sum((r - mean_r) ** 2 for r in log_rets) / max(1, len(log_rets) - 1)
        daily_vol = math.sqrt(var)
        annualized_vol = daily_vol * math.sqrt(252.0)
        six_mo_vol = daily_vol * math.sqrt(126.0)

        neg_rets = [r for r in log_rets if r < 0.0]
        if len(neg_rets) >= 5:
            downside_vol_ann = math.sqrt(sum(r * r for r in neg_rets) / len(log_rets)) * math.sqrt(252.0)
        if daily_vol > 1e-9:
            daily_skewness = sum(((r - mean_r) / daily_vol) ** 3 for r in log_rets) / len(log_rets)
        sorted_rets = sorted(log_rets)
        k_tail = max(1, int(math.floor(0.05 * len(sorted_rets))))
        hist_cvar_95_daily = sum(sorted_rets[:k_tail]) / k_tail

    return {
        "symbol": meta.get("symbol", ticker.upper()),
        "currency": meta.get("currency", "USD"),
        "exchange": meta.get("exchangeName", ""),
        "price": float(price) if price is not None else None,
        "fifty_two_week_high": float(high_52w) if high_52w is not None else None,
        "fifty_two_week_low": float(low_52w) if low_52w is not None else None,
        "pct_from_52w_high": pct_from_high,
        "six_month_return": six_mo_return,
        "annualized_vol": annualized_vol,
        "six_month_vol": six_mo_vol,
        "max_drawdown_6m": max_drawdown_6m,
        "downside_vol_ann": downside_vol_ann,
        "daily_skewness": daily_skewness,
        "hist_cvar_95_daily": hist_cvar_95_daily,
        "trading_days_sampled": len(closes),
        "adtv_20d_usd": adtv_20d_usd,
        "days_to_liquidate_10m": days_to_liquidate_10m,
        "liquidity_tier": liquidity_tier,
        "splits_up_to_cutoff": splits_up_to_cutoff,
        "post_asof_split_factor": post_asof_split_factor,
    }


def fetch_live_risk_free_rate(
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> float | None:
    """Fetch 10-Year US Treasury yield (^TNX) as decimal risk-free rate from Yahoo Finance."""
    url = "https://query1.finance.yahoo.com/v8/finance/chart/%5ETNX?range=5d&interval=1d"
    try:
        data = _http_get_json(
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            cache_dir=cache_dir,
            ttl_seconds=3600,
            use_cache=use_cache,
            is_sec=False,
        )
        results = data.get("chart", {}).get("result") or []
        if not results:
            return None
        res = results[0]
        val = (res.get("meta") or {}).get("regularMarketPrice")
        if val is None:
            closes = [
                float(c)
                for c in ((res.get("indicators", {}).get("quote") or [{}])[0].get("close") or [])
                if c is not None and float(c) > 0
            ]
            val = closes[-1] if closes else None
        if val is None:
            return None
        fval = float(val)
        if 0.5 <= fval <= 15.0:
            return fval / 100.0
    except Exception:
        return None
    return None


def fetch_dated_log_returns(
    ticker: str,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
    as_of_date: str | None = None,
) -> dict[str, float]:
    """Fetch 6-month daily dated log returns (bounded by as_of_date when supplied)."""
    sym = urllib.parse.quote(ticker.strip().upper().replace(".", "-"))
    as_of_dt = _parse_iso_date(as_of_date) if as_of_date else None
    if as_of_dt is not None:
        p1 = int(datetime.combine(as_of_dt - timedelta(days=190), datetime.min.time(), tzinfo=timezone.utc).timestamp())
        p2 = int(datetime.combine(as_of_dt + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc).timestamp())
        path_q = f"/v8/finance/chart/{sym}?period1={p1}&period2={p2}&interval=1d"
        ttl_s = 86400
    else:
        path_q = f"/v8/finance/chart/{sym}?range=6mo&interval=1d"
        ttl_s = 300
    data = _fetch_yahoo_chart_json(
        path_q,
        cache_dir=cache_dir,
        ttl_seconds=ttl_s,
        use_cache=use_cache,
    )
    results = data.get("chart", {}).get("result") or []
    if not results:
        return {}
    res = results[0]
    timestamps = res.get("timestamp") or []
    closes_raw = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    series: list[tuple[str, float]] = []
    for ts, close_val in zip(timestamps, closes_raw):
        if ts is None or close_val is None:
            continue
        c = float(close_val)
        if c <= 0.0:
            continue
        dt_obj = datetime.fromtimestamp(int(ts), tz=timezone.utc).date()
        if as_of_dt is not None and dt_obj > as_of_dt:
            continue
        series.append((dt_obj.strftime("%Y-%m-%d"), c))
    dated_returns: dict[str, float] = {}
    for i in range(1, len(series)):
        dt_i, c_i = series[i]
        _, c_prev = series[i - 1]
        if c_prev > 0.0:
            dated_returns[dt_i] = math.log(c_i / c_prev)
    return dated_returns


def filter_company_facts_as_of(company_facts: dict, as_of_date: str | None) -> dict:
    """Filter SEC companyfacts strictly to observations filed and ended on or before as_of_date."""
    if not as_of_date or not company_facts:
        return company_facts
    cutoff_dt = _parse_iso_date(as_of_date)
    if cutoff_dt is None:
        raise ValueError(f"Invalid --as-of date '{as_of_date}'; expected YYYY-MM-DD.")
    cutoff_str = cutoff_dt.isoformat()
    out_facts: dict = {}
    for tax, tax_dict in (company_facts.get("facts") or {}).items():
        if not isinstance(tax_dict, dict):
            continue
        out_tax: dict = {}
        for tag, tag_obj in tax_dict.items():
            if not isinstance(tag_obj, dict):
                continue
            out_units: dict = {}
            for unit_name, obs_list in (tag_obj.get("units") or {}).items():
                if not isinstance(obs_list, list):
                    continue
                kept = [
                    it
                    for it in obs_list
                    if isinstance(it, dict)
                    and (not it.get("filed") or str(it["filed"])[:10] <= cutoff_str)
                    and (not it.get("end") or str(it["end"])[:10] <= cutoff_str)
                ]
                if kept:
                    out_units[unit_name] = kept
            if out_units:
                new_tag = dict(tag_obj)
                new_tag["units"] = out_units
                out_tax[tag] = new_tag
        if out_tax:
            out_facts[tax] = out_tax
    res = dict(company_facts)
    res["facts"] = out_facts
    return res


def filter_submissions_as_of(submissions: dict, as_of_date: str | None) -> dict:
    """Filter SEC submissions parallel arrays to retain only filings dated on or before as_of_date."""
    if not as_of_date or not submissions:
        return submissions
    cutoff_dt = _parse_iso_date(as_of_date)
    if cutoff_dt is None:
        raise ValueError(f"Invalid --as-of date '{as_of_date}'; expected YYYY-MM-DD.")
    cutoff_str = cutoff_dt.isoformat()
    filings = submissions.get("filings") or {}
    rec = filings.get("recent") or {}
    dates = rec.get("filingDate") or []
    keep_idx = [i for i, d in enumerate(dates) if d and str(d)[:10] <= cutoff_str]
    new_rec: dict = {}
    n_dates = len(dates)
    for k, v in rec.items():
        if isinstance(v, list) and len(v) == n_dates:
            new_rec[k] = [v[i] for i in keep_idx]
        else:
            new_rec[k] = v
    new_filings = dict(filings)
    new_filings["recent"] = new_rec
    out = dict(submissions)
    out["filings"] = new_filings
    return out


def extract_company_metadata(submissions: dict, cik_info: dict) -> dict:
    """Build normalized company profile metadata from SEC submissions."""
    sic_raw = str(submissions.get("sic", "") or "").strip()
    sic_int = int(sic_raw) if sic_raw.isdigit() else None
    is_financial = sic_int is not None and 6000 <= sic_int <= 6999
    return {
        "ticker": cik_info["ticker"],
        "cik10": cik_info["cik10"],
        "cik_int": cik_info["cik_int"],
        "name": submissions.get("name") or cik_info.get("title") or cik_info["ticker"],
        "sic": sic_raw or None,
        "sic_int": sic_int,
        "sic_description": submissions.get("sicDescription") or "",
        "is_financial_sector": is_financial,
        "exchanges": submissions.get("exchanges") or [],
        "fiscal_year_end": submissions.get("fiscalYearEnd") or "",
        "state_of_incorp": submissions.get("stateOfIncorporation") or "",
    }


# Concept -> ordered (taxonomy, tag) tuples
FLOW_CONCEPT_TAGS: dict[str, list[tuple[str, str]]] = {
    "revenue": [
        ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
        ("us-gaap", "Revenues"),
        ("us-gaap", "SalesRevenueNet"),
        ("us-gaap", "RevenueFromContractWithCustomerIncludingAssessedTax"),
        ("us-gaap", "SalesRevenueGoodsNet"),
        ("us-gaap", "SalesRevenueServicesNet"),
        ("us-gaap", "RevenuesNetOfInterestExpense"),
    ],
    "cogs": [
        ("us-gaap", "CostOfGoodsAndServicesSold"),
        ("us-gaap", "CostOfRevenue"),
        ("us-gaap", "CostOfGoodsSold"),
        ("us-gaap", "CostOfServices"),
    ],
    "gross_profit": [("us-gaap", "GrossProfit")],
    "rd_expense": [
        ("us-gaap", "ResearchAndDevelopmentExpense"),
        ("us-gaap", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost"),
    ],
    "sga_expense": [("us-gaap", "SellingGeneralAndAdministrativeExpense")],
    "advertising_expense": [
        ("us-gaap", "AdvertisingExpense"),
        ("us-gaap", "MarketingAndAdvertisingExpense"),
    ],
    "sm_expense": [("us-gaap", "SellingAndMarketingExpense")],
    "ga_expense": [("us-gaap", "GeneralAndAdministrativeExpense")],
    "operating_income": [("us-gaap", "OperatingIncomeLoss")],
    "interest_expense": [
        ("us-gaap", "InterestExpense"),
        ("us-gaap", "InterestExpenseDebt"),
        ("us-gaap", "InterestExpenseNonoperating"),
        ("us-gaap", "InterestAndDebtExpense"),
        ("us-gaap", "InterestExpenseOperating"),
    ],
    "interest_income": [
        ("us-gaap", "InvestmentIncomeInterest"),
        ("us-gaap", "InterestIncomeOperating"),
        ("us-gaap", "InterestIncomeOther"),
        ("us-gaap", "InterestAndDividendIncomeOperating"),
        ("us-gaap", "InterestIncomeDomesticDeposits"),
    ],
    "pretax_income": [
        ("us-gaap", "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"),
        ("us-gaap", "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"),
    ],
    "tax_expense": [("us-gaap", "IncomeTaxExpenseBenefit")],
    "dta_val_allowance_change": [("us-gaap", "ValuationAllowanceDeferredTaxAssetChangeInAmount")],
    "net_income": [
        ("us-gaap", "NetIncomeLoss"),
        ("us-gaap", "NetIncomeLossAvailableToCommonStockholdersBasic"),
        ("us-gaap", "ProfitLoss"),
    ],
    "da": [
        ("us-gaap", "DepreciationAndAmortization"),
        ("us-gaap", "DepreciationDepletionAndAmortization"),
        ("us-gaap", "Depreciation"),
    ],
    "sbc": [
        ("us-gaap", "ShareBasedCompensation"),
        ("us-gaap", "AllocatedShareBasedCompensationExpense"),
    ],
    "ocf": [
        ("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
        ("us-gaap", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
    ],
    "cfi": [
        ("us-gaap", "NetCashProvidedByUsedInInvestingActivities"),
        ("us-gaap", "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations"),
    ],
    "comprehensive_income": [
        ("us-gaap", "ComprehensiveIncomeNetOfTax"),
        ("us-gaap", "ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest"),
    ],
    "capex": [
        ("us-gaap", "PaymentsToAcquirePropertyPlantAndEquipment"),
        ("us-gaap", "PaymentsToAcquireProductiveAssets"),
        ("us-gaap", "CapitalExpendituresIncurredButNotYetPaid"),
    ],
    "dividends_paid": [
        ("us-gaap", "PaymentsOfDividends"),
        ("us-gaap", "PaymentsOfDividendsCommonStock"),
    ],
    "buybacks": [("us-gaap", "PaymentsForRepurchaseOfCommonStock")],
    "debt_issuance": [
        ("us-gaap", "ProceedsFromIssuanceOfDebt"),
        ("us-gaap", "ProceedsFromIssuanceOfLongTermDebt"),
    ],
    "debt_repayment": [
        ("us-gaap", "RepaymentsOfDebt"),
        ("us-gaap", "RepaymentsOfLongTermDebt"),
    ],
    "equity_issuance": [
        ("us-gaap", "ProceedsFromIssuanceOfCommonStock"),
        ("us-gaap", "ProceedsFromIssuanceInitialPublicOffering"),
        ("us-gaap", "ProceedsFromStockOptionsExercised"),
    ],
    "restructuring": [
        ("us-gaap", "RestructuringCharges"),
        ("us-gaap", "RestructuringSettlementAndImpairmentProvisions"),
    ],
    "impairment": [
        ("us-gaap", "AssetImpairmentCharges"),
        ("us-gaap", "GoodwillImpairmentLoss"),
        ("us-gaap", "ImpairmentOfLongLivedAssetsHeldForUse"),
        ("us-gaap", "InventoryWriteDown"),
    ],
    "investment_gains": [
        ("us-gaap", "GainLossOnInvestments"),
        ("us-gaap", "MarketableSecuritiesUnrealizedGainLoss"),
        ("us-gaap", "MarketableSecuritiesGainLoss"),
    ],
    "related_party_rev": [("us-gaap", "RevenueFromRelatedParties")],
    "software_amortization": [
        ("us-gaap", "CapitalizedComputerSoftwareAmortization1"),
        ("us-gaap", "CapitalizedComputerSoftwareAmortization"),
    ],
    "allowance_provision": [("us-gaap", "ProvisionForDoubtfulAccounts")],
    "net_interest_income": [
        ("us-gaap", "InterestIncomeExpenseNet"),
        ("us-gaap", "InterestIncomeExpenseAfterProvisionForLoanLoss"),
    ],
    "credit_loss_provision": [
        ("us-gaap", "ProvisionForLoanLossesExpensed"),
        ("us-gaap", "ProvisionForLoanLeaseAndOtherLosses"),
        ("us-gaap", "ProvisionForCreditLosses"),
    ],
    "real_estate_da": [
        ("us-gaap", "RealEstateDepreciationAndAmortization"),
        ("us-gaap", "DepreciationDepletionAndAmortization"),
        ("us-gaap", "DepreciationAndAmortization"),
    ],
    "gain_on_real_estate_sale": [
        ("us-gaap", "GainsLossesOnSalesOfInvestmentRealEstate"),
        ("us-gaap", "GainLossOnSaleOfProperties"),
    ],
    "shares_diluted": [("us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding")],
    "shares_basic": [("us-gaap", "WeightedAverageNumberOfSharesOutstandingBasic")],
}

INSTANT_CONCEPT_TAGS: dict[str, list[tuple[str, str]]] = {
    "cash_equiv": [
        ("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
        ("us-gaap", "Cash"),
    ],
    "cash_and_st": [("us-gaap", "CashCashEquivalentsAndShortTermInvestments")],
    "st_investments": [
        ("us-gaap", "ShortTermInvestments"),
        ("us-gaap", "MarketableSecuritiesCurrent"),
        ("us-gaap", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"),
    ],
    "lt_investments": [
        ("us-gaap", "MarketableSecuritiesNoncurrent"),
        ("us-gaap", "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent"),
        ("us-gaap", "LongTermInvestments"),
    ],
    "receivables": [
        ("us-gaap", "AccountsReceivableNetCurrent"),
        ("us-gaap", "ReceivablesNetCurrent"),
    ],
    "related_party_ar": [
        ("us-gaap", "AccountsReceivableRelatedPartiesCurrent"),
        ("us-gaap", "DueFromRelatedPartiesCurrent"),
    ],
    "unbilled_ar": [
        ("us-gaap", "UnbilledReceivablesCurrent"),
        ("us-gaap", "UnbilledContractsReceivable"),
        ("us-gaap", "ContractWithCustomerAssetNetCurrent"),
    ],
    "afs_debt_securities": [
        ("us-gaap", "AvailableForSaleSecuritiesDebtSecurities"),
        ("us-gaap", "MarketableSecurities"),
    ],
    "prepaid_other_ca": [
        ("us-gaap", "PrepaidExpenseAndOtherAssetsCurrent"),
        ("us-gaap", "OtherAssetsCurrent"),
        ("us-gaap", "PrepaidExpenseCurrent"),
    ],
    "inventory": [
        ("us-gaap", "InventoryNet"),
        ("us-gaap", "InventoryFinishedGoodsNetOfReserves"),
    ],
    "inv_raw": [
        ("us-gaap", "InventoryRawMaterialsNetOfReserves"),
        ("us-gaap", "InventoryRawMaterials"),
    ],
    "inv_wip": [
        ("us-gaap", "InventoryWorkInProcessNetOfReserves"),
        ("us-gaap", "InventoryWorkInProcess"),
    ],
    "inv_finished": [
        ("us-gaap", "InventoryFinishedGoodsNetOfReserves"),
        ("us-gaap", "InventoryFinishedGoods"),
    ],
    "lifo_reserve": [("us-gaap", "InventoryLIFOReserve")],
    "dta_val_allowance": [("us-gaap", "DeferredTaxAssetsValuationAllowance")],
    "bad_debt_allowance": [
        ("us-gaap", "AllowanceForDoubtfulAccountsReceivableCurrent"),
        ("us-gaap", "AllowanceForDoubtfulAccountsReceivable"),
    ],
    "current_assets": [("us-gaap", "AssetsCurrent")],
    "ppe_gross": [("us-gaap", "PropertyPlantAndEquipmentGross")],
    "ppe_net": [("us-gaap", "PropertyPlantAndEquipmentNet")],
    "cap_software": [("us-gaap", "CapitalizedComputerSoftwareNet")],
    "cap_contract_cost": [
        ("us-gaap", "CapitalizedContractCostNetCurrent"),
        ("us-gaap", "CapitalizedContractCostNet"),
    ],
    "cap_contract_cost_nc": [("us-gaap", "CapitalizedContractCostNetNoncurrent")],
    "nonmarketable_equity": [
        ("us-gaap", "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount"),
        ("us-gaap", "EquitySecuritiesFVNINoncurrent"),
    ],
    "purchase_obligations": [
        ("us-gaap", "UnrecordedUnconditionalPurchaseObligationBalanceSheetAmount"),
        ("us-gaap", "PurchaseObligation"),
    ],
    "rpo": [("us-gaap", "RevenueRemainingPerformanceObligation")],
    "loans_net": [
        ("us-gaap", "LoansAndLeasesReceivableNetReportedAmount"),
        ("us-gaap", "FinancingReceivableExcludingAccruedInterestAfterAllowanceForCreditLoss"),
        ("us-gaap", "LoansReceivableHeldForSaleNetNotPartOfDisposalGroup"),
    ],
    "deposits": [
        ("us-gaap", "Deposits"),
        ("us-gaap", "DepositsDomestic"),
    ],
    "reit_notes_payable": [
        ("us-gaap", "NotesPayable"),
        ("us-gaap", "SeniorNotes"),
        ("us-gaap", "UnsecuredDebt"),
    ],
    "reit_loans_payable": [("us-gaap", "LoansPayable")],
    "reit_secured_debt": [
        ("us-gaap", "SecuredDebt"),
        ("us-gaap", "MortgagesPayable"),
    ],
    "goodwill": [("us-gaap", "Goodwill")],
    "intangibles": [
        ("us-gaap", "IntangibleAssetsNetExcludingGoodwill"),
        ("us-gaap", "FiniteLivedIntangibleAssetsNet"),
    ],
    "total_assets": [("us-gaap", "Assets")],
    "accounts_payable": [("us-gaap", "AccountsPayableCurrent")],
    "deferred_rev_curr": [
        ("us-gaap", "ContractWithCustomerLiabilityCurrent"),
        ("us-gaap", "DeferredRevenueCurrent"),
    ],
    "deferred_rev_noncurr": [
        ("us-gaap", "ContractWithCustomerLiabilityNoncurrent"),
        ("us-gaap", "DeferredRevenueNoncurrent"),
    ],
    "current_liabilities": [("us-gaap", "LiabilitiesCurrent")],
    "total_liabilities": [("us-gaap", "Liabilities")],
    "debt_current_combo": [
        ("us-gaap", "DebtCurrent"),
        ("us-gaap", "LongTermDebtAndCapitalLeaseObligationsCurrent"),
    ],
    "st_borrowings": [
        ("us-gaap", "ShortTermBorrowings"),
        ("us-gaap", "CommercialPaper"),
        ("us-gaap", "NotesPayableCurrent"),
    ],
    "lt_debt_current": [("us-gaap", "LongTermDebtCurrent")],
    "lt_debt_noncurr": [
        ("us-gaap", "LongTermDebtNoncurrent"),
        ("us-gaap", "LongTermDebtAndCapitalLeaseObligations"),
        ("us-gaap", "LongTermDebt"),
        ("us-gaap", "ConvertibleLongTermNotesPayable"),
    ],
    "debt_combined": [("us-gaap", "DebtLongtermAndShorttermCombinedAmount")],
    "convertible_debt": [
        ("us-gaap", "ConvertibleDebt"),
        ("us-gaap", "ConvertibleDebtNoncurrent"),
        ("us-gaap", "ConvertibleNotesPayable"),
        ("us-gaap", "ConvertibleLongTermNotesPayable"),
        ("us-gaap", "ConvertibleSeniorNotes"),
    ],
    "op_lease_curr": [("us-gaap", "OperatingLeaseLiabilityCurrent")],
    "op_lease_noncurr": [("us-gaap", "OperatingLeaseLiabilityNoncurrent")],
    "op_lease_total": [("us-gaap", "OperatingLeaseLiability")],
    "op_lease_payments_due": [("us-gaap", "LesseeOperatingLeaseLiabilityPaymentsDue")],
    "preferred_stock": [
        ("us-gaap", "PreferredStockValue"),
        ("us-gaap", "TemporaryEquityCarryingAmountAttributableToParent"),
    ],
    "retained_earnings": [("us-gaap", "RetainedEarningsAccumulatedDeficit")],
    "aoci": [("us-gaap", "AccumulatedOtherComprehensiveIncomeLossNetOfTax")],
    "pension_funded_status": [
        ("us-gaap", "DefinedBenefitPlanFundedStatusOfPlan"),
        ("us-gaap", "PensionAndOtherPostretirementDefinedBenefitPlansLiabilitiesNoncurrent"),
    ],
    "equity": [
        ("us-gaap", "StockholdersEquity"),
        ("us-gaap", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
    ],
    "shares_outstanding_bs": [
        ("dei", "EntityCommonStockSharesOutstanding"),
        ("us-gaap", "CommonStockSharesOutstanding"),
    ],
    "employee_count": [
        ("dei", "EntityNumberOfEmployees"),
        ("us-gaap", "NumberOfEmployees"),
    ],
}


def _select_unit(
    units_dict: dict,
    preferred_unit: str | None,
    strict_unit: bool = False,
) -> tuple[str | None, list[dict]]:
    if not units_dict:
        return None, []
    if preferred_unit:
        if preferred_unit in units_dict:
            return preferred_unit, units_dict[preferred_unit]
        if strict_unit:
            return None, []
    if "USD" in units_dict:
        return "USD", units_dict["USD"]
    if "shares" in units_dict:
        return "shares", units_dict["shares"]
    first_key = sorted(units_dict.keys())[0]
    return first_key, units_dict[first_key]


def _pick_tag_records(
    facts_root: dict,
    tax: str,
    tag: str,
    is_flow: bool,
    preferred_unit: str | None,
    strict_unit: bool = False,
) -> tuple[str | None, dict[str, dict], list[dict]]:
    """Extract period-end keyed latest annual observations plus stealth restatement diffs."""
    tag_obj = facts_root.get(tax, {}).get(tag)
    if not tag_obj:
        return None, {}, []
    unit_name, obs_list = _select_unit(tag_obj.get("units", {}), preferred_unit, strict_unit=strict_unit)
    if not obs_list:
        return None, {}, []

    by_end: dict[str, list[dict]] = {}
    for item in obs_list:
        form = str(item.get("form", "")).upper()
        if form not in ANNUAL_FORMS:
            continue
        end_str = item.get("end")
        end_dt = _parse_iso_date(end_str)
        if end_dt is None:
            continue
        if is_flow:
            start_dt = _parse_iso_date(item.get("start"))
            if start_dt is None:
                continue
            days = (end_dt - start_dt).days
            if days < 330 or days > 385:
                continue
        else:
            if item.get("start"):
                # Instant facts typically omit start date
                continue
        val = item.get("val")
        if val is None:
            continue
        by_end.setdefault(end_str, []).append(item)

    selected: dict[str, dict] = {}
    restatements: list[dict] = []
    for end_str, items in by_end.items():
        # Sort ascending by filed date, preferring /A if identical filed date
        items_sorted = sorted(
            items,
            key=lambda x: (str(x.get("filed", "")), 1 if "/A" in str(x.get("form", "")) else 0),
        )
        latest = items_sorted[-1]
        selected[end_str] = {
            "val": float(latest["val"]),
            "filed": str(latest.get("filed", "")),
            "form": str(latest.get("form", "")),
            "tag": f"{tax}:{tag}",
            "unit": unit_name,
        }
        if len(items_sorted) >= 2:
            earliest_val = float(items_sorted[0]["val"])
            latest_val = float(latest["val"])
            denom = max(abs(earliest_val), 1.0)
            pct_diff = (latest_val - earliest_val) / denom
            if abs(earliest_val) > 1e-6 and abs(pct_diff) > 0.01:
                restatements.append(
                    {
                        "concept_tag": f"{tax}:{tag}",
                        "period_end": end_str,
                        "prior_val": earliest_val,
                        "prior_filed": str(items_sorted[0].get("filed", "")),
                        "latest_val": latest_val,
                        "latest_filed": str(latest.get("filed", "")),
                        "pct_change": pct_diff,
                    }
                )
    return unit_name, selected, restatements


def _cluster_period_ends(anchor_dates: list[str], tol_days: int = 15) -> list[str]:
    """Deduplicate fiscal year-end anchor dates within +/-15 days (e.g., 52/53 week FY)."""
    sorted_dates = sorted({_parse_iso_date(d) for d in anchor_dates if _parse_iso_date(d)})
    clusters: list[date] = []
    for dt in sorted_dates:
        if clusters and (dt - clusters[-1]).days <= tol_days:
            # Keep the more recent aligned anchor if within same fiscal year window
            clusters[-1] = dt
        else:
            clusters.append(dt)
    return [d.isoformat() for d in clusters]


def _closest_match(target_end: str, candidates: dict[str, dict], tol_days: int = 15) -> dict | None:
    if target_end in candidates:
        return candidates[target_end]
    target_dt = _parse_iso_date(target_end)
    if target_dt is None:
        return None
    best_diff = tol_days + 1
    best_rec = None
    for cand_str, rec in candidates.items():
        cand_dt = _parse_iso_date(cand_str)
        if cand_dt is None:
            continue
        diff = abs((cand_dt - target_dt).days)
        if diff <= tol_days and diff < best_diff:
            best_diff = diff
            best_rec = rec
    return best_rec


def _latest_any_filing_shares(
    facts_root: dict,
    latest_period_end: str | None = None,
) -> dict | None:
    """Return most recent common shares outstanding across 10-K/10-Q/20-F with typo-anomaly guard."""
    candidates: list[tuple[str, str, int, float, str]] = []
    priority_tags = [
        (3, "dei", "EntityCommonStockSharesOutstanding"),
        (2, "us-gaap", "CommonStockSharesOutstanding"),
        (1, "us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding"),
    ]
    diluted_latest: float | None = None
    for prio, tax, tag in priority_tags:
        tag_obj = facts_root.get(tax, {}).get(tag)
        if not tag_obj:
            continue
        _, obs = _select_unit(tag_obj.get("units", {}), "shares")
        for item in obs:
            form = str(item.get("form", "")).upper()
            if form not in QUARTERLY_OR_ANNUAL_FORMS:
                continue
            val = item.get("val")
            end_str = str(item.get("end", ""))
            filed_str = str(item.get("filed", ""))
            if val and float(val) > 0 and end_str:
                fval = float(val)
                candidates.append((filed_str, end_str, prio, fval, f"{tax}:{tag} ({form})"))
    if not candidates:
        return None

    # Discard unscaled in-millions/thousands share tags when full split-adjusted unit counts exist
    if max(c[3] for c in candidates) >= 1_000_000:
        scaled_cands = [c for c in candidates if c[3] >= 100_000]
        if scaled_cands:
            candidates = scaled_cands

    # Compute latest diluted share count cleanly from scaled candidates only
    diluted_latest = None
    dil_cands = [c for c in candidates if "WeightedAverageNumberOfDilutedSharesOutstanding" in c[4]]
    if dil_cands:
        dil_cands.sort(key=lambda x: (x[0], x[1]))
        diluted_latest = dil_cands[-1][3]

    candidates.sort(key=lambda x: (x[0], x[1], x[2]))
    chosen = candidates[-1]
    shares_warning = None

    # Compare chosen share count against diluted baseline (or same-filing non-DEI GAAP share counts if diluted is missing)
    baseline = diluted_latest
    same_filing_gaap = [
        c for c in candidates if c[0] == chosen[0] and c[2] < chosen[2]
    ]
    if (baseline is None or baseline <= 0) and same_filing_gaap:
        same_filing_gaap.sort(key=lambda x: (x[2], abs(x[3])), reverse=True)
        baseline = same_filing_gaap[0][3]

    if baseline and baseline > 0:
        ratio = chosen[3] / baseline
        if ratio < 0.25 or ratio > 4.0:
            # Prefer same-filing fallback closest to baseline (catches 10x XBRL missing-digit typos in dei)
            same_window = [
                c for c in candidates if c[0] == chosen[0] and 0.4 <= (c[3] / baseline) <= 1.5
            ]
            if same_window:
                same_window.sort(key=lambda x: abs(x[3] - baseline))
                alt = same_window[0]
                shares_warning = (
                    f"Share-count outlier corrected: {chosen[4]} reported {chosen[3]:,.0f} vs "
                    f"baseline {baseline:,.0f}; switched to {alt[4]} ({alt[3]:,.0f})."
                )
                chosen = alt
            else:
                shares_warning = (
                    f"Share-count anomaly warning: {chosen[4]} ({chosen[3]:,.0f}) diverges sharply from "
                    f"baseline shares ({baseline:,.0f})."
                )

    filed_str, end_str, _prio, val, src = chosen
    if latest_period_end:
        fy_dt = _parse_iso_date(latest_period_end)
        sh_dt = _parse_iso_date(end_str)
        if fy_dt is not None and sh_dt is not None and (fy_dt - sh_dt).days > 540:
            return {
                "val": None,
                "end": end_str,
                "filed": filed_str,
                "source": src,
                "stale_shares_rejected": True,
                "shares_warning": (
                    f"Stale/dimensional share count rejected: latest undimensioned XBRL share tag {src} ended {end_str} "
                    f"(>540d before FY end {latest_period_end}). Dual-class or dimensional issuers omit consolidated "
                    "per-class shares from SEC companyfacts; Market Cap & per-share anchors disabled."
                ),
            }
    return {"val": val, "end": end_str, "filed": filed_str, "source": src, "shares_warning": shares_warning}


def _determine_locked_monetary_unit(facts_root: dict) -> tuple[str, bool]:
    """Select one strict monetary currency consistently across all annual concepts (no CNY/USD mixing)."""
    usd_core_ends: set[str] = set()
    usd_tag_end_count = 0
    alt_counts: dict[str, int] = {}
    alt_tag_end_counts: dict[str, int] = {}
    core_checks = [
        FLOW_CONCEPT_TAGS["revenue"],
        FLOW_CONCEPT_TAGS["net_income"],
        INSTANT_CONCEPT_TAGS["total_assets"],
        INSTANT_CONCEPT_TAGS["equity"],
    ]
    for tags in core_checks:
        for tax, tag in tags:
            tag_obj = facts_root.get(tax, {}).get(tag)
            if not tag_obj:
                continue
            units_dict = tag_obj.get("units", {})
            for unit_name, obs_list in units_dict.items():
                if unit_name in {"shares", "pure"}:
                    continue
                annual_ends = {
                    str(it.get("end", ""))
                    for it in obs_list
                    if str(it.get("form", "")).upper() in ANNUAL_FORMS and it.get("end")
                }
                if not annual_ends:
                    continue
                if unit_name == "USD":
                    usd_core_ends.update(annual_ends)
                    usd_tag_end_count += len(annual_ends)
                else:
                    alt_counts[unit_name] = max(alt_counts.get(unit_name, 0), len(annual_ends))
                    alt_tag_end_counts[unit_name] = alt_tag_end_counts.get(unit_name, 0) + len(annual_ends)
    if len(usd_core_ends) >= 2:
        return "USD", bool(alt_counts)
    if usd_core_ends and usd_tag_end_count >= max(alt_tag_end_counts.values(), default=0):
        return "USD", bool(alt_counts)
    if alt_counts:
        dom = max(alt_counts.items(), key=lambda x: x[1])[0]
        return dom, True
    return "USD", False


def extract_annual_series(company_facts: dict, max_years: int = 8) -> dict:
    """Extract normalized, restatement-aware, single-currency annual financial records per fiscal year."""
    facts_root = company_facts.get("facts", {})
    locked_unit, has_foreign_currency = _determine_locked_monetary_unit(facts_root)
    anchor_candidates: list[str] = []

    # Collect fiscal year anchors strictly in locked monetary currency
    for tags, is_flow in [
        (FLOW_CONCEPT_TAGS["revenue"], True),
        (FLOW_CONCEPT_TAGS["net_income"], True),
        (INSTANT_CONCEPT_TAGS["total_assets"], False),
    ]:
        for tax, tag in tags:
            _, recs, _ = _pick_tag_records(
                facts_root, tax, tag, is_flow=is_flow, preferred_unit=locked_unit, strict_unit=True
            )
            anchor_candidates.extend(recs.keys())

    fy_ends = _cluster_period_ends(anchor_candidates, tol_days=15)
    if max_years and len(fy_ends) > max_years:
        fy_ends = fy_ends[-max_years:]

    # Build lookup tables per concept strictly enforcing single monetary currency
    concept_tables: dict[str, list[tuple[str, dict[str, dict]]]] = {}
    restatement_map: dict[tuple[str, str, str], dict] = {}
    observed_forms: set[str] = set()

    for is_flow, mapping in [(True, FLOW_CONCEPT_TAGS), (False, INSTANT_CONCEPT_TAGS)]:
        for concept, tags in mapping.items():
            if concept == "employee_count":
                pref_unit = None
                strict_unit = False
            elif "shares" in concept:
                pref_unit = "shares"
                strict_unit = True
            else:
                pref_unit = locked_unit
                strict_unit = True
            tag_list = []
            for tax, tag in tags:
                unit_name, recs, rdiffs = _pick_tag_records(
                    facts_root,
                    tax,
                    tag,
                    is_flow=is_flow,
                    preferred_unit=pref_unit,
                    strict_unit=strict_unit,
                )
                if recs:
                    tag_list.append((f"{tax}:{tag}", recs))
                    for item in recs.values():
                        if item.get("form"):
                            observed_forms.add(item["form"])
                for rd in rdiffs:
                    if unit_name == locked_unit and "Shares" not in tag and concept != "employee_count":
                        restatement_map[(rd["concept_tag"], rd["period_end"], rd["latest_filed"])] = rd
            concept_tables[concept] = tag_list

    annual_records: list[dict] = []
    for fy_end in fy_ends:
        rec: dict = {"period_end": fy_end, "fiscal_year": int(fy_end[:4]), "_provenance": {}}
        for concept, tag_list in concept_tables.items():
            matched = None
            for _tag_name, cand_map in tag_list:
                matched = _closest_match(fy_end, cand_map, tol_days=15)
                if matched is not None:
                    break
            if matched is not None:
                rec[concept] = matched["val"]
                rec["_provenance"][concept] = matched["tag"]
            else:
                rec[concept] = None

        # Composite fallbacks without silent double-counting
        if rec.get("sga_expense") is None:
            sm = rec.get("sm_expense")
            ga = rec.get("ga_expense")
            if sm is not None or ga is not None:
                rec["sga_expense"] = (sm or 0.0) + (ga or 0.0)
                rec["_provenance"]["sga_expense"] = "composite:sm_expense+ga_expense"

        if rec.get("gross_profit") is None and rec.get("revenue") is not None and rec.get("cogs") is not None:
            rec["gross_profit"] = rec["revenue"] - rec["cogs"]
            rec["_provenance"]["gross_profit"] = "derived:revenue-cogs"

        if rec.get("pretax_income") is None and rec.get("net_income") is not None and rec.get("tax_expense") is not None:
            rec["pretax_income"] = float(rec["net_income"]) + float(rec["tax_expense"])
            rec["_provenance"]["pretax_income"] = "derived:net_income+tax_expense"

        # Deduplicate Cash & ST Investments safely (recover residual current marketable securities if dropped from companyfacts)
        cash_eq = rec.get("cash_equiv")
        cash_st = rec.get("cash_and_st")
        st_inv = rec.get("st_investments")
        if (
            st_inv is None
            and cash_eq is not None
            and cash_st is None
            and rec.get("current_assets") is not None
            and rec.get("prepaid_other_ca") is not None
            and (
                (annual_records and annual_records[-1].get("st_investments_clean", 0.0) > 0)
                or rec.get("afs_debt_securities") is not None
            )
        ):
            residual_ca = rec["current_assets"] - (
                cash_eq
                + (rec.get("receivables") or 0.0)
                + (rec.get("inventory") or 0.0)
                + (rec.get("related_party_ar") or 0.0)
                + (rec.get("unbilled_ar") or 0.0)
                + rec["prepaid_other_ca"]
            )
            if residual_ca > 0:
                st_inv = residual_ca
                rec["_provenance"]["st_investments_clean"] = "inferred:current_assets_residual"

        if cash_eq is not None and st_inv is not None:
            rec["cash"] = cash_eq
            rec["st_investments_clean"] = st_inv
            rec["financial_assets"] = cash_eq + st_inv
        elif cash_eq is not None and cash_st is not None and cash_st >= cash_eq:
            rec["cash"] = cash_eq
            rec["st_investments_clean"] = cash_st - cash_eq
            rec["financial_assets"] = cash_st
        elif cash_eq is not None:
            rec["cash"] = cash_eq
            rec["st_investments_clean"] = 0.0
            rec["financial_assets"] = cash_eq
        elif cash_st is not None:
            rec["cash"] = cash_st
            rec["st_investments_clean"] = 0.0
            rec["financial_assets"] = cash_st
        else:
            rec["cash"] = 0.0
            rec["st_investments_clean"] = 0.0
            rec["financial_assets"] = 0.0

        # Deduplicate Short-Term & Long-Term Debt safely
        debt_curr_combo = rec.get("debt_current_combo")
        st_borr = rec.get("st_borrowings")
        lt_debt_curr = rec.get("lt_debt_current")
        if debt_curr_combo is not None:
            st_debt_clean = debt_curr_combo
        elif st_borr is not None or lt_debt_curr is not None:
            st_debt_clean = (st_borr or 0.0) + (lt_debt_curr or 0.0)
        else:
            st_debt_clean = 0.0

        lt_debt_nc = rec.get("lt_debt_noncurr")
        debt_combo_all = rec.get("debt_combined")
        lt_tag = rec["_provenance"].get("lt_debt_noncurr", "")
        if lt_debt_nc is not None:
            if lt_tag.endswith(":LongTermDebt") and st_debt_clean > 0 and debt_combo_all is None:
                # Some filers report LongTermDebt net of current; check against total_liabilities sanity
                lt_debt_clean = lt_debt_nc
            else:
                lt_debt_clean = lt_debt_nc
        elif debt_combo_all is not None:
            lt_debt_clean = max(0.0, debt_combo_all - st_debt_clean)
        else:
            lt_debt_clean = 0.0

        rec["st_debt_clean"] = st_debt_clean
        rec["lt_debt_clean"] = lt_debt_clean
        rec["total_debt"] = st_debt_clean + lt_debt_clean
        rec["deferred_revenue_total"] = (rec.get("deferred_rev_curr") or 0.0) + (
            rec.get("deferred_rev_noncurr") or 0.0
        )
        op_curr = rec.get("op_lease_curr")
        op_nc = rec.get("op_lease_noncurr")
        if op_curr is not None or op_nc is not None:
            rec["operating_lease_liability"] = (op_curr or 0.0) + (op_nc or 0.0)
            rec["operating_lease_basis"] = "balance_sheet_curr_plus_noncurr"
        elif rec.get("op_lease_total") is not None:
            rec["operating_lease_liability"] = rec["op_lease_total"]
            rec["operating_lease_basis"] = "balance_sheet_total"
        elif rec.get("op_lease_payments_due") is not None:
            rec["operating_lease_liability"] = rec["op_lease_payments_due"]
            rec["operating_lease_basis"] = "undiscounted_maturity_schedule"
        else:
            rec["operating_lease_liability"] = 0.0
            rec["operating_lease_basis"] = "none"

        cc_curr = rec.get("cap_contract_cost")
        cc_nc = rec.get("cap_contract_cost_nc")
        if cc_curr is not None or cc_nc is not None:
            rec["cap_contract_cost_total"] = (cc_curr or 0.0) + (cc_nc or 0.0)
        else:
            rec["cap_contract_cost_total"] = None

        annual_records.append(rec)

    # Filter out incomplete shell years with neither revenue nor assets
    annual_records = [
        r for r in annual_records if r.get("revenue") is not None or r.get("total_assets") is not None
    ]

    # Sort restatements newest period first, filtering to key concepts in extracted period
    valid_periods = {r["period_end"] for r in annual_records}
    restatement_diffs = sorted(
        [rd for rd in restatement_map.values() if rd["period_end"] in valid_periods],
        key=lambda x: (x["period_end"], abs(x["pct_change"])),
        reverse=True,
    )

    is_foreign_20f = any("20-F" in f for f in observed_forms) and "10-K" not in observed_forms
    latest_period_end = annual_records[-1]["period_end"] if annual_records else None
    latest_shares = _latest_any_filing_shares(facts_root, latest_period_end=latest_period_end)
    currency_warning = None
    if locked_unit != "USD":
        currency_warning = (
            f"Locked strictly to non-USD reporting currency ({locked_unit}); do not compare unadjusted against USD share price."
        )
    elif is_foreign_20f:
        currency_warning = (
            "Foreign 20-F filer: XBRL financials use USD convenience translation while shares are typically ordinary shares "
            "(verify ADS conversion ratio before relying on Market Cap or per-share anchors)."
        )
    if latest_shares and latest_shares.get("shares_warning"):
        warn_extra = latest_shares["shares_warning"]
        currency_warning = f"{currency_warning} {warn_extra}".strip() if currency_warning else warn_extra

    ttm_snapshot = extract_ttm_snapshot(facts_root, annual_records, locked_unit=locked_unit)
    q4_share_info = extract_q4_revenue_shares(facts_root, annual_records, locked_unit=locked_unit)
    quarterly_traj = extract_quarterly_trajectory(facts_root, annual_records, locked_unit=locked_unit)
    debt_wall = extract_debt_maturity_wall(facts_root, annual_records, locked_unit=locked_unit)

    return {
        "annual": annual_records,
        "latest_shares": latest_shares,
        "restatement_diffs": restatement_diffs,
        "currencies": [locked_unit],
        "has_foreign_currency": has_foreign_currency,
        "is_foreign_20f": is_foreign_20f,
        "currency_warning": currency_warning,
        "ttm": ttm_snapshot,
        "q4_seasonality": q4_share_info,
        "quarterly_trajectory": quarterly_traj,
        "debt_maturity_wall": debt_wall,
    }


def _pick_quarterly_or_ytd_map(
    facts_root: dict,
    tags: list[tuple[str, str]],
    unit: str,
    min_days: int,
    max_days: int,
    min_end_str: str | None = None,
) -> dict[tuple[str, int], float]:
    """Build {(end_date, approx_duration_days): val} from 10-Q/10-K flows using latest filed record."""
    raw_hits: dict[tuple[str, str], tuple[str, float]] = {}
    for tax, tag in reversed(tags):
        tag_obj = facts_root.get(tax, {}).get(tag)
        if not tag_obj:
            continue
        _, obs = _select_unit(tag_obj.get("units", {}), unit, strict_unit=True)
        for item in obs:
            form = str(item.get("form", "")).upper()
            if form not in QUARTERLY_OR_ANNUAL_FORMS:
                continue
            end_str = item.get("end")
            start_str = item.get("start")
            val = item.get("val")
            if not end_str or not start_str or val is None:
                continue
            if min_end_str and end_str <= min_end_str:
                continue
            e_dt = _parse_iso_date(end_str)
            s_dt = _parse_iso_date(start_str)
            if e_dt is None or s_dt is None:
                continue
            days = (e_dt - s_dt).days
            if min_days <= days <= max_days:
                filed = str(item.get("filed", ""))
                key = (start_str, end_str)
                prev = raw_hits.get(key)
                if prev is None or filed >= prev[0]:
                    raw_hits[key] = (filed, float(val))
    out: dict[tuple[str, int], float] = {}
    for (s_str, e_str), (_filed, val) in raw_hits.items():
        e_dt = _parse_iso_date(e_str)
        s_dt = _parse_iso_date(s_str)
        if e_dt and s_dt:
            out[(e_str, (e_dt - s_dt).days)] = val
    return out


def extract_ttm_snapshot(
    facts_root: dict,
    annual_records: list[dict],
    locked_unit: str = "USD",
) -> dict:
    """Compute exact Trailing-Twelve-Months (FY + Current_YTD - Prior_YTD) & latest 10-Q balance sheet."""
    if not annual_records:
        return {"available": False, "reason": "No annual baseline available."}
    latest_fy = annual_records[-1]
    fy_end_str = latest_fy["period_end"]
    fy_end_dt = _parse_iso_date(fy_end_str)
    if fy_end_dt is None:
        return {"available": False, "reason": "Invalid fiscal year end."}

    # Locate newest 10-Q revenue end date strictly after latest FY end (+45 days)
    min_q_end = (fy_end_dt + timedelta(days=45)).isoformat()
    rev_q_map = _pick_quarterly_or_ytd_map(
        facts_root, FLOW_CONCEPT_TAGS["revenue"], locked_unit, 70, 295, min_end_str=min_q_end
    )
    if not rev_q_map:
        return {"available": False, "reason": "No 10-Q filings newer than latest annual period."}

    latest_q_end_str = max(end for end, _days in rev_q_map.keys())
    latest_q_dt = _parse_iso_date(latest_q_end_str)
    if latest_q_dt is None:
        return {"available": False, "reason": "Invalid 10-Q end date."}

    # Pick YTD duration matching latest_q_end (closest start to fy_end_dt + 1 -> longest duration <= 295d)
    ytd_candidates = [days for end, days in rev_q_map.keys() if end == latest_q_end_str]
    curr_ytd_days = max(ytd_candidates)
    prior_target_dt = latest_q_dt - timedelta(days=365)

    def _find_period_val(
        flow_map: dict[tuple[str, int], float],
        target_end_dt: date,
        target_dur: int,
        end_tol: int = 20,
        dur_tol: int = 18,
    ) -> float | None:
        best_score = 999
        best_val = None
        for end_str, dur in flow_map:
            e_dt = _parse_iso_date(end_str)
            if e_dt is None:
                continue
            ediff = abs((e_dt - target_end_dt).days)
            ddiff = abs(dur - target_dur)
            if ediff <= end_tol and ddiff <= dur_tol and (ediff + ddiff) < best_score:
                best_score = ediff + ddiff
                best_val = flow_map[(end_str, dur)]
        return best_val

    ttm_flows: dict[str, float | None] = {}
    q_yoy_rev_growth = None
    for concept in (
        "revenue",
        "operating_income",
        "pretax_income",
        "tax_expense",
        "net_income",
        "ocf",
        "capex",
        "sbc",
        "da",
    ):
        fy_val = latest_fy.get(concept)
        fmap = _pick_quarterly_or_ytd_map(facts_root, FLOW_CONCEPT_TAGS[concept], locked_unit, 70, 295)
        curr_ytd = _find_period_val(fmap, latest_q_dt, curr_ytd_days, end_tol=7, dur_tol=12)
        prior_ytd = _find_period_val(fmap, prior_target_dt, curr_ytd_days, end_tol=20, dur_tol=18)
        if fy_val is not None and curr_ytd is not None and prior_ytd is not None:
            ttm_flows[concept] = float(fy_val) + curr_ytd - prior_ytd
        else:
            ttm_flows[concept] = None
        if concept == "revenue":
            curr_single_q = _find_period_val(fmap, latest_q_dt, 90, end_tol=7, dur_tol=18)
            prior_single_q = _find_period_val(fmap, prior_target_dt, 90, end_tol=20, dur_tol=20)
            if curr_single_q is not None and prior_single_q and abs(prior_single_q) > 1e-6:
                q_yoy_rev_growth = (curr_single_q - prior_single_q) / abs(prior_single_q)

    # Latest 10-Q instant balance sheet items (+ prior-year same-quarter AR for YoY DSO comparison)
    def _latest_bs_near_date(concept: str, target_dt: date, tol_days: int = 15) -> float | None:
        for tax, tag in INSTANT_CONCEPT_TAGS[concept]:
            tag_obj = facts_root.get(tax, {}).get(tag)
            if not tag_obj:
                continue
            _, obs = _select_unit(tag_obj.get("units", {}), locked_unit, strict_unit=True)
            best_diff = tol_days + 1
            best_item = None
            for it in obs:
                if str(it.get("form", "")).upper() not in QUARTERLY_OR_ANNUAL_FORMS or it.get("start"):
                    continue
                e_dt = _parse_iso_date(it.get("end"))
                if e_dt is None:
                    continue
                diff = abs((e_dt - target_dt).days)
                if diff <= tol_days and it.get("val") is not None:
                    if best_item is None or diff < best_diff or (
                        diff == best_diff and str(it.get("filed", "")) > str(best_item.get("filed", ""))
                    ):
                        best_diff = diff
                        best_item = it
            if best_item is not None:
                return float(best_item["val"])
        return None

    bs_q: dict[str, float | None] = {}
    for concept in (
        "cash_equiv",
        "cash_and_st",
        "st_investments",
        "receivables",
        "inventory",
        "current_assets",
        "prepaid_other_ca",
        "total_assets",
        "deferred_rev_curr",
        "deferred_rev_noncurr",
        "debt_current_combo",
        "st_borrowings",
        "lt_debt_current",
        "lt_debt_noncurr",
        "equity",
        "rpo",
    ):
        bs_q[concept] = _latest_bs_near_date(concept, latest_q_dt, tol_days=15)

    ttm_rev = ttm_flows.get("revenue")
    q_dso = (
        (bs_q["receivables"] * 365.0 / ttm_rev)
        if (bs_q.get("receivables") is not None and ttm_rev and ttm_rev > 0)
        else None
    )
    prior_q_ar = _latest_bs_near_date("receivables", prior_target_dt, tol_days=20)
    prior_fy_rev = (
        annual_records[-2].get("revenue")
        if len(annual_records) >= 2 and annual_records[-2].get("revenue")
        else latest_fy.get("revenue")
    )
    prior_q_dso = (
        (prior_q_ar * 365.0 / prior_fy_rev)
        if (prior_q_ar is not None and prior_fy_rev and prior_fy_rev > 0)
        else None
    )
    yoy_q_dso_delta = (q_dso - prior_q_dso) if (q_dso is not None and prior_q_dso is not None) else None
    q_def_rev = (bs_q.get("deferred_rev_curr") or 0.0) + (bs_q.get("deferred_rev_noncurr") or 0.0)
    fy_def_rev = latest_fy.get("deferred_revenue_total") or 0.0
    q_def_rev_delta = (
        (q_def_rev - fy_def_rev) / fy_def_rev if (q_def_rev > 0 and fy_def_rev > 0) else None
    )
    q_capex = abs(ttm_flows["capex"]) if ttm_flows.get("capex") is not None else 0.0
    ttm_fcf = (ttm_flows["ocf"] - q_capex) if ttm_flows.get("ocf") is not None else None
    ttm_fcf_after_sbc = (
        (ttm_fcf - (ttm_flows.get("sbc") or 0.0)) if ttm_fcf is not None else None
    )

    return {
        "available": ttm_rev is not None,
        "latest_q_end": latest_q_end_str,
        "ytd_days": curr_ytd_days,
        "ttm_revenue": ttm_rev,
        "ttm_operating_income": ttm_flows.get("operating_income"),
        "ttm_net_income": ttm_flows.get("net_income"),
        "ttm_ocf": ttm_flows.get("ocf"),
        "ttm_fcf_cash": ttm_fcf,
        "ttm_fcf_after_sbc": ttm_fcf_after_sbc,
        "ttm_sbc": ttm_flows.get("sbc"),
        "latest_q_yoy_rev_growth": q_yoy_rev_growth,
        "latest_q_dso": q_dso,
        "prior_q_dso": prior_q_dso,
        "yoy_q_dso_delta": yoy_q_dso_delta,
        "latest_q_deferred_rev": q_def_rev if q_def_rev > 0 else None,
        "latest_q_def_rev_vs_fy": q_def_rev_delta,
        "latest_q_rpo": bs_q.get("rpo"),
    }


def extract_q4_revenue_shares(
    facts_root: dict,
    annual_records: list[dict],
    locked_unit: str = "USD",
) -> dict:
    """Compute implied Q4 share of annual revenue for the last 2 FYs to detect year-end stuffing."""
    if len(annual_records) < 2:
        return {"available": False}
    fmap = _pick_quarterly_or_ytd_map(facts_root, FLOW_CONCEPT_TAGS["revenue"], locked_unit, 245, 295)
    shares: list[dict] = []
    for rec in annual_records[-2:]:
        fy_rev = rec.get("revenue")
        fy_dt = _parse_iso_date(rec["period_end"])
        if not fy_rev or fy_rev <= 0 or fy_dt is None:
            continue
        # 9M YTD ends ~91 days before FY end
        target_9m = fy_dt - timedelta(days=91)
        best_val = None
        best_diff = 22
        for end_str, dur in fmap:
            e_dt = _parse_iso_date(end_str)
            if e_dt is None:
                continue
            diff = abs((e_dt - target_9m).days)
            if diff <= 21 and 245 <= dur <= 295 and diff < best_diff:
                best_diff = diff
                best_val = fmap[(end_str, dur)]
        if best_val is not None:
            q4_rev = fy_rev - best_val
            shares.append({"fiscal_year": rec["fiscal_year"], "q4_share": q4_rev / fy_rev, "q4_rev": q4_rev})

    if len(shares) < 2:
        return {"available": False}
    delta = shares[-1]["q4_share"] - shares[-2]["q4_share"]
    return {
        "available": True,
        "prior_fy": shares[-2],
        "latest_fy": shares[-1],
        "q4_share_delta": delta,
        "hockey_stick_flag": delta > 0.035,
    }


def extract_quarterly_trajectory(
    facts_root: dict,
    annual_records: list[dict],
    locked_unit: str = "USD",
    max_quarters: int = 8,
) -> dict:
    """Reconstruct up to 8 consecutive standalone quarters (with derived Q4 = FY - 9M YTD) & detect inflections."""
    if not annual_records:
        return {"available": False, "reason": "No annual records available."}

    q_maps: dict[str, dict[tuple[str, int], float]] = {}
    ytd9_maps: dict[str, dict[tuple[str, int], float]] = {}
    for concept in ("revenue", "cogs", "gross_profit", "operating_income", "net_income", "sbc"):
        q_maps[concept] = _pick_quarterly_or_ytd_map(facts_root, FLOW_CONCEPT_TAGS[concept], locked_unit, 70, 115)
        ytd9_maps[concept] = _pick_quarterly_or_ytd_map(facts_root, FLOW_CONCEPT_TAGS[concept], locked_unit, 240, 295)

    def _instant_bs_near(concept: str, target_dt: date, tol_days: int = 15) -> float | None:
        for tax, tag in INSTANT_CONCEPT_TAGS.get(concept, []):
            tag_obj = facts_root.get(tax, {}).get(tag)
            if not tag_obj:
                continue
            _, obs = _select_unit(tag_obj.get("units", {}), locked_unit, strict_unit=True)
            best_diff = tol_days + 1
            best_item = None
            for it in obs:
                if str(it.get("form", "")).upper() not in QUARTERLY_OR_ANNUAL_FORMS or it.get("start"):
                    continue
                e_dt = _parse_iso_date(it.get("end"))
                if e_dt is None or it.get("val") is None:
                    continue
                diff = abs((e_dt - target_dt).days)
                if diff <= tol_days:
                    if best_item is None or diff < best_diff or (
                        diff == best_diff and str(it.get("filed", "")) > str(best_item.get("filed", ""))
                    ):
                        best_diff = diff
                        best_item = it
            if best_item is not None:
                return float(best_item["val"])
        return None

    has_annual_gp_or_cogs = any(
        r.get("gross_profit") is not None or r.get("cogs") is not None for r in annual_records[-2:]
    )

    # Gather standalone Q ends from 10-Q revenue
    by_end: dict[str, dict] = {}
    for (end_str, _dur), rev_val in q_maps["revenue"].items():
        if rev_val is None:
            continue
        q_dt = _parse_iso_date(end_str)
        if q_dt is None:
            continue
        rec: dict = {"period_end": end_str, "is_derived_q4": False, "revenue": float(rev_val)}
        for concept in ("cogs", "gross_profit", "operating_income", "net_income", "sbc"):
            best_v = None
            for (e_s, _d), v in q_maps[concept].items():
                e_dt = _parse_iso_date(e_s)
                if e_dt and abs((e_dt - q_dt).days) <= 7:
                    best_v = float(v)
                    break
            rec[concept] = best_v
        if rec["gross_profit"] is None and rec["cogs"] is not None and has_annual_gp_or_cogs:
            rec["gross_profit"] = rec["revenue"] - rec["cogs"]
        by_end[end_str] = rec

    # Derive standalone Q4 = FY - 9M YTD for each FY where standalone Q4 was not already tagged
    def _find_9m_near(fmap: dict[tuple[str, int], float], target_9m: date) -> float | None:
        best_v = None
        best_d = 23
        for (e_s, dur), v in fmap.items():
            e_dt = _parse_iso_date(e_s)
            if e_dt is None:
                continue
            d = abs((e_dt - target_9m).days)
            if d <= 22 and 240 <= dur <= 295 and d < best_d:
                best_d = d
                best_v = float(v)
        return best_v

    for a_rec in annual_records[-4:]:
        fy_end = a_rec.get("period_end")
        fy_dt = _parse_iso_date(fy_end)
        fy_rev = a_rec.get("revenue")
        if fy_dt is None or fy_rev is None:
            continue
        if any(abs((_parse_iso_date(k) - fy_dt).days) <= 15 for k in by_end if _parse_iso_date(k)):
            continue
        target_9m = fy_dt - timedelta(days=91)
        ytd9_rev = _find_9m_near(ytd9_maps["revenue"], target_9m)
        if ytd9_rev is None:
            continue
        q4_rev = float(fy_rev) - ytd9_rev
        rec = {
            "period_end": fy_end,
            "is_derived_q4": True,
            "revenue": q4_rev,
            "fy_fallback": a_rec,
        }
        for concept in ("cogs", "gross_profit", "operating_income", "net_income", "sbc"):
            fy_v = a_rec.get(concept)
            y9_v = _find_9m_near(ytd9_maps[concept], target_9m)
            rec[concept] = (float(fy_v) - y9_v) if (fy_v is not None and y9_v is not None) else None
        if rec["gross_profit"] is None and rec["cogs"] is not None and has_annual_gp_or_cogs:
            rec["gross_profit"] = q4_rev - rec["cogs"]
        by_end[fy_end] = rec

    if len(by_end) < 3:
        return {"available": False, "reason": "Fewer than 3 standalone quarterly periods found."}

    # Sort ascending and deduplicate quarters within <=25 days (preferring non-derived standalone Q)
    raw_sorted = [by_end[k] for k in sorted(by_end.keys())]
    deduped: list[dict] = []
    for item in raw_sorted:
        dt_i = _parse_iso_date(item["period_end"])
        if deduped and dt_i:
            dt_prev = _parse_iso_date(deduped[-1]["period_end"])
            if dt_prev and abs((dt_i - dt_prev).days) <= 25:
                if deduped[-1].get("is_derived_q4") and not item.get("is_derived_q4"):
                    deduped[-1] = item
                continue
        deduped.append(item)

    # Reject stale 10-Q tags (e.g. bank XBRL revenue tags discontinued after 2014)
    latest_fy_dt = _parse_iso_date(annual_records[-1].get("period_end"))
    latest_q_dt = _parse_iso_date(deduped[-1]["period_end"]) if deduped else None
    if latest_fy_dt and latest_q_dt and (latest_fy_dt - latest_q_dt).days > 400:
        return {"available": False, "reason": "No current-era 10-Q revenue tags matching latest fiscal year."}
    if latest_fy_dt:
        cutoff_q = latest_fy_dt - timedelta(days=1200)
        deduped = [it for it in deduped if (_parse_iso_date(it["period_end"]) or latest_fy_dt) >= cutoff_q]
    if len(deduped) < 3:
        return {"available": False, "reason": "Fewer than 3 current-era standalone quarterly periods found."}

    window = deduped[-(max_quarters + 5):]
    # Populate balance-sheet snapshots and ratios
    for row in window:
        q_dt = _parse_iso_date(row["period_end"])
        fb = row.pop("fy_fallback", None) or {}
        ar = _instant_bs_near("receivables", q_dt) if q_dt else None
        inv = _instant_bs_near("inventory", q_dt) if q_dt else None
        d_curr = _instant_bs_near("deferred_rev_curr", q_dt) if q_dt else None
        d_noncurr = _instant_bs_near("deferred_rev_noncurr", q_dt) if q_dt else None
        def_rev = (
            ((d_curr or 0.0) + (d_noncurr or 0.0))
            if (d_curr is not None or d_noncurr is not None)
            else None
        )
        if ar is None:
            ar = fb.get("receivables")
        if inv is None:
            inv = fb.get("inventory")
        if def_rev is None:
            def_rev = fb.get("deferred_revenue_total")
        rev = row["revenue"]
        gp = row.get("gross_profit")
        cogs = row.get("cogs")
        opinc = row.get("operating_income")
        sbc = row.get("sbc")
        row["gm"] = (gp / rev) if (gp is not None and rev and rev > 0) else None
        row["opm"] = (opinc / rev) if (opinc is not None and rev and rev > 0) else None
        row["sbc_pct_rev"] = (sbc / rev) if (sbc is not None and rev and rev > 0) else None
        row["dso_days"] = (ar / rev) * 91.25 if (ar is not None and rev and rev > 0) else None
        row["dsi_days"] = (inv / cogs) * 91.25 if (inv is not None and cogs and cogs > 0) else None
        row["deferred_rev"] = def_rev
        row["rev_yoy"] = None
        row["gm_yoy_bps"] = None
        row["def_rev_yoy"] = None
        row["dso_yoy_delta"] = None

    # Link prior-year same quarter (340..390 days back)
    for i, cur in enumerate(window):
        c_dt = _parse_iso_date(cur["period_end"])
        if c_dt is None:
            continue
        prior = None
        best_gap = 999
        for j in range(i):
            p_dt = _parse_iso_date(window[j]["period_end"])
            if p_dt is None:
                continue
            gap = abs((c_dt - p_dt).days - 365)
            if gap <= 25 and gap < best_gap:
                best_gap = gap
                prior = window[j]
        if prior is not None:
            if prior["revenue"] and abs(prior["revenue"]) > 1e-6:
                cur["rev_yoy"] = (cur["revenue"] - prior["revenue"]) / abs(prior["revenue"])
            if cur["gm"] is not None and prior["gm"] is not None:
                cur["gm_yoy_bps"] = (cur["gm"] - prior["gm"]) * 10000.0
            if cur["deferred_rev"] is not None and prior["deferred_rev"] and abs(prior["deferred_rev"]) > 1e-6:
                cur["def_rev_yoy"] = (cur["deferred_rev"] - prior["deferred_rev"]) / abs(prior["deferred_rev"])
            if cur["dso_days"] is not None and prior["dso_days"] is not None:
                cur["dso_yoy_delta"] = cur["dso_days"] - prior["dso_days"]

    final_q = window[-max_quarters:]
    inflection_flags: list[str] = []

    yoy_seq = [q["rev_yoy"] for q in final_q if q.get("rev_yoy") is not None]
    rev_decel_streak = bool(
        len(yoy_seq) >= 3
        and yoy_seq[-1] < yoy_seq[-2] < yoy_seq[-3]
        and (yoy_seq[-3] - yoy_seq[-1]) >= 0.03
    )
    if rev_decel_streak:
        inflection_flags.append(
            f"Quarterly Revenue Deceleration Streak: YoY growth slowed across 3 consecutive quarters ({yoy_seq[-3]:+.1%} -> {yoy_seq[-2]:+.1%} -> {yoy_seq[-1]:+.1%})."
        )

    gm_seq = [q["gm"] for q in final_q if q.get("gm") is not None]
    gm_comp_streak = bool(
        len(gm_seq) >= 3
        and gm_seq[-1] < gm_seq[-2] < gm_seq[-3]
        and (gm_seq[-3] - gm_seq[-1]) >= 0.015
    )
    if gm_comp_streak:
        inflection_flags.append(
            f"Quarterly Gross Margin Compression Streak: GM narrowed across 3 consecutive quarters ({gm_seq[-3]:.1%} -> {gm_seq[-2]:.1%} -> {gm_seq[-1]:.1%})."
        )

    dso_exp_alert = False
    latest_dso_delta = final_q[-1].get("dso_yoy_delta") if final_q else None
    if latest_dso_delta is None and final_q and final_q[-1].get("dso_days") is not None:
        dso_list = [q["dso_days"] for q in final_q[:-1] if q.get("dso_days") is not None]
        if dso_list:
            latest_dso_delta = final_q[-1]["dso_days"] - dso_list[0]
    if latest_dso_delta is not None and latest_dso_delta >= 10.0 and final_q[-1].get("dso_days") is not None:
        dso_exp_alert = True
        inflection_flags.append(
            f"Quarterly DSO Expansion: Latest-Q DSO widened {latest_dso_delta:+.1f}d to {final_q[-1]['dso_days']:.1f}d."
        )

    return {
        "available": len(final_q) >= 3,
        "quarters_count": len(final_q),
        "quarters": final_q,
        "rev_deceleration_streak": rev_decel_streak,
        "gm_compression_streak": gm_comp_streak,
        "dso_expansion_alert": dso_exp_alert,
        "latest_q_dso_yoy_delta": latest_dso_delta,
        "inflection_flags": inflection_flags,
    }


def extract_debt_maturity_wall(
    facts_root: dict,
    annual_records: list[dict],
    locked_unit: str = "USD",
) -> dict:
    """Extract 5Y contractual principal debt maturities with strict period-end freshness guardrail."""
    if not annual_records:
        return {"available": False, "reason": "No annual baseline available."}
    latest_fy = annual_records[-1]
    latest_dt = _parse_iso_date(latest_fy.get("period_end"))
    if latest_dt is None:
        return {"available": False, "reason": "Invalid latest annual period end."}

    usg = facts_root.get("us-gaap") or {}
    tag_map = {
        "y1": "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths",
        "y2": "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearTwo",
        "y3": "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearThree",
        "y4": "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFour",
        "y5": "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFive",
        "after_y5": "LongTermDebtMaturitiesRepaymentsOfPrincipalAfterYearFive",
    }

    buckets: dict[str, float | None] = {}
    for k, tag in tag_map.items():
        tag_obj = usg.get(tag)
        if not tag_obj:
            buckets[k] = None
            continue
        _, obs = _select_unit(tag_obj.get("units", {}), locked_unit, strict_unit=True)
        cands: list[tuple[int, str, float]] = []
        for it in obs:
            if str(it.get("form", "")).upper() not in ANNUAL_FORMS:
                continue
            e_dt = _parse_iso_date(it.get("end"))
            val = it.get("val")
            if e_dt is None or val is None:
                continue
            diff = abs((e_dt - latest_dt).days)
            if diff <= 45:
                cands.append((diff, str(it.get("filed") or ""), float(val)))
        if cands:
            cands.sort(key=lambda x: (-x[0], x[1]))
            buckets[k] = max(0.0, cands[-1][2])
        else:
            buckets[k] = None

    total_sched = sum(v for v in buckets.values() if v is not None)
    if buckets["y1"] is None and buckets["y2"] is None and total_sched <= 0.0:
        return {"available": False, "reason": "No current-period XBRL debt maturity schedule disclosed."}

    due_12m = buckets["y1"] or 0.0
    due_24m = (buckets["y1"] or 0.0) + (buckets["y2"] or 0.0)
    pct_due_24m = (due_24m / total_sched) if total_sched > 0.0 else None
    liquid_cash = float(latest_fy.get("financial_assets") or latest_fy.get("cash") or 0.0)
    latest_ocf = max(0.0, float(latest_fy.get("ocf") or 0.0))
    liquidity_pool = liquid_cash + latest_ocf
    coverage = (liquid_cash / due_24m) if due_24m > 0.0 else None
    liquidity_coverage_24m = (liquidity_pool / due_24m) if due_24m > 0.0 else None
    wall_flag = bool(
        due_24m > 0.0
        and (due_24m > liquidity_pool or (pct_due_24m is not None and pct_due_24m >= 0.25 and due_24m > liquid_cash))
    )

    return {
        "available": True,
        "as_of_period_end": latest_fy.get("period_end"),
        "buckets": buckets,
        "due_12m": due_12m,
        "due_24m": due_24m,
        "total_scheduled": total_sched,
        "pct_due_24m": pct_due_24m,
        "liquid_cash": liquid_cash,
        "latest_ocf": latest_ocf,
        "near_term_cash_coverage": coverage,
        "liquidity_coverage_24m": liquidity_coverage_24m,
        "maturity_wall_flag": wall_flag,
    }


def extract_sec_events(submissions: dict, lookback_days: int = 1095, as_of_date: str | None = None) -> dict:
    """Scan SEC submissions for 8-K audit/restatement/CFO events, DEF 14A proxies, and Form 144 / SC 13D/13G."""
    rec = submissions.get("filings", {}).get("recent", {})
    forms = rec.get("form", [])
    dates = rec.get("filingDate", [])
    items_list = rec.get("items", [])
    accs = rec.get("accessionNumber", [])
    docs = rec.get("primaryDocument", [])
    today = _parse_iso_date(as_of_date) or date.today()
    cutoff = today - timedelta(days=lookback_days)

    high_risk_events: list[dict] = []
    shelf_offerings: list[dict] = []
    comment_letters: list[dict] = []
    latest_annual_filing: dict | None = None
    recent_annual_filings: list[dict] = []
    recent_proxy_filings: list[dict] = []
    _recent_annual_dates: list[date] = []
    recent_earnings_8ks: list[dict] = []
    recent_foreign_6ks: list[dict] = []
    has_seasoned_history = False
    s1_dates: list[date] = []
    b4_dates: list[date] = []
    form144_90d = 0
    form144_prior_275d = 0
    form144_recent: list[dict] = []
    sc13d_365d: list[dict] = []
    sc13g_365d_count = 0

    for form, fdate, items, acc, doc in zip(forms, dates, items_list, accs, docs):
        dt = _parse_iso_date(fdate)
        if dt is None or dt > today:
            continue
        f_upper = str(form).upper()
        if f_upper in {"DEF 14A", "DEF 14A/A"} and len(recent_proxy_filings) < 2 and doc:
            recent_proxy_filings.append(
                {
                    "form": f_upper,
                    "filing_date": fdate,
                    "accession": acc,
                    "primary_document": doc,
                }
            )
        if f_upper in {"10-K", "20-F"}:
            if (today - dt).days > 365:
                has_seasoned_history = True
            if latest_annual_filing is None:
                latest_annual_filing = {
                    "form": f_upper,
                    "filing_date": fdate,
                    "accession": acc,
                    "primary_document": doc,
                }
            if len(recent_annual_filings) < 2 and all(
                abs((dt - prev_dt).days) >= 180 for prev_dt in _recent_annual_dates
            ):
                recent_annual_filings.append(
                    {
                        "form": f_upper,
                        "filing_date": fdate,
                        "accession": acc,
                        "primary_document": doc,
                    }
                )
                _recent_annual_dates.append(dt)
        if f_upper in {"S-1", "S-1/A", "F-1", "F-1/A"} and 0 <= (today - dt).days <= 365:
            s1_dates.append(dt)
        elif f_upper == "424B4" and 0 <= (today - dt).days <= 240:
            b4_dates.append(dt)

        days_ago = (today - dt).days
        if 0 <= days_ago <= 365:
            if f_upper in {"144", "144/A"}:
                if days_ago <= 90:
                    form144_90d += 1
                else:
                    form144_prior_275d += 1
                if len(form144_recent) < 5:
                    form144_recent.append({"date": fdate, "form": f_upper, "accession": acc})
            elif f_upper in {"SC 13D", "SC 13D/A", "SCHEDULE 13D", "SCHEDULE 13D/A"}:
                if len(sc13d_365d) < 6:
                    sc13d_365d.append({"date": fdate, "form": f_upper, "accession": acc})
            elif f_upper in {"SC 13G", "SC 13G/A", "SCHEDULE 13G", "SCHEDULE 13G/A"}:
                sc13g_365d_count += 1

        if dt < cutoff:
            continue

        item_str = str(items or "")
        item_tokens = {tok.strip() for tok in item_str.replace(";", ",").split(",") if tok.strip()}

        if f_upper in {"NT 10-K", "NT 10-Q", "NT 20-F"}:
            high_risk_events.append(
                {
                    "date": fdate,
                    "form": f_upper,
                    "code": "LATE_FILING",
                    "description": f"Notification of late periodic report ({f_upper})",
                    "accession": acc,
                    "primary_document": doc,
                }
            )
        elif f_upper in {"10-K/A", "10-Q/A", "20-F/A"}:
            high_risk_events.append(
                {
                    "date": fdate,
                    "form": f_upper,
                    "code": "AMENDED_FILING",
                    "description": f"Amended periodic filing ({f_upper})",
                    "accession": acc,
                    "primary_document": doc,
                }
            )
        elif f_upper == "8-K":
            if "2.02" in item_tokens and len(recent_earnings_8ks) < 4:
                recent_earnings_8ks.append(
                    {
                        "form": f_upper,
                        "filing_date": fdate,
                        "accession": acc,
                        "primary_document": doc,
                        "items": item_str,
                    }
                )
            for code, desc in [
                ("4.01", "Auditor change or resignation (Item 4.01)"),
                ("4.02", "Non-reliance on prior financial statements / restatement (Item 4.02)"),
                ("5.02", "Executive/Director change or compensatory arrangement (Item 5.02)"),
                ("3.02", "Unregistered sales of equity securities (Item 3.02)"),
            ]:
                if code in item_tokens:
                    high_risk_events.append(
                        {
                            "date": fdate,
                            "form": "8-K",
                            "code": f"8-K {code}",
                            "description": desc,
                            "accession": acc,
                            "primary_document": doc,
                        }
                    )
        elif f_upper == "6-K" and len(recent_foreign_6ks) < 6 and doc:
            recent_foreign_6ks.append(
                {
                    "form": f_upper,
                    "filing_date": fdate,
                    "accession": acc,
                    "primary_document": doc,
                }
            )
        elif f_upper in {"S-3", "S-3ASR", "424B5"}:
            shelf_offerings.append({"date": fdate, "form": f_upper, "accession": acc})
        elif f_upper in {"CORRESP", "UPLOAD"}:
            comment_letters.append({"date": fdate, "form": f_upper, "accession": acc, "document": doc})

    ipo_lockup: dict = {
        "detected": False,
        "ipo_date": None,
        "days_since_ipo": None,
        "est_lockup_expiry": None,
        "lockup_window_alert": False,
    }
    if not has_seasoned_history and s1_dates:
        ipo_dt = max(b4_dates) if b4_dates else max(s1_dates)
        days_since = (today - ipo_dt).days
        ipo_lockup = {
            "detected": True,
            "ipo_date": ipo_dt.isoformat(),
            "days_since_ipo": days_since,
            "est_lockup_expiry": (ipo_dt + timedelta(days=180)).isoformat(),
            "lockup_window_alert": bool(30 <= days_since <= 210),
        }

    form144_365d = form144_90d + form144_prior_275d
    form144_accel_flag = bool(
        form144_90d >= 4 and (form144_90d * 3.05) > max(3.0, form144_prior_275d * 1.5)
    )
    ownership_alt_events = {
        "form144_90d": form144_90d,
        "form144_prior_275d": form144_prior_275d,
        "form144_365d": form144_365d,
        "form144_accel_flag": form144_accel_flag,
        "form144_recent": form144_recent,
        "sc13d_365d": sc13d_365d,
        "sc13g_365d_count": sc13g_365d_count,
    }

    return {
        "high_risk_events": high_risk_events,
        "shelf_offerings_count_3y": len(shelf_offerings),
        "shelf_offerings_recent": shelf_offerings[:6],
        "comment_letters_3y": comment_letters[:10],
        "latest_annual_filing": latest_annual_filing,
        "recent_annual_filings": recent_annual_filings,
        "recent_proxy_filings": recent_proxy_filings,
        "recent_earnings_8ks": recent_earnings_8ks,
        "recent_foreign_6ks": recent_foreign_6ks,
        "ipo_lockup": ipo_lockup,
        "ownership_alt_events": ownership_alt_events,
    }


def fetch_filing_text(
    cik_int: int,
    accession: str,
    primary_document: str,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> str:
    """Download raw primary filing document text/HTML from SEC Archives."""
    acc_nodash = accession.replace("-", "")
    url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{primary_document}"
    raw = _http_get_bytes(
        url,
        headers={"User-Agent": get_sec_user_agent(), "Accept-Encoding": "identity"},
        cache_dir=cache_dir,
        ttl_seconds=86400 * 7,
        use_cache=use_cache,
        is_sec=True,
    )
    return raw.decode("utf-8", errors="ignore")


def fetch_filing_index(
    cik_int: int,
    accession: str,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> list[dict]:
    """Fetch SEC EDGAR filing directory index.json items for an accession number."""
    acc_nodash = accession.replace("-", "")
    url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/index.json"
    data = _http_get_json(
        url,
        headers={"User-Agent": get_sec_user_agent(), "Accept-Encoding": "identity"},
        cache_dir=cache_dir,
        ttl_seconds=86400 * 7,
        use_cache=use_cache,
        is_sec=True,
    )
    return (data.get("directory") or {}).get("item") or []


def fetch_earnings_release_exhibits(
    cik_int: int,
    filing_meta: dict,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
    max_exhibits: int = 2,
) -> list[dict]:
    """Fetch Exhibit 99.x / earnings release HTML documents from an 8-K Item 2.02 filing safely."""
    acc = filing_meta.get("accession")
    if not acc:
        return []
    try:
        items = fetch_filing_index(cik_int, acc, use_cache=use_cache, cache_dir=cache_dir)
    except Exception:
        return []

    primary_doc = str(filing_meta.get("primary_document") or "").split("/")[-1].lower()
    ex99_pat = re.compile(r"(?:ex|exhibit|er)?[-_.]?99[-_.]?[12]", re.IGNORECASE)
    release_pat = re.compile(r"press|earnings|release|q[1-4]", re.IGNORECASE)
    r_report_pat = re.compile(r"^r\d+\.htm", re.IGNORECASE)

    prioritized: list[tuple[int, int, str]] = []
    for item in items:
        name = str(item.get("name") or "")
        low = name.lower()
        if not low.endswith((".htm", ".html", ".txt")):
            continue
        if low == primary_doc or "index" in low or r_report_pat.match(low):
            continue
        if any(skip in low for skip in ("financial_report", "metalinks", "filingsummary", "header")):
            continue
        try:
            size_val = int(str(item.get("size") or "0") or "0")
        except ValueError:
            size_val = 0
        if size_val > 5_000_000:
            continue
        if ex99_pat.search(low):
            rank = 0
        elif release_pat.search(low):
            rank = 1
        elif low.endswith((".htm", ".html")):
            rank = 2
        else:
            rank = 3
        prioritized.append((rank, -size_val, name))

    prioritized.sort()
    selected = prioritized[:max_exhibits]
    out: list[dict] = []
    for _rank, _neg_size, fname in selected:
        try:
            raw_html = fetch_filing_text(
                cik_int, acc, fname, use_cache=use_cache, cache_dir=cache_dir
            )
            out.append(
                {
                    "filename": fname,
                    "filing_date": filing_meta.get("filing_date"),
                    "accession": acc,
                    "raw_html": raw_html,
                }
            )
        except Exception:
            continue
    return out


def fetch_exhibit_21(
    cik_int: int,
    filing_meta: dict,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict | None:
    """Fetch Exhibit 21 (or foreign 20-F Exhibit 8.1) subsidiary list HTML/text safely."""
    acc = (filing_meta or {}).get("accession")
    if not acc:
        return None
    try:
        items = fetch_filing_index(cik_int, acc, use_cache=use_cache, cache_dir=cache_dir)
    except Exception:
        return None

    is_20f = "20-F" in str(filing_meta.get("form") or "").upper()
    primary_doc = str(filing_meta.get("primary_document") or "").split("/")[-1].lower()
    ex21_pat = re.compile(
        r"(?:exhibit|exh|(?:19|20)\d{2}[-_.]?ex|(?<![0-9])ex)[-_.]?21(?:[-_.]?[12])?(?=[._-]|x(?=\d|10x?k)|10x?k|fy|q[1-4]|sub|\d{4,8}|\b|$)|subsidiar",
        re.IGNORECASE,
    )
    ex8_20f_pat = re.compile(
        r"(?:exhibit|exh|(?:19|20)\d{2}[-_.]?ex|(?<![0-9])ex)[-_.]?8(?:[-_.]?1)?(?![0-9])(?![-_.]\d(?!\d{3}))(?=[._-]|x(?=\d|20f)|20f|fy|sub|\d{4,8}|\b|$)",
        re.IGNORECASE,
    )
    r_report_pat = re.compile(r"^r\d+\.htm", re.IGNORECASE)

    candidates: list[tuple[int, int, str]] = []
    for item in items:
        name = str(item.get("name") or "")
        low = name.lower()
        if not low.endswith((".htm", ".html", ".txt")):
            continue
        if low == primary_doc or "index" in low or r_report_pat.match(low):
            continue
        if any(skip in low for skip in ("financial_report", "metalinks", "filingsummary", "header")):
            continue
        is_ex21 = bool(ex21_pat.search(low))
        is_ex8 = bool(is_20f and not is_ex21 and ex8_20f_pat.search(low))
        if not is_ex21 and not is_ex8:
            continue
        try:
            size_val = int(str(item.get("size") or "0") or "0")
        except ValueError:
            size_val = 0
        if size_val > 3_000_000:
            continue
        candidates.append((0 if is_ex21 else 1, -size_val, name))

    if not candidates:
        return None
    candidates.sort()
    exhibit_type = "EX-21" if candidates[0][0] == 0 else "EX-8.1"
    fname = candidates[0][2]
    try:
        raw_html = fetch_filing_text(
            cik_int, acc, fname, use_cache=use_cache, cache_dir=cache_dir
        )
    except Exception:
        return None
    return {
        "filename": fname,
        "exhibit_type": exhibit_type,
        "filing_date": filing_meta.get("filing_date"),
        "accession": acc,
        "raw_html": raw_html,
    }


def fetch_recent_form4_transactions(
    submissions: dict,
    cik_int: int,
    max_filings: int = 20,
    lookback_days: int = 365,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
    as_of_date: str | None = None,
) -> dict:
    """Fetch and parse raw Form 4 XML filings within lookback_days up to as_of_date."""
    rec = submissions.get("filings", {}).get("recent", {})
    forms = rec.get("form", [])
    dates = rec.get("filingDate", [])
    accs = rec.get("accessionNumber", [])
    docs = rec.get("primaryDocument", [])
    ref_today = _parse_iso_date(as_of_date) or date.today()
    cutoff = ref_today - timedelta(days=lookback_days)

    parsed_filings = 0
    transactions: list[dict] = []

    for form, fdate, acc, doc in zip(forms, dates, accs, docs):
        if str(form).upper() != "4":
            continue
        dt = _parse_iso_date(fdate)
        if dt is None or dt < cutoff or dt > ref_today:
            continue
        if parsed_filings >= max_filings:
            break
        raw_doc = str(doc).split("/")[-1]
        if not raw_doc.lower().endswith(".xml"):
            continue
        try:
            xml_text = fetch_filing_text(
                cik_int, acc, raw_doc, use_cache=use_cache, cache_dir=cache_dir
            )
            root = ET.fromstring(xml_text)
        except Exception:
            continue

        parsed_filings += 1
        owner = (root.findtext(".//rptOwnerName") or "Unknown").strip()
        is_officer = (root.findtext(".//isOfficer") or "").strip() in {"1", "true", "True"}
        is_director = (root.findtext(".//isDirector") or "").strip() in {"1", "true", "True"}
        title = (root.findtext(".//officerTitle") or ("Director" if is_director else "Insider")).strip()
        aff_10b5 = (root.findtext(".//aff10b5One") or "").strip() in {"1", "true", "True"}
        footnotes_text = " ".join((el.text or "") for el in root.findall(".//footnote")).lower()
        is_10b5_1 = aff_10b5 or ("10b5-1" in footnotes_text)

        for tx in root.findall(".//nonDerivativeTransaction"):
            code = (tx.findtext(".//transactionCoding/transactionCode") or "").strip().upper()
            tx_date = (tx.findtext(".//transactionDate/value") or fdate).strip()
            acq_disp = (
                tx.findtext(".//transactionAmounts/transactionAcquiredDisposedCode/value") or ""
            ).strip().upper()
            try:
                shares = float(tx.findtext(".//transactionAmounts/transactionShares/value") or 0.0)
            except ValueError:
                shares = 0.0
            try:
                price_raw = tx.findtext(".//transactionAmounts/transactionPricePerShare/value")
                price = float(price_raw) if price_raw not in (None, "") else None
            except ValueError:
                price = None
            usd_val = shares * price if (price is not None and shares > 0) else 0.0
            transactions.append(
                {
                    "filing_date": fdate,
                    "tx_date": tx_date,
                    "owner": owner,
                    "is_officer": is_officer,
                    "is_director": is_director,
                    "title": title,
                    "code": code,
                    "acq_disp": acq_disp,
                    "shares": shares,
                    "price": price,
                    "usd_value": usd_val,
                    "is_10b5_1": is_10b5_1,
                }
            )

    buys = [t for t in transactions if t["code"] == "P"]
    sells = [t for t in transactions if t["code"] == "S"]
    distinct_sellers = sorted({t["owner"] for t in sells})
    distinct_buyers = sorted({t["owner"] for t in buys})
    exec_sells = [
        t
        for t in sells
        if any(k in t["title"].lower() for k in ("ceo", "chief executive", "cfo", "chief financial", "president"))
    ]

    total_buy_usd = sum(t["usd_value"] for t in buys)
    total_sell_usd = sum(t["usd_value"] for t in sells)
    cluster_selling = len(distinct_sellers) >= 3 and total_buy_usd == 0.0

    discretionary_sells = [t for t in sells if not t["is_10b5_1"]]
    discretionary_exec_sells = [t for t in exec_sells if not t["is_10b5_1"]]
    disc_sellers = sorted({t["owner"] for t in discretionary_sells})
    disc_usd = sum(t["usd_value"] for t in discretionary_sells)
    disc_flag = bool(disc_usd >= 5_000_000.0 or (len(disc_sellers) >= 2 and total_buy_usd == 0.0))

    return {
        "filings_scanned": parsed_filings,
        "lookback_days": lookback_days,
        "open_market_buys_count": len(buys),
        "open_market_buys_usd": total_buy_usd,
        "open_market_sells_count": len(sells),
        "open_market_sells_usd": total_sell_usd,
        "open_market_sells_shares": sum(t["shares"] for t in sells),
        "distinct_sellers": distinct_sellers,
        "distinct_buyers": distinct_buyers,
        "c_suite_sells_usd": sum(t["usd_value"] for t in exec_sells),
        "c_suite_sellers": sorted({t["owner"] for t in exec_sells}),
        "pct_10b5_1_sells": (
            sum(t["usd_value"] for t in sells if t["is_10b5_1"]) / total_sell_usd
            if total_sell_usd > 0
            else None
        ),
        "cluster_selling_flag": cluster_selling,
        "discretionary_sells_count": len(discretionary_sells),
        "discretionary_sells_usd": disc_usd,
        "discretionary_c_suite_sells_usd": sum(t["usd_value"] for t in discretionary_exec_sells),
        "discretionary_sellers": disc_sellers,
        "discretionary_selling_flag": disc_flag,
        "top_sells": sorted(sells, key=lambda x: x["usd_value"], reverse=True)[:8],
        "top_buys": sorted(buys, key=lambda x: x["usd_value"], reverse=True)[:5],
    }


def _strip_r1_html_cell(cell_html: str) -> str:
    txt = html.unescape(re.sub(r"<[^>]+>", " ", cell_html))
    return re.sub(r"\s+", " ", txt.replace("\xa0", " ").replace("\u200b", " ")).strip()


def parse_r1_multiclass_shares(
    r1_html: str,
    ticker: str = "",
    cik10: str = "",
    form: str = "",
    filed_date: str = "",
    period_end: str = "",
) -> dict | None:
    """Parse SEC R1.htm cover-page table to recover dimensional multi-class common shares & parity totals."""
    if not r1_html:
        return None
    tables = re.findall(r"<table\b[^>]*>(.*?)</table>", r1_html, re.IGNORECASE | re.DOTALL)
    if not tables:
        return None

    class_shares: dict[str, float] = {}

    for tbl_html in tables:
        scale = 1.0
        cur_class: str | None = None
        skip_class = False
        rows_raw = re.findall(r"<tr\b[^>]*>(.*?)</tr>", tbl_html, re.IGNORECASE | re.DOTALL)
        for tr_html in rows_raw:
            cells = [
                _strip_r1_html_cell(c)
                for c in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", tr_html, re.IGNORECASE | re.DOTALL)
            ]
            cells = [c for c in cells if c]
            if not cells:
                continue
            first = cells[0]
            if first.startswith("- Definition") or len(first) > 160:
                continue
            joined_low = " ".join(cells).lower()
            if "shares" in joined_low and ("document" in joined_low or "cover page" in joined_low or "entity information" in joined_low):
                if "in millions" in joined_low:
                    scale = 1_000_000.0
                elif "in thousands" in joined_low:
                    scale = 1_000.0
                else:
                    scale = 1.0
                continue

            if len(cells) == 1 or (len(cells) >= 2 and all(not re.search(r"\d", c) for c in cells[1:])):
                if any(bad in joined_low for bad in ("preferred", "depositary", "senior note", "warrant", "debenture")):
                    skip_class = True
                    cur_class = None
                    continue
                m_cls = re.search(
                    r"\b(?:common\s+class|class)\s+([a-z])\b|\b([a-z])\s+class\b",
                    first,
                    re.IGNORECASE,
                )
                if m_cls:
                    ltr = (m_cls.group(1) or m_cls.group(2) or "").upper()
                    if ltr in {"A", "B", "C", "V"}:
                        cur_class = f"Class {ltr}"
                        skip_class = False
                        continue
                if "ordinary shares" in joined_low:
                    cur_class = "Ordinary"
                    skip_class = False
                    continue

            if not skip_class and re.search(r"entity\s+common\s+stock,?\s*shares\s+outstanding", first, re.IGNORECASE):
                num_val = None
                for tok in cells[1:]:
                    cleaned_tok = tok.replace(",", "").strip()
                    if re.fullmatch(r"\d+(?:\.\d+)?", cleaned_tok):
                        val_f = float(cleaned_tok)
                        if val_f > 0:
                            num_val = val_f * scale
                            break
                if num_val is not None:
                    key = cur_class or "Common"
                    if key not in class_shares:
                        class_shares[key] = num_val

    if not class_shares:
        return None

    tk_up = (ticker or "").strip().upper()
    is_brk = cik10 == "0001067983" or tk_up in {"BRK-B", "BRK.B", "BRK-A", "BRK.A"}
    basis = "1:1 economic share sum across classes"
    if is_brk and "Class A" in class_shares and "Class B" in class_shares:
        if tk_up in {"BRK-A", "BRK.A"}:
            total_equiv = class_shares["Class A"] + (class_shares["Class B"] / 1500.0)
            basis = "BRK Class-A equivalent (1,500 Class B = 1 Class A)"
        else:
            total_equiv = (class_shares["Class A"] * 1500.0) + class_shares["Class B"]
            basis = "BRK Class-B equivalent (1 Class A = 1,500 Class B)"
    else:
        total_equiv = sum(class_shares.values())

    n_cls = len(class_shares)
    return {
        "val": total_equiv,
        "end": period_end,
        "filed": filed_date,
        "source": f"sec:R1.htm ({form or 'filing'}, {n_cls} class{'es' if n_cls != 1 else ''})",
        "classes": class_shares,
        "multiclass_recovered": n_cls >= 2,
        "parity_note": basis,
        "shares_warning": None,
    }


def fetch_cover_page_multiclass_shares(
    submissions: dict,
    cik_int: int,
    ticker: str,
    cik10: str = "",
    as_of_date: str | None = None,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict | None:
    """Fetch R1.htm from the latest 10-Q/10-K/20-F (<= as_of_date) to recover multi-class share counts."""
    rec = (submissions.get("filings") or {}).get("recent") or {}
    forms = rec.get("form") or []
    dates = rec.get("filingDate") or []
    accs = rec.get("accessionNumber") or []
    rep_dates = rec.get("reportDate") or []
    cutoff = _parse_iso_date(as_of_date) if as_of_date else None

    tried = 0
    for idx, (form, fdate, acc) in enumerate(zip(forms, dates, accs)):
        if tried >= 2:
            break
        f_up = str(form).upper()
        if f_up not in QUARTERLY_OR_ANNUAL_FORMS:
            continue
        f_dt = _parse_iso_date(fdate)
        if cutoff is not None and (f_dt is None or f_dt > cutoff):
            continue
        if not acc:
            continue
        tried += 1
        try:
            r1_html = fetch_filing_text(cik_int, acc, "R1.htm", use_cache=use_cache, cache_dir=cache_dir)
        except Exception:
            continue
        p_end = str(rep_dates[idx]) if idx < len(rep_dates) and rep_dates[idx] else fdate
        parsed = parse_r1_multiclass_shares(
            r1_html, ticker=ticker, cik10=cik10, form=f_up, filed_date=fdate, period_end=p_end
        )
        if parsed and parsed.get("val"):
            return parsed
    return None


def fetch_filing_summary_segment_reports(
    cik_int: int,
    filing_meta: dict,
    max_reports: int = 3,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> list[dict]:
    """Discover and fetch structured SEC FilingSummary.xml segment/revenue R*.htm detail tables."""
    acc = (filing_meta or {}).get("accession")
    if not acc:
        return []
    try:
        fs_xml = fetch_filing_text(cik_int, acc, "FilingSummary.xml", use_cache=use_cache, cache_dir=cache_dir)
        root = ET.fromstring(fs_xml)
    except Exception:
        return []

    scored: list[tuple[int, str, str]] = []
    for rep in root.findall(".//Report"):
        sn = (rep.findtext("ShortName") or "").strip()
        hf = (rep.findtext("HtmlFileName") or "").strip()
        if not sn or not hf:
            continue
        low = sn.lower()
        if not re.search(r"segment|disaggregat|revenue.*product|product.*revenue", low):
            continue
        if any(
            skip in low
            for skip in (
                "(tables)",
                "narrative",
                "property and equipment",
                "long-lived assets",
                "depreciation",
                "goodwill",
                "adjusted ebita",
                "geographic area",
                "geographical area",
                "revenue by geographic",
                "insurance premiums",
            )
        ):
            continue
        if ("segment" in low or "disaggregat" in low) and ("detail" in low) and ("revenue" in low or "schedule of segment" in low):
            prio = 0
        elif "disaggregat" in low and ("product" in low or "segment" in low):
            prio = 1
        elif "reconciliations of revenues" in low or ("segment" in low and "detail" in low):
            prio = 2
        else:
            prio = 3
        scored.append((prio, hf, sn))

    scored.sort(key=lambda x: (x[0], x[1]))
    out: list[dict] = []
    for _prio, hf, sn in scored[:max_reports]:
        try:
            raw_html = fetch_filing_text(cik_int, acc, hf, use_cache=use_cache, cache_dir=cache_dir)
            out.append({"html_file": hf, "short_name": sn, "raw_html": raw_html})
        except Exception:
            continue
    return out


def fetch_foreign_6k_earnings_exhibits(
    cik_int: int,
    foreign_6ks: list[dict],
    max_releases: int = 3,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> list[dict]:
    """Fetch earnings press-release HTML exhibits from foreign 20-F issuer 6-K filings."""
    results: list[dict] = []
    ex99_pat = re.compile(r"(?:ex|exhibit|er)?[-_.]?99[-_.]?[12]", re.IGNORECASE)
    release_pat = re.compile(r"press|earnings|release|quarter|interim|results", re.IGNORECASE)
    r_report_pat = re.compile(r"^r\d+\.htm", re.IGNORECASE)

    for fmeta in foreign_6ks or []:
        if len(results) >= max_releases:
            break
        acc = fmeta.get("accession")
        if not acc:
            continue
        try:
            items = fetch_filing_index(cik_int, acc, use_cache=use_cache, cache_dir=cache_dir)
        except Exception:
            continue
        primary_doc = str(fmeta.get("primary_document") or "").split("/")[-1].lower()
        cands: list[tuple[int, int, str]] = []
        for it in items:
            name = str(it.get("name") or "")
            low = name.lower()
            if not low.endswith((".htm", ".html")) or "index" in low or r_report_pat.match(low):
                continue
            try:
                sz = int(str(it.get("size") or "0") or "0")
            except ValueError:
                sz = 0
            if sz > 3_500_000:
                continue
            if ex99_pat.search(low):
                rank = 0
            elif release_pat.search(low) and low != primary_doc:
                rank = 1
            elif low == primary_doc:
                rank = 2
            else:
                rank = 3
            cands.append((rank, -sz, name))
        cands.sort()
        for _rk, _nsz, fname in cands[:2]:
            try:
                raw_html = fetch_filing_text(cik_int, acc, fname, use_cache=use_cache, cache_dir=cache_dir)
            except Exception:
                continue
            plain = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw_html))).lower()
            is_earnings = bool(
                re.search(r"(?:quarter\s+ended|three\s+months\s+ended|six\s+months\s+ended|fiscal\s+year)", plain)
                and re.search(r"\brevenues?\b", plain)
                and re.search(r"(?:net\s+income|operating\s+income|ebitda|ebita|non-gaap)", plain)
            )
            if is_earnings:
                results.append(
                    {
                        "filename": fname,
                        "filing_date": fmeta.get("filing_date"),
                        "accession": acc,
                        "raw_html": raw_html,
                    }
                )
                break
    return results
