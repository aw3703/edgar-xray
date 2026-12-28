---
name: edgar-xray
description: >-
  Run institutional US equity fundamental valuation, quantitative diagnostics,
  forensic accounting screens, 10-K/8-K/Form 4 audits, real zero-key public Alt-Data
  checks, and multi-ticker watchlist correlation analysis directly from official SEC
  EDGAR XBRL filings. Use when analyzing a US stock's valuation, testing implied
  growth expectations, screening for accounting/earnings-management red flags, or
  running a short-risk / portfolio correlation review.
---

# EDGAR X-Ray — The Investor's First Exam (US Equity Diligence)

Deterministic, zero-dependency Python 3.10+ equity diligence workflow over live SEC EDGAR XBRL statements, raw `10-K`/`8-K`/`Form 4`/`Form 144` filings, 2-year 10-K footnote diffs, `8-K Item 2.02` earnings releases, 5 vertical sector specialization models, real-option break-even hurdles, institutional quantitative diagnostics (Piotroski 0–9 F-Score, Quick/Current ratios, DOL/DFL, Refinancing Cliff, Net Shareholder Yield, 6M Max Drawdown & 95% CVaR), and SIC-routed public Alt-Data APIs.

## Strict Compliance, Zero-MNPI & Verification Rules

1. **Never assert criminal fraud or misconduct** unless already established in SEC enforcement actions, DOJ indictments, or restated filings. Frame findings objectively as **accounting-quality anomalies, reserve shifts, restatement risk factors, or valuation expectations**.
2. **Never give personalized buy/sell financial advice**. Report deterministic valuation anchors, implied expectations, scenario ranges, and risk-management bounds.
3. **Zero-MNPI Rule**: Primary research recommendations must strictly forbid soliciting confidential non-public information from current or recent insiders.
4. **Never fabricate numbers or cite unverified ratios**: Always run the scripts and cite only numbers, filing dates, and exact text snippets returned by the scripts.
5. **Verify exact identities and guardrails**: Confirm `Identity Audit == $0.00`, check `currency_warning` / `--ads-ratio` for `20-F` ADRs, and respect Financial Sector (`SIC 6000–6999`) and Negative `NOA` (`NOA <= 0`) exclusions.

## Workflows

Read [methodology.md](./references/methodology.md) when you need the exact equations behind operating reformulation, `g_implied`, `w`, `r(g)`, institutional quantitative metrics, or forensic models.

### 1. Fast Core Valuation & Quantitative Triage (`value_engine.py`)
```bash
export SEC_EDGAR_USER_AGENT="YourResearchApp/1.0 (you@domain.com)"
python3 <skill_dir>/scripts/value_engine.py TICKER
```
Useful flags:
- `--use-ttm`: anchor `E_1` on latest `10-Q` Trailing Twelve Months Net Income.
- `--ads-ratio FLOAT`: ordinary-shares-per-ADS divisor for foreign `20-F` filers (e.g., `8` for `BABA`).
- `--cik CIK`: resolve delisted or acquired issuers directly by SEC CIK.
- `--as-of YYYY-MM-DD`: point-in-time historical cutoff filtering `companyfacts` (`filed` & `end <= as_of`), SEC submissions, Form 4 transactions, and Yahoo Finance price bars to zero lookahead bias (supported on both `value_engine.py` and `xray_engine.py`).
- `--no-quote`: run purely on SEC EDGAR filings.
- `--required-return 0.09` / `--enterprise-return 0.08` / `--risk-free-rate 0.043` / `--forward-ni FLOAT` / `--consensus-eps FLOAT`.
- Automatically recovers multi-class share counts from `SEC R1.htm` (including Berkshire Hathaway `1,500:1` Class-B parity and dual-class tech issuers).

