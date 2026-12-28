# edgar-xray — The Investor's First Exam

**Zero-dependency SEC EDGAR financial X-ray, valuation reverse-engineering, 5-sector specialization, embedded real-option break-even hurdles, 2-year 10-K footnote diffing, and Frontier-Model Interrogation Dossier engine for US equities.**

Treat `edgar-xray` as **The Investor's First Exam** — a deterministic pre-flight checkup on any US public company before putting capital at risk. Running in Python 3.10+ using only the standard library (`$0/month`, zero API keys required), it bypasses LLM PDF guesswork by pulling raw audited `10-K` / `20-F` / `10-Q` XBRL data, `8-K` governance filings, `Form 4` / `Form 144` insider records, `SC 13D/13G` ownership filings, and SIC-routed public Alt-Data APIs to output reproducible, identity-verified equity diligence reports.

---

## Why `edgar-xray` Instead of Raw Prompts or Generic MCP Wrappers

1. **Exact Accounting Identities Before Valuation**: Forces operating-vs-financing balance sheet (`NOA = CSE + NFO`, `OA - OL = NOA`) and income statement (`OI = NI + NFE`) identities to reconcile to `$0.00`, tracks Operating Liability Leverage (`OLLEV`), quantifies **Negative-NOA float value (`-r_F · NOA`)** when suppliers/deferred revenue fund operations, strips financing engineering (levered vs. enterprise `P/B` and `P/E` with exact `1/NBC` thresholds, debt-funded buyback & SBC-dilution absorption alerts), reports **Off-Balance-Sheet Intangible Capital (`Knowledge Capital` + `Organization Capital`, `B_int`, `P/B_int`, `RNOA_int`)** separately without disturbing GAAP `Identity Audit = $0.00`, classifies FCF (`High-RNOA Reinvestment Burn` vs. `Low-Return Cash Burn` vs. `Liquidation-Boosted FCF`), and exposes lease-adjusted leverage.
2. **Reverse-Engineered Expectations Instead of Guessing Terminal `g`**: Computes No-Growth Value (`E_1 / r_E`), **Unlevered No-Growth Anchor (`OI_1/r_F - NFO_0` — holds even when `B_0 <= 0` or `NOA_0 <= 0`)**, **Abnormal Earnings Growth (`AEG`) & Cum-Dividend Normal P/E (`1/r_E`)**, Risky-Growth Benchmark (`B_0 + RE_1 / r_f`), Bond-Floor check (`OI_1/P_NOA` vs. `max(r_f, NBC)`), Implied Growth (`g_implied` & `g_NOA_implied`), Competitive Fade Weight `w` & Half-Life Years, 5-year Bear/Base/Bull **Probability-Weighted Lattice & Asymmetry Skew**, and CAPM-free Expected Return Curves `r(g)`.
3. **Full Institutional Quantitative Suite**: **Piotroski F-Score (0–9)**, Current / Quick / Cash liquidity ratios, Degree of Operating & Financial Leverage (`DOL`, `DFL`, `DTL`), 5-Factor Extended DuPont (`ROE` tax-windfall detection), full Cash Conversion Cycle (`DSO + DSI - DPO`), `CapEx / D&A`, `OCF / Debt`, **Debt Refinancing Cliff stress test**, **Net Shareholder Yield** (`(Div + Buybacks - Equity Issuance)/MktCap`), Balance-Sheet vs. Cash-Flow Dual Accruals, Sustainable Growth Rate (`SGR`), Dirty-Surplus / `AOCI` Bleed, Goodwill `ASC 350` impairment checks, 5-year `ReOI` serial-acquirer trap detection, 20-day `ADTV` trading liquidity (`$10M` liquidation days at 10% volume), and **zero-extra-request 6M Max Drawdown, Annualized Downside Vol, Daily Skewness & 95% Historical CVaR**.
4. **Classical + Modern Forensic Accounting & Primary Filing Audits**:
   - **Statistical Models**: Beneish M-Score, Montier C-Score (0–6), Altman Z / Z'' (with subscription-software SIC guardrails), Dechow F-Score, Multi-Reserve `Q-Score` (R&D + Advertising + LIFO dipping), Quantitative `0.00–1.00` `S-Score`, multi-year non-operating earnings noise & revenue-expense matching correlation, and Benford's Law First-Digit XBRL Audit (`Chi2 df=8` `p-value`).
   - **Modern Manipulation Signals**: Implied Gross PP&E useful-life extension, bad-debt allowance reserve release, DTA valuation-allowance cookie-jar release, finished-goods vs. raw-material inventory skew, ASC 606 contract-cost & software capitalization creep, non-marketable ecosystem circularity & off-balance purchase obligations, Q4 hockey-stick revenue shifts, **Workforce Overbuilding & Contraction Divergences** (`+15%` headcount vs declining revenue/employee or layoffs during growth), and structural hypergrowth/M&A false-positive filtering.
   - **Live 10-K / DEF 14A / 8-K / Form 4 / SEC iXBRL Parser**: Auditor & PCAOB ID verification, **CAM YoY shifts & signature-bounded Predecessor Re-Audit detection**, **`Exhibit 21` & foreign `20-F Exhibit 8.1` subsidiary/offshore conduit bloat diffing**, **Official `SEC R1.htm` Multi-Class Share Recovery** (including Berkshire Hathaway `1,500:1` Class-B parity and `GOOGL`/`META`/`CVNA` dual/triple classes), **ASC 280 Business Segment & Product Disaggregation tables** (`table_parser.py` + structured **`FilingSummary.xml` `R*.htm`** XBRL tables including dual-currency `20-F` schedules), **Customer & China/Taiwan concentration extraction**, Gunning Fog & `10-K` bloat tracking, distinct `XBRL` tag count, `ASC 606 Principal-vs-Agent`, Principal vs Non-Principal related-party isolation, anti-activist Poison Pills, `SEC Item 408(a) 10b5-1` adoptions/terminations, **`DEF 14A` Proxy Governance & Summary Compensation Table (`SCT`) Audit** (`--proxy-audit`), **8-Quarter Inflection Trajectory**, **5Y Debt Maturity Wall**, `NT 10-K/Q` / `8-K 4.01/4.02` / `8-K 5.02` CFO/CAO exit checks, and **Discretionary Form 4 selling × Retail Attention**.
