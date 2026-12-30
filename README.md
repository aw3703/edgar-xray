# edgar-xray

**Zero-dependency SEC EDGAR financial X-ray, implied-growth reverse-engineering, 10-K/20-F footnote diffing, and forensic accounting CLI + Agent Skill for US equities.**

`edgar-xray` runs on **Python 3.10+ using only the standard library** (`0 pip install`, `$0/month`, no API keys). It pulls primary SEC EDGAR XBRL & HTML filings (`10-K`, `20-F`, `10-Q`, `8-K`, `6-K`, `DEF 14A`, `Form 4`, `Form 144`, `SC 13D/13G`), reconciles operating vs. financing balance sheet identities to `$0.00`, strips dual-class share and sub-segment parsing traps, diffs two years of filings, and outputs reproducible Markdown screens or citation-grounded LLM interrogation dossiers.

---

## 30-Second Quickstart

Per SEC EDGAR Fair Access Policy, export `SEC_EDGAR_USER_AGENT` with an application name and contact email before running:

```bash
export SEC_EDGAR_USER_AGENT="MyResearchApp/1.0 (you@domain.com)"

# 1. Core Accounting Value, Balance-Sheet Identity Audit & Implied Growth
python3 skills/edgar-xray/scripts/value_engine.py BRK-B

# 2. Full X-Ray: Multi-Class R1 Shares + FilingSummary Segments + 2Y 10-K Diff + Alt-Data
python3 skills/edgar-xray/scripts/xray_engine.py NVDA --diff-10k --alt-data

# 3. Transaction-Cost-Ranked Watchlist -> Top-1 Frontier Interrogation Dossier
python3 skills/edgar-xray/scripts/xray_engine.py --watchlist NVDA,AVGO,PANW,SMCI,DUOL --sort-by implementable --interrogate-top 1
```

### Install as an Agent Skill

Compatible with Claude Code, Codex CLI, Cursor, and Antigravity (`skills.sh` / Open Agent Skills):

```bash
npx skills add aw3703/edgar-xray

# Or copy manually:
cp -R skills/edgar-xray ~/.agents/skills/    # Antigravity / Open Agent Skills
cp -R skills/edgar-xray ~/.claude/skills/    # Claude Code
cp -R skills/edgar-xray ~/.codex/skills/     # Codex CLI
```

---

## What It Catches on Live SEC Filings

Most lightweight SEC scripts trust top-level `companyfacts` JSON and naive HTML regexes. Verified live outputs below demonstrate four common structural failures caught deterministically (`Identity Audit Error = $0.0000`):

- **Multi-Class Cover-Page Share Recovery (`sec:R1.htm`)**: `BRK-B` and `CVNA` understate market cap if only single-class XBRL tags are read. Parsing `R1.htm` recovers `2,124,519,594` Class-B-equivalent shares for `BRK-B` (`$1,248.88B` Market Cap, `18.65x` P/E) and `1,103,261,100` Class A+B shares for `CVNA` (`$88.98B` Market Cap, `63.24x` P/E).
- **Hierarchical XBRL Segment Tables (`FilingSummary.xml` -> `R*.htm`)**: On `LLY`, `R48.htm` mixes therapeutic area subtotals (`Cardiometabolic Health`) with underlying product rows (`Product | U.S.` + `Product | Outside U.S.`). Collapsing hierarchical parent rollups produces leaf-level product revenue at exact `1.000` GAAP reconciliation (`Mounjaro $22.97B, +99.0% YoY`; `Zepbound $13.54B, +174.9%`; `Verzenio $5.72B, +7.8%`; `Trulicity $4.28B, -18.6%`).
- **Dual-Currency Foreign `20-F` & `6-K` Earnings Fallback (`--ads-ratio 8`)**: On `BABA`, `FilingSummary` resolves CNY-consistent segment YoY growth alongside USD levels (ratio `1.085`: `Alibaba China E-commerce Group 49.9%, +9.0%`; `All others 22.9%, -24.8%`; `Cloud intelligence group 14.2%, +34.0%`), with automatic `6-K` earnings release parsing when `8-K Item 2.02` is absent.
- **SEC Fails-to-Deliver & Reg SHO + User Consensus/Borrow Hooks**: Scans bi-monthly SEC `cnsfails` archives and Nasdaq Reg SHO threshold lists (`GME`: `11` FTD days, peak `$5.03M`; `NVDA`: `18` FTD days, peak `$50.79M`) alongside optional `--consensus-eps`, `--short-interest-pct`, and `--borrow-fee-bps` inputs.

