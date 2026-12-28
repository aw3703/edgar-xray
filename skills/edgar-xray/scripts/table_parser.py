"""Zero-dependency HTML <table> structural parser for SEC DEF 14A Summary Compensation & 10-K Segment Disaggregation."""

from __future__ import annotations

import html
from html.parser import HTMLParser
import re


_UNIT_THOUSANDS_RE = re.compile(r"\(\s*(?:\$|\b(?:dollars?|amounts?)\b)?[^)]{0,30}\bin\s+thousands\b", re.IGNORECASE)
_UNIT_MILLIONS_RE = re.compile(r"\(\s*(?:\$|\b(?:dollars?|amounts?)\b)?[^)]{0,30}\bin\s+millions\b", re.IGNORECASE)
_UNIT_BILLIONS_RE = re.compile(r"\(\s*(?:\$|\b(?:dollars?|amounts?)\b)?[^)]{0,30}\bin\s+billions\b", re.IGNORECASE)

_YEAR_TOK_RE = re.compile(r"\b(?:FY)?(20[12]\d)\b")
_FOOTNOTE_CELL_RE = re.compile(r"^(?:\(\s*(?:\d{1,2}|[a-z])\s*\)|\*+|dagger|‡|†|\[\d{1,2}\])$", re.IGNORECASE)

# Title continuation cues for SEC SCT multi-row executives (e.g. NVDA/WMT split Name vs Title onto row 2)
_TITLE_WORD_RE = re.compile(
    r"\b(?:president|ceo|cfo|coo|cto|cio|cmo|evp|svp|vp|chief|executive|operating|financial|accounting|"
    r"technology|officer|chairman|chair|co-ceo|vice|senior|principal|interim|acting|former|director|"
    r"general|counsel|secretary|treasurer|global|americas|emea|apac|walmart|u\.?s\.?|international|"
    r"group|division|segment|manufacturing|technoking|and|of|the|at)\b",
    re.IGNORECASE,
)

# Parent vs subsidiary/co-CEO distinction for choosing the principal executive
_SUB_CEO_RE = re.compile(
    r"\b(?:co-ceo|ceo,\s*(?:walmart\s+u\.s\.|awm|asset|commercial|consumer|international|americas|emea|apac)|"
    r"president\s+and\s+ceo,\s*(?:walmart|international|u\.s\.))\b",
    re.IGNORECASE,
)
_CEO_TITLE_RE = re.compile(r"\b(?:chief\s+executive\s+officer|ceo|principal\s+executive\s+officer)\b", re.IGNORECASE)