5. **Vertical Sector Specialization (`sector_models.py`)**: Automatic SIC routing across **SaaS / Cyber** (Headline vs. True Post-SBC Rule-of-40, `P/(FCF-SBC)`, Magic Number, GAAP-vs-FCF gap), **Semis / AI Hardware** (Peak-cycle Gross Margin vs. 5Y median, Finished-Goods vs. Raw-Material skew, Purchase Obligations), **Banks** (`P/TBV`, `ROTCE`, `AOCI/TCE`, NIM proxy, Loans/Deposits; checked after REIT `SIC 6798`), **REITs** (`FFO`, `AFFO` proxy, `Div/FFO`, Net Debt/EBITDA), and **Biotech** (Cash Burn Runway in quarters, 1Y Dilution %, Shelf/Trial gates).
6. **Unrecorded Real-Options & Break-Even Hurdles (`real_options.py`)**: Decomposes market price into Core Accounting Floor + Embedded Option (`$B` and `% MktCap`), reverse-engineers exact 5/7/10-year incremental Revenue & Net Income break-even hurdles (`--use-ttm` also unlocks TTM-anchored 5-year Scenario Lattices), and includes a parameterized Black-Scholes / rNPV boundary pricer (`--option-pv-b`).
7. **Two-Stage 10-K/Proxy Diff, `6-K` / Guidance Extraction, Point-in-Time Statistical Calibration (`--as-of`, `--preset institutional20`) & Blind Interrogation**: Supports split-adjusted, zero-lookahead historical backtesting via **`--as-of YYYY-MM-DD`** across XBRL facts, SEC submissions, Form 4s, and historical price charts (undoing post-cutoff Yahoo splits cleanly), computes **Spearman Rank IC (`p-value`) & Top-vs-Bottom Tercile/Quintile spreads net of `$10M` market impact** (`pit_validator.py --preset institutional20` or `--cases-file`), slices 9 high-risk 10-K sections (`--diff-10k`), audits `DEF 14A` proxies (`--proxy-audit`), extracts directional/quantitative forward guidance across multi-quarter `8-K Item 2.02` AND foreign `6-K` releases, and emits a bounded **Forensic Interrogation Dossier** (`[E#]`, `[D#]`, `[M#]`, optional `--blind-mode`). Also supports optional `--consensus-eps`, `--short-interest-pct`, and `--borrow-fee-bps` user inputs.
8. **Real, Entity-Disambiguated Zero-Key Alt-Data (`--alt-data`)**:
   - **Regulatory & CIK-Exact**: Official **SEC Fails-to-Deliver (`FTD`) archives + Nasdaq Reg SHO Threshold List** squeeze-stress tracking, `Form 144` restricted-stock pre-sale acceleration, `SC 13D/13G` activist filings, IPO 180-day lockup expiry tracker, and 20d `ADTV`.
   - **SIC-Routed Public APIs** (with automatic `query1`/`query2` market-data failover and polite retry): USASpending.gov rolling T12M vs P12M federal contract obligations, Wikimedia corporate pageview YoY momentum, Hacker News 90d developer mindshare, CFPB financial consumer complaint surges, ClinicalTrials.gov recruiting counts & OpenFDA recalls, and live 10Y Treasury Yield (`^TNX`).