### Point-in-Time Out-of-Sample Calibration (`as-of 2024-05-01`, 365d Forward)

Run cleanly without future data leakage via `python3 skills/edgar-xray/scripts/pit_validator.py --preset institutional20 --horizon-days 365`:

- **Coverage**: `20 / 20` equities resolved with strict `FY Cut < 2024-05-01` and `All Zero-Lookahead & Identity Invariants Passed: True`.
- **Single-Name Pre-Crisis Detection**: Flagged `SMCI` on `2024-05-01` (`FY Cut 2023-06-30`: `Dechow F = 1.80`, `Beneish M = -1.93`, `10` governance alerts) prior to its `-55.7%` 365-day return.
- **Cross-Sectional Rank IC & Tercile Spread (Net of `$10M` Block Impact)**:

| Factor | Alignment | N | Rank IC | `p-val` | Top Mean | Bot Mean | RT Impact | Net Spread |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Beneish M-Score | Lower=Clean | 18 | `+0.393` | `0.106` | `+67.0%` | `+8.0%` | `33 bps` | `+58.7%` |
| Piotroski F-Score | Higher=Bullish | 18 | `+0.349` | `0.156` | `+38.6%` | `+12.8%` | `26 bps` | `+25.6%` |
| Dechow F-Score | Lower=Clean | 18 | `+0.315` | `0.203` | `+42.9%` | `+17.8%` | `32 bps` | `+24.8%` |
| Implied Residual Growth (`g_imp`) | Lower=Cheap | 15 | `+0.129` | `0.648` | `+55.4%` | `+10.0%` | `32 bps` | `+45.1%` |
| Speculation Weight % | Lower=Anchored | 20 | `+0.002` | `0.995` | `+28.7%` | `+31.0%` | `30 bps` | `-2.6%` |
| Modern EM Flags | Lower=Clean | 20 | `-0.140` | `0.557` | `+28.3%` | `+18.5%` | `24 bps` | `+9.6%` |

> **Statistical Power Notice**: In an `N = 20` cross-section during an AI growth rally, quality/forensic screens show positive rank correlation while naive low-speculation valuation shows zero cross-sectional edge (`p = 0.995`), and no single factor reaches `p < 0.05`. Supply `--cases-file` with `>= 100` equities across multiple rebalance dates before calibrating factor weights.

---

## Example SEC Reports

Generated sample outputs checked into [`examples/`](examples/):

- **[examples/BRK-B_value_report.md](examples/BRK-B_value_report.md)** — `value_engine.py` screen for Berkshire Hathaway (`CIK 0001067983`, `SIC 6331`): recovers `2,124.5M` Class-B-equivalent shares via `sec:R1.htm` (`$1.26T` market cap at `$590.88`, `1.75x` P/B, `18.75x` P/E on `$66.97B` FY2025 GAAP NI), applies the `FINANCIAL_SECTOR_EXCLUDED` guardrail with `$0.00` identity error, and computes `40.7%` speculation weight (`8.55%` implied `g`) with `$270.31B` TTM revenue through `2026-09-30`.
- **[examples/LLY_segment_report.md](examples/LLY_segment_report.md)** — `xray_engine.py` report for Eli Lilly (`CIK 0000059478`, `SIC 2834`, `BIOTECH_PHARMA` lens, run with `--skip-10k --skip-form4`): shows `$1.27T` market cap (`$1,350.39`, `61.55x` P/E, `81.9%` speculation weight, `7.53%` implied `g`), `$0.00` identity audit on `$65.18B` FY2025 revenue (`47.7%` RNOA), `F-Score 7/9`, `Q = 14.56%`, `S-Score 0.929`, `$476.73/sh` probability-weighted lattice (`66.7%` option-dominated market cap), and `Dechow F = 1.60`.
- **[examples/NVDA_xray_report.md](examples/NVDA_xray_report.md)** — `xray_engine.py` report for NVIDIA (`CIK 0001045810`, `SIC 3674`, `SEMI_AI_HARDWARE` lens, run with `--skip-10k --skip-form4`): shows `$3.36T` market cap (`$140.11`, `28.01x` P/E, `60.3%` speculation weight), `FY2026` revenue `$215.94B` (`159.7%` RNOA, `$0.00` identity audit), `+168.1%` YoY finished-goods inventory skew, `$22.25B` non-marketable equity (`10.8%` of assets), `Beneish M = -1.15`, `2026-12-04` `NT 10-Q` narrative extraction, and 4-peer benchmarking (`AMD`, `AVGO`, `QCOM`, `INTC`).