### 2. Full Institutional X-Ray + Real Public Alt-Data (`xray_engine.py`)
```bash
python3 <skill_dir>/scripts/xray_engine.py TICKER --alt-data
```
Additional flags:
- `--use-ttm`: anchor `E_1` AND 5-year Scenario Lattice pro-formas on latest `10-Q` Trailing Twelve Months performance.
- `--diff-10k`: slice 9 high-risk 10-K/20-F sections across 2 consecutive fiscal years, parse ASC 280 Business Segment & Product Disaggregation tables (`table_parser.py` + structured SEC `FilingSummary.xml` `R*.htm` schedules including dual-currency `20-F`), extract customer & China/Taiwan concentration, audit `DEF 14A` proxies (`--proxy-audit`), compare `Exhibit 21` / `Exhibit 8.1`, score Disclosure Quality, and extract directional/quantitative guidance + Non-GAAP persistence across `8-K Item 2.02` AND foreign `6-K` earnings releases (`--transcript PATH` also compares call notes).
- `--proxy-audit` / `--as-of YYYY-MM-DD`: audit `DEF 14A` independently, or run split-adjusted zero-lookahead historical backtests (`pit_validator.py --preset institutional20` or `--cases-file` computes Spearman Rank IC, `p-values`, and Tercile/Quintile spreads net of `$10M` impact).
- `--consensus-eps FLOAT` / `--short-interest-pct FLOAT` / `--borrow-fee-bps FLOAT`: optionally integrate paid consensus EPS expectations and prime-broker short interest / borrow-fee carry alongside free official SEC Fails-to-Deliver (`FTD`) + Nasdaq Reg SHO Threshold data (`--alt-data`).
- `--option-pv-b FLOAT` / `--option-capex-b FLOAT` / `--option-years 5.0` / `--option-vol 0.50` / `--option-prob 1.0`: parameterize unrecorded Black-Scholes / rNPV real-option boundaries alongside automatic break-even revenue/NI hurdles.
- `--dossier` / `--blind-mode` / `--dossier-out PATH`: build a bounded Forensic Interrogation Dossier tagged with Atomic Provenance IDs (`[E#]`, `[D#]`, `[M#]`, automatically enabling `--diff-10k`) grounded in [interrogation-protocol.md](./references/interrogation-protocol.md). Pass `--blind-mode` to redact ticker, company name, CIK, and insider names to eliminate model memorization bias (`--llm-audit` runs unattended via OpenAI-compatible `OPENAI_API_KEY` and unmasks results post-audit).
- `--peers T1,T2,T3`: override automatic industry peer basket.
- `--alt-data`: enable zero-key SIC-routed public Alt-Data (`USASpending.gov`, Wikimedia pageviews, HN Algolia, `CFPB`, `ClinicalTrials`/`OpenFDA`, live `^TNX` 10Y Treasury yield) alongside CIK-exact `Form 144` / `SC 13D/13G` / IPO 180-day lockup checks. Use `--alt-data-all` to run all connectors regardless of SIC.
- `--max-loss-bps 100`: mark-to-market loss budget for 2-sigma volatility short sizing (default `100` bps = `1.0%` NAV).
- `--skip-10k` / `--skip-form4` / `--format json`.

### 3. Multi-Ticker Watchlist, Squeeze-Correlation & Two-Stage Interrogation
```bash
python3 <skill_dir>/scripts/xray_engine.py --watchlist NVDA,AVGO,PANW,SMCI,DUOL --sort-by implementable --interrogate-top 1
```
Ranks up to 50 tickers by active forensic/governance alerts (`--sort-by priority`) or **Transaction-Cost-Aware Implementable Score (`--sort-by implementable`)** damped by estimated `$10M` block impact bps from `ADTV` and realized volatility, computes `Risk-Parity` inverse-vol weights, flags correlated short-squeeze exposure (`rho >= 0.65`) over 6-month daily returns, and automatically builds deep 2-year 10-K Interrogation Dossiers for the Top `N` priority tickers. Add `--deep-watchlist` to include full `10-K` and `Form 4` scans across every ticker, or `--blind-mode` to anonymize dossiers.

### 4. Delivering Institutional Memos
- For Long Value / Compounder evaluation, structure the memo using [long-value-memo-template.md](./references/long-value-memo-template.md) (including the Behavioral Pre-Mortem Checklist).
- For Short / Accounting-Risk / Overvaluation diligence, structure the memo using [short-pitch-template.md](./references/short-pitch-template.md) (including the 5-Axis Evaluator, Tiered Catalysts, and Crowd/Mob Regime Guardrail).