9. **Multi-Ticker Watchlist, Implementation Shortfall & Squeeze-Correlation Control (`--watchlist`)**: Ranks up to 50 tickers by raw anomaly priority or **Transaction-Cost-Aware Implementable Score (`--sort-by implementable`)** incorporating estimated `$10M` block impact bps (`ADTV` & realized volatility damping), `Silent XBRL Restatements`, `Gov/144` spikes, `Risk-Parity` weights, `Mob Regime` guardrails, 6-month daily return correlation matrices, and Top-N auto-interrogation (`--interrogate-top N`).

---

## Zero-Dependency Quickstart

Requires **Python 3.10+** (standard library only — zero `pip install` needed).

Per SEC EDGAR Fair Access Policy, export `SEC_EDGAR_USER_AGENT` with your application name and contact email before querying SEC endpoints:

```bash
export SEC_EDGAR_USER_AGENT="MyResearchApp/1.0 (you@domain.com)"

# 1. Fast Core Accounting Value & Quantitative Screen
python3 skills/edgar-xray/scripts/value_engine.py MCD
python3 skills/edgar-xray/scripts/value_engine.py NVDA --use-ttm
python3 skills/edgar-xray/scripts/value_engine.py BABA --ads-ratio 8

# 2. Full Institutional X-Ray (10-K/8-K/Form 4 + Peer Basket + Q/S-Score + Real Public Alt-Data)
python3 skills/edgar-xray/scripts/xray_engine.py AVGO --alt-data
python3 skills/edgar-xray/scripts/xray_engine.py PANW
python3 skills/edgar-xray/scripts/xray_engine.py JPM --alt-data --skip-10k --skip-form4

# 3. Two-Year 10-K Footnote Diff + TTM Scenario Lattice + Real-Options SOTP
python3 skills/edgar-xray/scripts/xray_engine.py PANW --diff-10k --alt-data
python3 skills/edgar-xray/scripts/xray_engine.py NVDA --use-ttm --skip-form4
python3 skills/edgar-xray/scripts/xray_engine.py TSLA --option-pv-b 900 --option-capex-b 150 --option-years 6 --option-vol 0.55 --option-prob 0.35

# 4. Two-Stage Screening -> Frontier-Model Interrogation Dossier (Zero-Key or --llm-audit)
python3 skills/edgar-xray/scripts/xray_engine.py PANW --dossier --blind-mode
python3 skills/edgar-xray/scripts/xray_engine.py --watchlist NVDA,AVGO,PANW,SMCI,DUOL --sort-by implementable --interrogate-top 1

# 5. Zero-Lookahead Point-in-Time Historical Audit, 20-Stock Statistical Calibration & Offline Mode
python3 skills/edgar-xray/scripts/xray_engine.py NVDA --as-of 2024-05-01 --skip-10k --skip-form4
python3 skills/edgar-xray/scripts/pit_validator.py --preset institutional20 --horizon-days 365
python3 skills/edgar-xray/scripts/xray_engine.py DELISTED --cik 0001618921 --no-quote
python3 skills/edgar-xray/scripts/xray_engine.py BRK-B --diff-10k --consensus-eps 32.00 --short-interest-pct 1.2 --borrow-fee-bps 35
```

### Install as an Agent Skill

Install directly via Vercel's open Agent Skills CLI (`skills.sh` / SkillsMP compatible) or copy `skills/edgar-xray/`:

```bash
# Universal Agent Skills Installer (Claude Code, Cursor, Codex, Antigravity, etc.)
npx skills add aw3703/edgar-xray

# Or copy manually into your coding agent's skills directory:
cp -R skills/edgar-xray ~/.agents/skills/    # Antigravity / Open Agent Skills
cp -R skills/edgar-xray ~/.claude/skills/    # Claude Code
cp -R skills/edgar-xray ~/.codex/skills/     # Codex CLI
```

---

## Verified Live Output Snapshot (SEC EDGAR + Public Market Quotes, 2026-12-27)

Verified outputs produced deterministically with `Identity Audit = $0.00` across every company:

| Ticker | Ent P/E | `g_implied` | Spec% | Unlevered Anchor | Piotroski F | S-Score | Beneish M | Dechow F | 6M MaxDD | Key Observed Signals |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| **MCD** | `24.81x` | `N/A` (`g_NOA 4.73%`) | `53.0%` | `$115.98/sh` | `6/9` | `—` | `-2.59` | `—` | `-18.2%` | Negative equity `-$1.79B`; Bond-Floor Alert (`4.03% < 4.30%`); `AEG = $38.2M` |
| **NVDA** | `28.31x` | `5.7%` | `60.8%` | `—` | `5/9` | `0.04` | `-1.15` | `1.45` | `—` | `--no-quote`: `OLLEV = 0.40x`, `CapEx/D&A = 2.13x`, `OCF/Debt = 12.13x`, `Refi Bench = 5.80%` |
| **AVGO** | `40.67x` | `7.03%` | `73.5%` | `$118.31/sh` | `8/9` | `0.96` | `-1.23` | `1.93` | `-31.8%` | `DSO +27.4d`, `SBC $8.33B` absorbed buybacks, `$130.47B` Purchase Obligations, `Form 144: 9 (90d)` |
| **SMCI** | `6.87x` | `-15.6%` | `-35.8%` | `—` | `3/9` | `0.38` | `0.11` | `3.85` | `—` | Ranked `#1` in watchlist: `11` Silent XBRL Restatements, `20` Gov/144 alerts, `M = 0.11`, `F = 3.85` |
| **PANW** | `6388.25x` | `N/A` | `99.2%` | `—` | `4/9` | `0.14` | `-2.49` | `3.09` | `—` | `4` Silent XBRL Restatements, `10` Gov/144 alerts, M&A/Purchase-Accounting Goodwill context |
| **DUOL** | `20.07x` | `4.9%` | `45.5%` | `—` | `4/9` | `0.54` | `-1.70` | `0.77` | `—` | Cleanest in watchlist (`0` ModFlags, `0` Restatements), `20d ADTV = $153.9M` |
| **JPM** | `—` | `—` | `—` | `—` | `Excluded` | `—` | `Excluded` | `Excluded` | `—` | Financial Sector Guardrail (`SIC 6021`), `SC 13D = 6`, `CFPB 180d = 12,926` complaints (`-6.7%`) |

---

## Honest Methodological Boundaries

- **Financial Institutions (`SIC 6000–6999`)**: Standard operating-vs-financing separation (`NOA`/`NFO`), Beneish M-Score, Altman Z-Score, and Dechow F-Score are automatically disabled for banks, insurers, and broker-dealers. Use CFPB consumer complaints (`--alt-data`), dirty-surplus `AOCI` checks, Form 4/144 ownership tracking, and `8-K`/footnote scans instead.
- **No Bundled Paid Sell-Side Consensus or Prime-Broker Feeds**: Free SEC EDGAR does not redistribute proprietary Wall Street consensus KPIs or broker short-borrow rates; supply `--consensus-eps`, `--short-interest-pct`, and `--borrow-fee-bps` explicitly when incorporating licensed market feeds alongside free official SEC FTD & Nasdaq Reg SHO data.
- **Collusive Off-Book Cash Fabrication**: XBRL ratios alone cannot isolate symmetric cash-and-revenue fabrication; pair automated screens with primary `10-K` footnote reading and zero-MNPI field diligence.

---

## Legal, Compliance & Data Source Notice

- **Educational & Research Tool Only — Not Investment Advice**: Nothing in this repository or its generated outputs constitutes personalized investment, legal, or tax advice, nor a solicitation or recommendation to buy, sell, or short any security.
- **No Assertions of Fraud or Misconduct**: Statistical scores (`Beneish M`, `Dechow F`, `Montier C`, `Benford MAD`), reserve shifts, and SEC filing/Alt-Data alerts measure quantitative accounting characteristics and public disclosure patterns only. They do not establish securities fraud or GAAP violations.
- **SEC EDGAR Fair Access Compliance**: Financial data and filing texts originate from public SEC EDGAR APIs (`data.sec.gov` / `www.sec.gov`). Set `SEC_EDGAR_USER_AGENT` accurately and respect SEC rate limits (this client enforces polite throttling and exponential retry backoff).
- **Optional Yahoo Finance Convenience Notice**: When neither `--price` nor `--no-quote` is supplied, the engine optionally queries Yahoo Finance (`query1.finance.yahoo.com`) solely as a personal, non-commercial research convenience for share prices, 20d `ADTV`, and realized volatility. Commercial, automated, or redistribution workflows should pass `--price` from a licensed feed or run with `--no-quote`.
- **AS-IS Disclaimer**: Provided "AS IS" under the MIT License without warranty of accuracy or completeness; always verify outputs against primary SEC filings.

## License

MIT — see [LICENSE](./LICENSE).