---

## CLI Cookbook

```bash
# Trailing Twelve Months (TTM) + Q4 Hockey-Stick check & Foreign 20-F ADR adjustment
python3 skills/edgar-xray/scripts/value_engine.py NVDA --use-ttm
python3 skills/edgar-xray/scripts/value_engine.py BABA --ads-ratio 8 --diff-10k

# Sector models (SaaS post-SBC Rule-of-40, Semis inventory skew, Banks P/TBV, REITs AFFO, Biotech runway)
python3 skills/edgar-xray/scripts/xray_engine.py PANW --diff-10k --proxy-audit --alt-data
python3 skills/edgar-xray/scripts/xray_engine.py JPM --alt-data --skip-10k --skip-form4

# Unrecorded Real Options / Black-Scholes-rNPV hurdle & Optional Street Consensus / Short Borrow Inputs
python3 skills/edgar-xray/scripts/xray_engine.py TSLA --option-pv-b 900 --option-capex-b 150 --option-years 6 --option-vol 0.55 --option-prob 0.35
python3 skills/edgar-xray/scripts/xray_engine.py NVDA --diff-10k --consensus-eps 4.25 --short-interest-pct 1.15 --borrow-fee-bps 25

# Blinded Frontier-Model Interrogation Dossier & Delisted Direct-CIK Offline Screen
python3 skills/edgar-xray/scripts/xray_engine.py PANW --dossier --blind-mode
python3 skills/edgar-xray/scripts/xray_engine.py DELISTED --cik 0001618921 --no-quote

# Zero-Lookahead Point-in-Time Backtest & Custom Multi-Date Validation Sample
python3 skills/edgar-xray/scripts/xray_engine.py NVDA --as-of 2024-05-01 --skip-10k --skip-form4
python3 skills/edgar-xray/scripts/pit_validator.py --cases-file my_universe.csv --horizon-days 365
```

---

## Architecture & Module Map

| Module | Core Capabilities |
| :--- | :--- |
| [edgar_client.py](skills/edgar-xray/scripts/edgar_client.py) | SEC submissions & XBRL `companyfacts` client, `R1.htm` multi-class share parser, `FilingSummary.xml` segment fetcher, `8-K`/`6-K` earnings exhibits, split-adjusted `--as-of` historical chart slicing, `query1 -> query2` host failover, and polite rate throttling. |
| [value_engine.py](skills/edgar-xray/scripts/value_engine.py) | GAAP `$0.00` operating-vs-financing reformulation (`NOA`, `NFO`, `OLLEV`), negative-NOA float value, off-balance intangible capital tracking, unlevered valuation anchors, `g_implied`, competitive fade `w`, Piotroski F, CCC, DuPont, ADTV liquidity, and 6M risk metrics. |
| [xray_engine.py](skills/edgar-xray/scripts/xray_engine.py) | Orchestrator combining Q/S-Score, Dechow F, Benford `Chi2`, Modern EM flags, Form 4/144 + attention timing, borrow/squeeze playbook, Risk-Parity correlation watchlist, and top-N auto-interrogation. |
| [table_parser.py](skills/edgar-xray/scripts/table_parser.py) | Zero-dep HTML table parser for SEC `DEF 14A` Summary Compensation Tables and `10-K` / `20-F` / `FilingSummary` `R*.htm` segment/product tables (including dual-currency `20-F` FX alignment & hierarchical leaf deduplication). |
| [filing_diff.py](skills/edgar-xray/scripts/filing_diff.py) | Two-year `10-K`/`20-F` risk-section & footnote diffing, PCAOB auditor & CAM signature-bounded checks, Exhibit 21 / 8.1 offshore conduit diffing, Poison Pill / Item 408 / ASC 606 scans, and `8-K`/`6-K` directional guidance extraction. |
| [sector_models.py](skills/edgar-xray/scripts/sector_models.py) & [real_options.py](skills/edgar-xray/scripts/real_options.py) | SIC-routed vertical KPIs (SaaS, Semis, Banks, REITs, Biotech), 5Y probability-weighted lattices, multi-year revenue/earnings break-even hurdles, and Black-Scholes / rNPV real-option pricer. |
| [proxy_audit.py](skills/edgar-xray/scripts/proxy_audit.py) & [interrogation.py](skills/edgar-xray/scripts/interrogation.py) | Active share-pledging & CEO pay-for-non-performance proxy audits; token-budgeted `[E#]`/`[D#]`/`[M#]` audit dossiers with `--blind-mode` unmasking. |
| [alt_data.py](skills/edgar-xray/scripts/alt_data.py) & [pit_validator.py](skills/edgar-xray/scripts/pit_validator.py) | Official SEC FTD zip + Nasdaq Reg SHO lists, USASpending, Wikimedia, Hacker News `/api/v1/search`, CFPB, ClinicalTrials/OpenFDA; PIT Spearman Rank IC & Student-$t$ calibration engine. |