class _HTMLTableExtractor(HTMLParser):
    """Lightweight stdlib HTML table extractor that ignores <sup> footnotes and captures pre-table headings."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.in_tr = False
        self.in_cell = False
        self.sup_depth = 0
        self.skip_depth = 0
        self.tables: list[tuple[str, list[list[str]]]] = []
        self.cur_rows: list[list[str]] = []
        self.cur_row: list[str] = []
        self.cur_cell: list[str] = []
        self.pre_buf: list[str] = []
        self.cur_pre = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in {"script", "style"}:
            self.skip_depth += 1
            return
        if t == "sup":
            self.sup_depth += 1
            return
        if t == "table":
            if self.depth == 0:
                self.cur_rows = []
                self.cur_pre = " ".join(" ".join(self.pre_buf).split())[-700:]
            self.depth += 1
        elif t == "tr" and self.depth == 1:
            self.in_tr = True
            self.cur_row = []
        elif t in {"td", "th"} and self.in_tr and self.depth == 1:
            self.in_cell = True
            self.cur_cell = []
        elif t in {"br", "p", "div", "li"}:
            if self.in_cell and self.depth == 1:
                self.cur_cell.append(" ")
            elif self.depth == 0 and self.pre_buf:
                self.pre_buf.append(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in {"script", "style"} and self.skip_depth > 0:
            self.skip_depth -= 1
            return
        if t == "sup" and self.sup_depth > 0:
            self.sup_depth -= 1
            return
        if t in {"td", "th"} and self.in_cell and self.depth == 1:
            txt = "".join(self.cur_cell).replace("\u200b", " ").replace("\xa0", " ").replace("\ufeff", " ")
            txt = re.sub(r"\s+", " ", html.unescape(txt)).strip()
            self.cur_row.append(txt)
            self.in_cell = False
        elif t == "tr" and self.in_tr and self.depth == 1:
            if any(c for c in self.cur_row):
                self.cur_rows.append(self.cur_row)
            self.in_tr = False
        elif t == "table" and self.depth > 0:
            self.depth -= 1
            if self.depth == 0 and self.cur_rows:
                self.tables.append((self.cur_pre, self.cur_rows))

    def handle_data(self, data: str) -> None:
        if self.skip_depth > 0 or self.sup_depth > 0:
            return
        if self.in_cell and self.depth == 1:
            self.cur_cell.append(data)
        elif self.depth == 0:
            s = data.replace("\u200b", " ").replace("\xa0", " ").replace("\ufeff", " ").strip()
            if s:
                self.pre_buf.append(s)
                if len(self.pre_buf) > 90:
                    self.pre_buf = self.pre_buf[-60:]


def extract_html_tables(raw_html: str) -> list[tuple[str, list[list[str]]]]:
    """Extract all top-level tables from SEC HTML with preceding context and stripped <sup> markers."""
    if not raw_html:
        return []
    parser = _HTMLTableExtractor()
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:
        return parser.tables
    return parser.tables


def _clean_cells(row: list[str]) -> list[str]:
    out: list[str] = []
    for raw in row:
        tok = re.sub(r"\s+", " ", raw).strip()
        if not tok or tok == "$":
            continue
        if tok == "%":
            if out:
                out[-1] = out[-1] + "%"
            continue
        if _FOOTNOTE_CELL_RE.match(tok):
            continue
        out.append(tok)
    return out


def _parse_num_token(tok: str, dash_as_zero: bool = False) -> float | None:
    """Parse SEC formatted numbers like '$82,056', '(1,723)', '1,497,627', or '—'."""
    s = re.sub(r"\(\s*[a-z0-9]{1,2}\s*\)$", "", tok.strip()).strip()
    if s in {"—", "–", "-", "--", "n/a", "N/A"}:
        return 0.0 if dash_as_zero else None
    if s.endswith("%"):
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    s = s.replace("$", "").replace(",", "").replace(" ", "")
    if not s:
        return None
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", s):
        return None
    try:
        val = float(s)
        return -val if neg else val
    except ValueError:
        return None


def _detect_unit_scale(text_blob: str) -> float:
    if _UNIT_BILLIONS_RE.search(text_blob):
        return 1_000_000_000.0
    if _UNIT_MILLIONS_RE.search(text_blob):
        return 1_000_000.0
    if _UNIT_THOUSANDS_RE.search(text_blob):
        return 1_000.0
    return 1.0


# ---------------------------------------------------------------------------
# 1. DEF 14A Summary Compensation Table (SCT) Extractor
# ---------------------------------------------------------------------------

def _is_title_continuation(label: str) -> bool:
    stripped = _TITLE_WORD_RE.sub(" ", label)
    stripped = re.sub(r"[^A-Za-z]+", " ", stripped).strip()
    # If removing title words leaves fewer than 2 words of >=2 chars (e.g. "President and CEO" -> ""), it is a title line
    rem_words = [w for w in stripped.split() if len(w) >= 2]
    if not rem_words:
        return True
    # Also detect leading role prefixes like "EVP, Operations"
    if re.match(r"^(?:President|Chief|CEO|CFO|COO|CTO|EVP|SVP|VP|Executive|Senior|Principal|Chairman|Interim|Former|Co-CEO|Walmart)\b", label.strip(), re.IGNORECASE):
        return len(rem_words) <= 2
    return False


def _extract_person_name(label: str) -> str:
    # Split before common title tokens even when HTML lacks whitespace (e.g., "Nikesh AroraChief Executive Officer")
    cleaned = re.split(
        r"(?=(?:Co-Chief\b|Co-President\b|Co-Founder\b|Technoking\b|Chairman\b|Chief\b|President\b|CEO\b|CFO\b|EVP\b|SVP\b|Principal\b|Interim\b|Co-CEO\b))",
        label,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    cleaned = re.sub(r"[\s,;:|/–—-]+$", "", cleaned).strip()
    cleaned = re.sub(r"\s+\b(?:co|former|retired)\s*$", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned or label.strip()


def extract_sct_ceo_comp(
    raw_proxy_html: str,
    annual_records: list[dict] | None = None,
) -> dict:
    """Parse official SEC DEF 14A Summary Compensation Table and detect Pay-for-Non-Performance Divergence."""
    if not raw_proxy_html:
        return {"available": False, "reason": "Empty DEF 14A HTML."}

    tables = extract_html_tables(raw_proxy_html)
    best_exec_blocks: list[dict] = []
    sct_scale = 1.0

    for pre_txt, raw_rows in tables:
        if len(raw_rows) < 3:
            continue
        cleaned_rows = [_clean_cells(r) for r in raw_rows]
        cleaned_rows = [r for r in cleaned_rows if r]
        if len(cleaned_rows) < 3:
            continue

        # Official Summary Compensation Table must have Year + Salary + Total + (Stock or Option or All Other)
        hdr_idx = None
        for r_i in range(min(4, len(cleaned_rows))):
            r_low = " ".join(cleaned_rows[r_i]).lower()
            if (
                "year" in r_low
                and "salary" in r_low
                and "total" in r_low
                and any(k in r_low for k in ("stock", "option", "non-equity", "all other", "bonus"))
            ):
                hdr_idx = r_i
                break
        if hdr_idx is None:
            continue

        hdr_row = cleaned_rows[hdr_idx]
        hdr_yr_col = None
        for c_i, c_txt in enumerate(hdr_row):
            if "year" in c_txt.lower():
                hdr_yr_col = c_i
                break
        if hdr_yr_col is None:
            continue

        post_hdr = [c.lower() for c in hdr_row[hdr_yr_col + 1:]]
        if len(post_hdr) < 3:
            continue

        def _find_col(keywords: tuple[str, ...]) -> int | None:
            for idx_c, h in enumerate(post_hdr):
                if any(kw in h for kw in keywords):
                    return idx_c
            return None

        col_salary = _find_col(("salary",))
        col_stock = _find_col(("stock award", "stock"))
        col_option = _find_col(("option award", "option"))
        col_total = None
        for idx_c in range(len(post_hdr) - 1, -1, -1):
            if "total" in post_hdr[idx_c]:
                col_total = idx_c
                break
        if col_total is None:
            continue

        scale = _detect_unit_scale(pre_txt + " " + " ".join(" ".join(r) for r in cleaned_rows[: hdr_idx + 1]))

        blocks: list[dict] = []
        for row in cleaned_rows[hdr_idx + 1:]:
            yr_col = None
            yr_val = None
            for c_i in range(min(3, len(row))):
                m_yr = _YEAR_TOK_RE.fullmatch(row[c_i].strip()) or _YEAR_TOK_RE.match(row[c_i].strip())
                if m_yr and len(row[c_i].strip()) <= 8:
                    yr_col = c_i
                    yr_val = int(m_yr.group(1))
                    break
            if yr_col is None or yr_val is None:
                # Could be a title-only row with no year; attach to latest block if present
                if blocks and row and len(row) <= 2:
                    blocks[-1]["title_blob"] += " " + " ".join(row)
                continue

            label_parts = [p for p in row[:yr_col] if p]
            label_str = " ".join(label_parts).strip()
            vals = row[yr_col + 1:]
            # Strip stray CSS-styled footnote numbers/letters (e.g. JPM '6' cell before Total) when extra cells exist
            if len(vals) > len(post_hdr):
                vals = [
                    v
                    for v in vals
                    if not (
                        (v.isdigit() and 1 <= int(v) <= 25)
                        or (len(v) == 1 and v.isalpha())
                    )
                ]
            if len(vals) < len(post_hdr):
                continue

            total_raw = _parse_num_token(vals[col_total], dash_as_zero=True)
            if total_raw is None:
                continue
            salary_raw = _parse_num_token(vals[col_salary], dash_as_zero=True) if col_salary is not None else 0.0
            stock_raw = _parse_num_token(vals[col_stock], dash_as_zero=True) if col_stock is not None else 0.0
            opt_raw = _parse_num_token(vals[col_option], dash_as_zero=True) if col_option is not None else 0.0

            rec = {
                "year": yr_val,
                "total_usd": (total_raw or 0.0) * scale,
                "salary_usd": (salary_raw or 0.0) * scale,
                "stock_awards_usd": (stock_raw or 0.0) * scale,
                "option_awards_usd": (opt_raw or 0.0) * scale,
                "equity_awards_usd": ((stock_raw or 0.0) + (opt_raw or 0.0)) * scale,
            }

            if label_str:
                if blocks and _is_title_continuation(label_str):
                    blocks[-1]["title_blob"] += " " + label_str
                    blocks[-1]["rows"].append(rec)
                else:
                    blocks.append(
                        {
                            "raw_label": label_str,
                            "name": _extract_person_name(label_str),
                            "title_blob": label_str,
                            "rows": [rec],
                        }
                    )
            elif blocks:
                blocks[-1]["rows"].append(rec)

        if blocks and any(len(b["rows"]) >= 2 for b in blocks):
            best_exec_blocks = blocks
            sct_scale = scale
            break

    if not best_exec_blocks:
        return {"available": False, "reason": "No multi-year DEF 14A Summary Compensation Table parsed."}

    # Select parent CEO: prefer first block with CEO title that isn't a segment/co-CEO; else first block with CEO title; else block 0
    ceo_block = None
    for b in best_exec_blocks:
        tb = b["title_blob"]
        if _CEO_TITLE_RE.search(tb) and not _SUB_CEO_RE.search(tb):
            ceo_block = b
            break
    if ceo_block is None:
        for b in best_exec_blocks:
            if _CEO_TITLE_RE.search(b["title_blob"]):
                ceo_block = b
                break
    if ceo_block is None:
        ceo_block = best_exec_blocks[0]

    hist_by_yr: dict[int, dict] = {}
    for r in ceo_block["rows"]:
        # Prefer first row seen for each year (avoids footnote duplicate)
        if r["year"] not in hist_by_yr:
            hist_by_yr[r["year"]] = r
    hist = [hist_by_yr[y] for y in sorted(hist_by_yr.keys(), reverse=True)]
    if not hist:
        return {"available": False, "reason": "CEO compensation rows empty."}

    latest = hist[0]
    prior = hist[1] if len(hist) >= 2 else None
    yoy_chg = (
        (latest["total_usd"] - prior["total_usd"]) / prior["total_usd"]
        if (prior is not None and prior["total_usd"] > 0)
        else None
    )
    eq_share = (
        latest["equity_awards_usd"] / latest["total_usd"]
        if latest["total_usd"] > 0
        else None
    )

    div_flag = False
    div_note = None
    if annual_records and len(annual_records) >= 2 and yoy_chg is not None and latest["total_usd"] >= 5_000_000.0:
        f_cur = annual_records[-1]
        f_prev = annual_records[-2]
        ni_cur = f_cur.get("net_income")
        ni_prev = f_prev.get("net_income")
        rev_cur = f_cur.get("revenue")
        rev_prev = f_prev.get("revenue")
        rev_yoy = ((rev_cur - rev_prev) / rev_prev) if (rev_cur is not None and rev_prev and rev_prev > 0) else None
        ni_yoy = ((ni_cur - ni_prev) / abs(ni_prev)) if (ni_cur is not None and ni_prev and abs(ni_prev) > 1e-6) else None
        weak_perf = bool(
            (ni_cur is not None and ni_cur <= 0.0)
            or (ni_yoy is not None and ni_yoy <= -0.10)
            or (rev_yoy is not None and rev_yoy <= -0.03)
        )
        if yoy_chg >= 0.25 and weak_perf:
            div_flag = True
            perf_bits = []
            if rev_yoy is not None:
                perf_bits.append(f"Rev {rev_yoy:+.1%}")
            if ni_yoy is not None:
                perf_bits.append(f"GAAP NI {ni_yoy:+.1%}")
            elif ni_cur is not None:
                perf_bits.append(f"GAAP NI ${ni_cur / 1e6:,.1f}M")
            div_note = (
                f"Pay-for-Non-Performance Divergence: CEO total comp jumped {yoy_chg:+.1%} YoY "
                f"(${prior['total_usd'] / 1e6:.2f}M -> ${latest['total_usd'] / 1e6:.2f}M) while {', '.join(perf_bits)}."
            )

    return {
        "available": True,
        "ceo_name": ceo_block["name"],
        "ceo_title_raw": ceo_block["title_blob"],
        "unit_scale": sct_scale,
        "latest_year": latest["year"],
        "latest_total_usd": latest["total_usd"],
        "latest_salary_usd": latest["salary_usd"],
        "latest_equity_awards_usd": latest["equity_awards_usd"],
        "equity_pay_share_pct": eq_share,
        "prior_year": prior["year"] if prior else None,
        "prior_total_usd": prior["total_usd"] if prior else None,
        "yoy_total_change_pct": yoy_chg,
        "executives_parsed": len(best_exec_blocks),
        "history": hist[:3],
        "pay_performance_divergence_flag": div_flag,
        "pay_divergence_note": div_note,
    }


# ---------------------------------------------------------------------------
# 2. 10-K / 20-F ASC 280 Business Segment & Product Disaggregation Extractor
# ---------------------------------------------------------------------------

_SEG_BLACKLIST_RE = re.compile(
    r"\b(?:warranty|accrued|lease\s+liabilit|right-of-use|goodwill|intangible\s+assets?|deferred\s+tax|"
    r"income\s+taxes?|long-term\s+debt|maturities\s+of|stock-based\s+compensation|share\s+repurchase|"
    r"unrecorded\s+purchase|contractual\s+obligations|valuation\s+allowance|balance\s+sheet|"
    r"operating\s+expenses\b|selling,\s*general|research\s+and\s+development|receivables)\b",
    re.IGNORECASE,
)
_SEG_CONTEXT_RE = re.compile(
    r"\b(?:reportable\s+segments?|business\s+segments?|operating\s+segments?|"
    r"disaggregation\s+of\s+revenue|revenue\s+by\s+(?:reportable\s+)?segment|"
    r"revenues?\s+(?:and\s+gross\s+profit\s+)?by\s+(?:reportable\s+)?segment|"
    r"groups\s+of\s+similar\s+products|product\s+and\s+service|segment\s+data)\b",
    re.IGNORECASE,
)
_SEG_RECON_SKIP_RE = re.compile(
    r"\b(?:unallocated|eliminations?|intersegment|corporate\s+and\s+other|reconciling|all\s+other\s+segments?)\b",
    re.IGNORECASE,
)
_SEG_GRAND_TOTAL_RE = re.compile(
    r"^(?:total(?:\s+(?:consolidated|segment|net))?\s+(?:revenues?|sales|net\s+sales)|total)\b",
    re.IGNORECASE,
)
_SEG_SECTION_STOP_RE = re.compile(
    r"^(?:operating\s+income|earnings/?\(?loss\)?\s+from\s+operations|income\s+from\s+operations|"
    r"segment\s+(?:operating\s+)?(?:income|profit|margin|assets)|cost\s+of\s+(?:revenues?|sales)|gross\s+profit)\b",
    re.IGNORECASE,
)
_SEG_GEO_ONLY_RE = re.compile(r"\b(?:geograph(?:ic|y)|theater|region|country|countries)\b", re.IGNORECASE)
_SEG_NON_REV_PRE_RE = re.compile(
    r"\b(?:single\s+operating\s+segment|unearned\s+revenue|long-lived\s+assets|right-of-use\s+assets|"
    r"goodwill|capital\s+expenditures|depreciation\s+and\s+amortization|summary\s+results\s+of\s+operations|"
    r"property\s+and\s+equipment|segment\s+assets)\b",
    re.IGNORECASE,
)
_SEG_PNL_BS_ROW_RE = re.compile(
    r"^(?:revenues?|net\s+sales|total\s+revenues?|gross\s+margin|goodwill|intangible\s+assets?|"
    r"sales\s+and\s+marketing|technology\s+and\s+development|research\s+and\s+development|"
    r"general\s+and\s+administrative|compensation\s+and\s+benefits|interest\s+expense|"
    r"other\s+segment\s+items|fuel|consolidated|energy\s+operations|real\s+estate\s+operating)\b",
    re.IGNORECASE,
)
_SEG_GEO_ROW_RE = re.compile(
    r"^(?:united\s+states|u\.?s\.?(?:\s+operations)?|non-u\.?s\.?(?:\s+operations)?|domestic|international|"
    r"other\s+international|rest\s+of\s+(?:the\s+)?world|americas|other\s+americas|north\s+america|latin\s+america|"
    r"europe|emea|apac|asia(?:\s+pacific)?|china|greater\s+china|germany|japan|canada|mexico|united\s+kingdom)\b",
    re.IGNORECASE,
)


def _extract_year_cols(hdr_rows: list[list[str]]) -> tuple[int, int, int, int, int] | None:
    """Identify (hdr_row_idx, latest_yr, latest_val_slot, prior_yr, prior_val_slot) from top header rows."""
    for r_i, row in enumerate(hdr_rows[:4]):
        low_row = [c.lower() for c in row]
        yr_slots: list[tuple[int, int]] = []
        slot = 0
        # Drop leading label token like 'Years Ended December 31,' or 'Year Ended'
        start_idx = 0
        if low_row and (
            any(k in low_row[0] for k in ("year", "period", "dollar", "in millions", "in thousands", "segment"))
            and not _YEAR_TOK_RE.fullmatch(row[0].strip())
        ):
            start_idx = 1

        for c_txt in row[start_idx:]:
            low = c_txt.lower()
            m_yr = _YEAR_TOK_RE.search(c_txt)
            # Dates like "Jan 25, 2026" -> extract 2026
            if m_yr and not any(bad in low for bad in ("%", "change", "basis")):
                yr_slots.append((int(m_yr.group(1)), slot))
                slot += 1
            elif any(ch in low for ch in ("change", "variance", "%")):
                slot += 1

        # Deduplicate years preserving first occurrence slot
        by_yr: dict[int, int] = {}
        for yr, sl in yr_slots:
            if yr not in by_yr:
                by_yr[yr] = sl
        if len(by_yr) >= 2:
            sorted_yrs = sorted(by_yr.keys(), reverse=True)
            l_yr, p_yr = sorted_yrs[0], sorted_yrs[1]
            return r_i, l_yr, by_yr[l_yr], p_yr, by_yr[p_yr]
    return None


def _row_num_vals(row: list[str]) -> tuple[str, list[float]]:
    """Return (label_text, list_of_numeric_values) from a cleaned table row."""
    if not row:
        return "", []
    first_num_idx = None
    for idx, tok in enumerate(row):
        # Skip row[0] if label itself starts with text; check parseable numeric cell after col 0 (or col 0 only if numeric-only)
        if idx == 0 and any(ch.isalpha() for ch in tok):
            continue
        if _parse_num_token(tok, dash_as_zero=True) is not None and not tok.endswith("%"):
            first_num_idx = idx
            break
    if first_num_idx is None:
        return " ".join(row).strip(), []
    label = " ".join(row[:first_num_idx]).strip()
    nums: list[float] = []
    for tok in row[first_num_idx:]:
        if tok.endswith("%"):
            continue
        val = _parse_num_token(tok, dash_as_zero=True)
        if val is not None:
            nums.append(val)
    return label, nums


def _parse_segment_candidate(pre_txt: str, raw_rows: list[list[str]]) -> dict | None:
    cleaned_rows = [_clean_cells(r) for r in raw_rows]
    cleaned_rows = [r for r in cleaned_rows if r]
    if len(cleaned_rows) < 4:
        return None

    tight_pre = pre_txt[-130:].lower()
    very_tight_pre = pre_txt[-90:].lower()
    non_rev_pre = pre_txt[-160:].lower()
    has_explicit_rev_disagg = bool(
        re.search(
            r"\b(?:revenues?|net\s+sales)\s+(?:and\s+gross\s+profit\s+)?(?:by|classified\s+by)\b|\bdisaggregation\s+of\s+revenue\b",
            tight_pre,
        )
    )
    if _SEG_NON_REV_PRE_RE.search(non_rev_pre) and not has_explicit_rev_disagg:
        return None

    blob = (pre_txt + " " + " ".join(" ".join(r) for r in cleaned_rows[:5])).lower()
    if _SEG_BLACKLIST_RE.search(blob) and not _SEG_CONTEXT_RE.search(blob):
        return None
    if not (_SEG_CONTEXT_RE.search(blob) or ("segment" in blob and ("revenue" in blob or "net sales" in blob))):
        return None

    yr_info = _extract_year_cols(cleaned_rows[:4])
    if yr_info is None:
        return None
    hdr_idx, latest_yr, l_slot, prior_yr, p_slot = yr_info
    max_slot = max(l_slot, p_slot)

    scale = _detect_unit_scale(pre_txt + " " + " ".join(" ".join(r) for r in cleaned_rows[:4]))

    # Parse both Layout 1 (row-per-segment) and Layout 2 (section-header-per-segment like TSLA)
    data_rows = cleaned_rows[hdr_idx + 1:]

    # Detect Layout 2: multiple "Revenues" / "Net sales" rows preceded by section-header labels
    rev_label_indices = [
        i
        for i, r in enumerate(data_rows)
        if re.fullmatch(r"(?:revenues?|total\s+revenues?|net\s+sales)", _row_num_vals(r)[0], re.IGNORECASE)
        and len(_row_num_vals(r)[1]) > max_slot
    ]

    segments_raw: list[dict] = []
    if len(rev_label_indices) >= 2:
        # Layout 2: section-header-per-segment (TSLA 'Automotive segment' / WMT 'Walmart U.S.')
        cur_seg = None
        for r in data_rows:
            lbl, nums = _row_num_vals(r)
            if not nums and lbl:
                low_l = lbl.lower()
                if re.match(r"^(?:consolidated|reconcil|corporate\s+and\s+(?:support|other))", low_l):
                    cur_seg = None
                elif not re.match(r"^(?:total)\b", low_l):
                    cur_seg = re.sub(r"\s+segment\s*$", "", lbl, flags=re.IGNORECASE).strip()
            elif nums and len(nums) > max_slot and cur_seg:
                low_l = lbl.lower()
                if re.fullmatch(r"(?:revenues?|net\s+sales)", low_l):
                    if not (segments_raw and segments_raw[-1]["name"] == cur_seg):
                        segments_raw.append(
                            {
                                "name": cur_seg,
                                "latest_rev": nums[l_slot],
                                "prior_rev": nums[p_slot],
                                "latest_profit": None,
                                "prior_profit": None,
                            }
                        )
                elif re.fullmatch(r"total\s+(?:revenues?|net\s+sales|segment\s+revenues?)", low_l):
                    # Prefer Total revenues when a segment has both Net sales and Membership income (e.g. WMT)
                    if segments_raw and segments_raw[-1]["name"] == cur_seg:
                        segments_raw[-1]["latest_rev"] = nums[l_slot]
                        segments_raw[-1]["prior_rev"] = nums[p_slot]
                    else:
                        segments_raw.append(
                            {
                                "name": cur_seg,
                                "latest_rev": nums[l_slot],
                                "prior_rev": nums[p_slot],
                                "latest_profit": None,
                                "prior_profit": None,
                            }
                        )
                elif segments_raw and segments_raw[-1]["name"] == cur_seg and re.search(
                    r"(?:gross\s+profit|operating\s+income|segment\s+profit)", low_l
                ):
                    segments_raw[-1]["latest_profit"] = nums[l_slot]
                    segments_raw[-1]["prior_profit"] = nums[p_slot]
    else:
        # Layout 1: row-per-segment
        pnl_bs_row_hits = 0
        first_data_lbl: str | None = None
        for r in data_rows:
            lbl, nums = _row_num_vals(r)
            if not lbl:
                continue
            low_l = lbl.lower()
            if _SEG_SECTION_STOP_RE.match(low_l):
                break
            if not nums:
                continue
            if _SEG_GRAND_TOTAL_RE.match(low_l):
                break
            if first_data_lbl is None:
                first_data_lbl = low_l
            if _SEG_PNL_BS_ROW_RE.match(low_l):
                pnl_bs_row_hits += 1
                continue
            if low_l.startswith("total ") or low_l.endswith(" percentage change") or "%" in low_l:
                continue
            if len(nums) <= max_slot:
                continue
            if _SEG_RECON_SKIP_RE.search(lbl):
                continue
            # Filter obvious expense/percentage rows
            if any(exp in low_l for exp in ("cost of ", "operating expense", "gross profit", "operating income", "amortization", "depreciation")):
                pnl_bs_row_hits += 1
                continue
            segments_raw.append(
                {
                    "name": lbl,
                    "latest_rev": nums[l_slot],
                    "prior_rev": nums[p_slot],
                    "latest_profit": None,
                    "prior_profit": None,
                }
            )
        if pnl_bs_row_hits >= 2 or (first_data_lbl and re.match(r"^(?:goodwill|revenues?)\b", first_data_lbl)):
            return None

    pos_segs = [s for s in segments_raw if s["latest_rev"] > 0]
    if len(pos_segs) < 2:
        return None

    geo_row_hits = sum(1 for s in pos_segs if _SEG_GEO_ROW_RE.search(s["name"].strip()))
    explicit_seg_hdr = bool(re.search(r"\b(?:reportable|operating|business)\s+segments?\b", tight_pre))
    explicit_prod_hdr = bool(
        re.search(
            r"\b(?:product\s+and\s+service|products\s+and\s+services|similar\s+products|product\s+categor|by\s+product)\b",
            tight_pre,
        )
    )
    all_rows_geo = geo_row_hits == len(pos_segs)
    is_geo = bool(
        all_rows_geo
        or (geo_row_hits * 2 >= len(pos_segs) and not explicit_seg_hdr)
        or (
            _SEG_GEO_ONLY_RE.search(very_tight_pre)
            and not explicit_prod_hdr
            and (not explicit_seg_hdr or "geography" in very_tight_pre)
        )
    )
    if is_geo:
        kind = "GEOGRAPHIC_DISAGGREGATION"
    elif explicit_prod_hdr and not explicit_seg_hdr and len(rev_label_indices) < 2:
        kind = "PRODUCT_DISAGGREGATION"
    elif len(rev_label_indices) >= 2 or explicit_seg_hdr:
        kind = "REPORTABLE_SEGMENTS"
    elif "product" in tight_pre or "disaggregation" in tight_pre or "product" in blob or "disaggregation" in blob:
        kind = "PRODUCT_DISAGGREGATION"
    else:
        kind = "REPORTABLE_SEGMENTS"
    score = 30 if kind == "REPORTABLE_SEGMENTS" else (22 if kind == "PRODUCT_DISAGGREGATION" else 8)
    if scale > 1.0:
        score += 10
    if len(pos_segs) >= 3:
        score += 5

    return {
        "kind": kind,
        "base_score": score,
        "latest_year": latest_yr,
        "prior_year": prior_yr,
        "scale": scale,
        "raw_segments": pos_segs,
    }


def extract_segment_table(
    raw_10k_html: str,
    consolidated_revenue: float | None = None,
) -> dict:
    """Parse ASC 280 Business Segment or Product Revenue Disaggregation table and flag Hidden Segment Erosion."""
    if not raw_10k_html:
        return {"available": False, "reason": "Empty 10-K/20-F HTML."}

    tables = extract_html_tables(raw_10k_html)
    best: dict | None = None
    best_score = -10_000.0

    for pre_txt, raw_rows in tables:
        cand = _parse_segment_candidate(pre_txt, raw_rows)
        if cand is None:
            continue

        sum_raw = sum(s["latest_rev"] for s in cand["raw_segments"])
        scale = cand["scale"]
        recon_ratio = None
        if consolidated_revenue and consolidated_revenue > 0 and sum_raw > 0:
            # Auto-infer millions/thousands if scale marker lived outside immediate pre-text window
            if scale == 1.0 and sum_raw < 5_000_000 and consolidated_revenue > 10_000_000:
                for trial in (1_000_000.0, 1_000.0):
                    r_t = (sum_raw * trial) / consolidated_revenue
                    if 0.70 <= r_t <= 1.30:
                        scale = trial
                        break
            recon_ratio = (sum_raw * scale) / consolidated_revenue
            if recon_ratio < 0.50 or recon_ratio > 1.45:
                continue
        score = cand["base_score"]
        if recon_ratio is not None:
            # Tighter reconciliation to audited GAAP consolidated revenue earns highest priority
            score += max(0.0, 60.0 - abs(1.0 - recon_ratio) * 120.0)
        if score > best_score:
            best_score = score
            cand["final_scale"] = scale
            cand["recon_ratio"] = recon_ratio
            best = cand

    if best is None:
        return {"available": False, "reason": "No reconciled ASC 280 segment/product revenue table matched."}

    scale = best["final_scale"]
    segs_scaled: list[dict] = []
    for s in best["raw_segments"]:
        seg_name = re.sub(r"(?:\(\s*(?:\d{1,2}|[a-z])\s*\))+$", "", s["name"]).strip()
        l_rev = s["latest_rev"] * scale
        p_rev = s["prior_rev"] * scale
        yoy = ((l_rev - p_rev) / p_rev) if p_rev > 0 else None
        l_prof = (s["latest_profit"] * scale) if s["latest_profit"] is not None else None
        p_prof = (s["prior_profit"] * scale) if s["prior_profit"] is not None else None
        p_yoy = ((l_prof - p_prof) / abs(p_prof)) if (l_prof is not None and p_prof is not None and abs(p_prof) > 1e-6) else None
        segs_scaled.append(
            {
                "name": seg_name,
                "latest_rev": l_rev,
                "prior_rev": p_rev,
                "yoy_growth": yoy,
                "latest_profit": l_prof,
                "prior_profit": p_prof,
                "profit_yoy": p_yoy,
            }
        )

    tot_l = sum(s["latest_rev"] for s in segs_scaled)
    tot_p = sum(s["prior_rev"] for s in segs_scaled)
    total_yoy = ((tot_l - tot_p) / tot_p) if tot_p > 0 else None
    for s in segs_scaled:
        s["rev_share_pct"] = (s["latest_rev"] / tot_l) if tot_l > 0 else None
    segs_scaled.sort(key=lambda d: d["latest_rev"], reverse=True)

    top_seg = segs_scaled[0]
    top_share = top_seg.get("rev_share_pct") or 0.0
    conc_flag = bool(top_share >= 0.85)

    contracting = [
        s
        for s in segs_scaled
        if (s.get("rev_share_pct") or 0.0) >= 0.20 and s.get("yoy_growth") is not None and s["yoy_growth"] <= -0.05
    ]
    fast_growers = [
        s
        for s in segs_scaled
        if (s.get("rev_share_pct") or 0.0) >= 0.10 and s.get("yoy_growth") is not None and s["yoy_growth"] >= 0.10
    ]
    hidden_erosion = bool(
        len(segs_scaled) >= 2
        and contracting
        and ((total_yoy is not None and total_yoy >= -0.02) or bool(fast_growers))
    )

    flags: list[str] = []
    if conc_flag:
        flags.append(
            f"Segment Revenue Concentration: '{top_seg['name']}' contributes {top_share:.1%} of segment revenue (YoY {top_seg['yoy_growth']:+.1%})."
            if top_seg.get("yoy_growth") is not None
            else f"Segment Revenue Concentration: '{top_seg['name']}' contributes {top_share:.1%} of segment revenue."
        )
    if hidden_erosion:
        worst = min(contracting, key=lambda s: s["yoy_growth"])
        driver_note = (
            f"while '{fast_growers[0]['name']}' grew {fast_growers[0]['yoy_growth']:+.1%}"
            if fast_growers
            else f"vs consolidated segment YoY {total_yoy:+.1%}"
        )
        flags.append(
            f"Hidden Segment Erosion: Core segment '{worst['name']}' ({worst['rev_share_pct']:.1%} share) contracted {worst['yoy_growth']:+.1%} YoY {driver_note}."
        )

    return {
        "available": True,
        "table_kind": best["kind"],
        "latest_year": best["latest_year"],
        "prior_year": best["prior_year"],
        "unit_scale": scale,
        "reconciliation_ratio": best["recon_ratio"],
        "total_segment_revenue": tot_l,
        "total_segment_yoy": total_yoy,
        "segments": segs_scaled[:8],
        "largest_segment_name": top_seg["name"],
        "largest_segment_share_pct": top_share,
        "largest_segment_yoy": top_seg.get("yoy_growth"),
        "segment_concentration_flag": conc_flag,
        "hidden_segment_erosion_flag": hidden_erosion,
        "segment_flags": flags,
    }