See [references/methodology.md](skills/edgar-xray/references/methodology.md) and [SKILL.md](skills/edgar-xray/SKILL.md) for formula definitions and agent orchestration instructions.

---

## Honest Methodological Boundaries

- **Financial Institutions (`SIC 6000–6999`)**: Standard operating-vs-financing balance sheet separation (`NOA`/`NFO`), Beneish M-Score, Altman Z-Score, and Dechow F-Score do not apply to banks, insurers, or broker-dealers and are automatically disabled; use `P/TBV`, `AOCI/TCE`, CFPB complaints, and Form 4/144 monitoring instead.
- **No Bundled Paid Consensus or Prime-Broker Feeds**: Free public APIs do not include real-time Wall Street consensus estimate revision curves or broker short-borrow rates. Pass `--consensus-eps`, `--short-interest-pct`, and `--borrow-fee-bps` explicitly when combining licensed terminal feeds with free SEC FTD / Reg SHO data.
- **Free Alt-Data Entity Ambiguity & Collusive Fraud**: Ambiguous single-word company names (e.g., seasonal text overlap in public tech forums) remain noisy without commercial entity linking, and XBRL ratios alone cannot isolate collusive off-book cash-and-revenue fabrication without primary `10-K` footnote review.

---

## Legal, Compliance & Data Source Notice

- **Educational & Research Tool Only — Not Investment Advice**: Nothing in this repository or its generated outputs constitutes personalized investment, legal, or tax advice, or a solicitation or recommendation to buy, sell, or short any security.
- **No Assertions of Fraud or Misconduct**: Statistical scores (`Beneish M`, `Dechow F`, `Montier C`, `Benford MAD`), reserve shifts, and SEC/Alt-Data alerts measure quantitative accounting characteristics and public disclosure patterns only; they do not establish securities fraud or GAAP violations.
- **SEC EDGAR Fair Access Compliance**: Financial data and filing texts originate from public SEC EDGAR APIs (`data.sec.gov` / `www.sec.gov`). Set `SEC_EDGAR_USER_AGENT` accurately and respect SEC rate limits (this client enforces polite throttling and exponential retry backoff).
- **Optional Yahoo Finance Convenience Notice**: When neither `--price` nor `--no-quote` is supplied, the engine optionally queries Yahoo Finance (`query1.finance.yahoo.com` with `query2` failover) solely as a personal, non-commercial research convenience for share prices, 20d `ADTV`, and realized volatility. Commercial, automated, or redistribution workflows should pass `--price` from a licensed feed or run with `--no-quote`.
- **AS-IS Disclaimer**: Provided "AS IS" under the MIT License without warranty of accuracy or completeness; always verify outputs against primary SEC filings.

## License

MIT — see [LICENSE](./LICENSE).
