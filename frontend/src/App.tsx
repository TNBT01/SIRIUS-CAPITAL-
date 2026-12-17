import { Component, useEffect, useMemo, useRef, useState, type ErrorInfo, type FormEvent, type ReactNode } from 'react'
import { CandlestickChart } from './CandlestickChart'
import { variantLabel } from './variantLabel'

type Candidate = { company_isin: string; legal_name: string; market_cap_inr: string | null; market_cap_status: string; eligible: boolean; rejection_reasons: string[]; listings: Array<{ exchange: string; trading_symbol: string; instrument_key: string; candle_series: Array<{ provider: string; raw_candle_count: number; latest_candle_date: string | null }> }> }
type EligibleCompany = { company_isin: string; company_name: string; symbol: string; sector: string | null; market_cap_inr: string; market_cap_report_date: string; market_cap_last_trade_date: string | null; market_cap_status: string; historical_data_status: string; raw_candle_count: number; latest_candle_date: string | null; screening_readiness: string; technical_screening_ready: boolean }
type EligibleUniverse = { source_report_date: string | null; listed_eq_security_count: number; market_cap_coverage_count: number; eligible_security_count: number; eligible_company_count: number; registered_mapped_company_count: number; eligible_registered_mapped_company_count: number; unresolved_identity_count: number; eligible_unresolved_identity_count: number; offset: number; limit: number; total: number; items: EligibleCompany[] }
type CandleSeries = { series_id: string; series_type: 'raw' | 'adjusted'; source: string; timeframe?: string; price_basis?: string; policy_version?: string; verification_states?: string[]; count: number; from_date: string; to_date: string }
type Candle = { date: string; open: string; high: string; low: string; close: string; volume: string }
type DetectionChartPayload = { matched: boolean; reason: string | null; candles: Candle[]; price_basis: string; verification_states: string[]; state?: string; evidence: Record<string, unknown> }
type ApiPage<T> = { items: T[]; total: number }
type CompanyData = { daily_change_percent?: number | null; change_session?: string; company_isin: string; legal_name: string; market_cap_inr: string | null; market_cap_status: string; market_cap_source: string | null; market_cap_report_date: string | null; eligible: boolean; eligibility_reasons: string[]; listings: Candidate['listings']; profile: null | { source_evidence_sha256?: string | null; description?: string; sector?: string; source?: string; collected_at?: string }; readiness: Array<{ dataset_family: string; state: string; failure_reasons: string[]; missing_periods: string[] }> }
type Financial = { id: string; source_ref: string; financial_concept: string; original_concept: string; original_value: string; original_unit: string | null; canonical_value: string | null; canonical_unit: string | null; accounting_basis: string; period_end: string; period_type: string; validation_state: string; validation_issues: string[]; source: string; source_evidence_sha256: string; source_document_id: string | null; source_dimensions: Record<string, unknown> }
type JobRun = { run_id: string; session_date: string; status: string; error_code: string | null; summary: Record<string, unknown>; step_checkpoints: Record<string, unknown> }
type SystemHealth = { status: string; observed_at: string; services: { fastapi: { status: string }; postgresql: { status: string; query?: string; error_class?: string; observed_at?: string }; upstox_configuration: { status: string; observed_at: string }; upstox_authenticated_request: { status: string; reason?: string }; collection_worker: { status: string; state?: string; current_operation?: string | null; last_completed_operation?: string | null; last_completed_at?: string | null; last_error_class?: string | null; heartbeat_at: string | null; age_seconds?: number; active_process_count?: number; workers?: Array<{ worker_id: string; status: string; state: string; heartbeat_at: string; age_seconds: number }> }; nse_market_cap_report: { status: string; report_date?: string; imported_at?: string }; latest_raw_candle_date: string | null; storage_capacity: { total_bytes: number; used_bytes: number; free_bytes: number } } }
type TechnicalDetection = { identity_sha256: string; company_isin: string; company_name: string; pattern: 'VCP' | 'BULL_FLAG'; variant: string | null; timeframe: string; as_of: string; state: string; rulebook_version: string; rulebook_sha256: string; input_series_sha256?: string; pivot_known_at?: string | null; detected_at?: string; evidence: Record<string, unknown>; production_qualification_enabled: boolean }
type DryUpEvidence = { status?: string | null; ratio?: number | null; maximum_ratio?: number | null }
type VcpGeometry = { pivot?: number | null; support?: number | null; contractions?: Array<{ depth?: number | null }> | null; dry_up?: DryUpEvidence | null; pole_gain_fraction?: number | null; pole_duration_bars?: number | null; flag_bars?: number | null; flag_retracement_fraction?: number | null }
type VariantEvidence = { geometry?: VcpGeometry | null; breakout?: { close?: number | null; pivot?: number | null; volume?: { status?: string | null; ratio?: number | null; minimum_ratio?: number | null } | null } | null; volume_policy?: { dry_up?: DryUpEvidence | null } | null; rejection_reasons?: string[] | null; [key: string]: unknown }
type VcpVariantResult = { pattern: 'VCP' | 'BULL_FLAG'; variant: string | null; state: string; identity_sha256: string | null; input_series_sha256: string | null; pivot: number | null; support: number | null; contraction_depths: number[]; dry_up_ratio: number | null; as_of: string | null; evidence: VariantEvidence }
type PatternScreeningResult = { pattern: 'VCP' | 'BULL_FLAG'; screening_status: string; variants: VcpVariantResult[]; blocked_reasons: Array<{ code: string; message: string }>; verification_warnings: string[] }
type VcpScreeningRow = { daily_change_percent?: number | null; company_isin: string; company_name: string; symbol: string; market_cap_inr: string; market_cap_report_date: string; historical_candle_count: number; screening_candle_count: number; latest_candle_date: string | null; screening_status: string; as_of: string | null; data_freshness: { latest_completed_session: string | null; latest_candle_is_current: boolean }; variants: VcpVariantResult[]; patterns: Record<'VCP' | 'BULL_FLAG', PatternScreeningResult>; candidate_categories: string[]; blocked_reasons: Array<{ code: string; message: string }>; fundamental_assessment: string; fundamental_rejection_reasons: string[]; fundamental_review_reasons: string[]; qualification_status: string; production_qualification_enabled: boolean }
type VcpScreening = { mode: 'verified' | 'research_preview' | 'autonomous_research'; source_report_date: string | null; eligible_company_count: number; total: number; limit: number; offset: number; items: VcpScreeningRow[]; summary: { [key: string]: any; eligible_companies: number; companies_with_historical_data: number; technically_verified_companies: number; companies_screened: number; companies_with_stored_detector_attempts: number; verified_vcp_detections: number; verified_pole_flag_detections: number; provisional_vcp_detections: number; provisional_pole_flag_detections: number; provisional_research_detections: number; research_vcp_detections: number; research_pole_flag_detections: number; fundamentally_evaluated_companies: number; fully_qualified_companies: number; data_blocked_companies: number; no_valid_pattern_companies: number; provisional_pattern_companies: number; verified_pattern_companies: number; not_screened_companies: number; candidate_category_counts: Record<string, number>; blocked_reason_counts: Record<string, number> } }
type PreviewChartPayload = { matched: boolean; reason?: string; price_basis: string; verification_state: string; state?: string; as_of?: string; variant?: string; input_series_sha256?: string; evidence?: Record<string, unknown>; candles: Candle[] }
type DashboardSummary = { observed_at: string; market_context: { status: string; reason: string }; counts: Record<string, number | string>; workflow: { production_qualification_enabled: boolean; research_qualification_enabled?: boolean; potential_candidate_qualification_enabled: boolean; potential_candidate_blockers: string[] }; recent_discoveries: Array<{ company_isin: string; company_name: string | null; pattern: string; variant: string | null; timeframe: string; as_of: string; state: string; identity_sha256: string }>; latest_daily_runs: JobRun[]; latest_outcome_runs: Array<{ run_id: string; status: string; result: Record<string, unknown> }> }
type ResearchCandidate = { company_isin: string; company_name: string; symbol: string; market_cap_inr: string; latest_close: string; latest_candle_date: string; market_data_source: string; pattern: 'VCP' | 'BULL_FLAG'; variant: string | null; stage: string; pivot: number | null; invalidation_level: number | null; fundamental_classification: 'strong_fundamentals'; risk_factors: string[]; reasons?: string[]; technical_detection_id?: string; fundamental_checks?: FundamentalPolicyCheck[]; research_rank: number; rank_factors: { stage_order: number; breakout_volume_ratio_desc: number | null; volume_dry_up_ratio_asc: number | null; pivot_distance_fraction: number | null; history_bars: number | null }; additional_patterns: Array<{ pattern: 'VCP' | 'BULL_FLAG'; variant: string | null; stage: string; pivot: number | null }> }
type PotentialCandidates = { qualification_enabled: boolean; research_only: boolean; threshold_rulebook_version: string; strong_evaluation_count: number; watchlist_status: string; latest_completed_session: string | null; next_trading_session: string | null; items: ResearchCandidate[]; blocked_by: string[] }
type CorporateActionReviewItem = { id: number; event_fingerprint: string; company_isin: string; company_name: string; event_type: string; ex_date: string | null; source: string; verification_state: string; evidence_sha256: string; ratio_raw: string | null; normalized_share_multiplier: string | null; independently_reviewed: boolean }
type CorporateActionReviewHistory = { id: string; corporate_action_id: number; company_isin: string; company_name: string; event_type: string; decision: string; actor_id: string; reason: string | null; source_kind: string; source_title: string; source_reference: string; published_date: string | null; evidence_sha256: string; created_at: string }
type OperationsSummary = { observed_at: string; job_counts_by_status: Record<string, number>; recent_jobs: Array<{ id: string; company_isin: string; company_name: string; source: string; operation: string; status: string; attempts: number; error_code: string | null; retry: { eligible: boolean; reason: string; retry_after_seconds: number }; updated_at: string }>; readiness_counts: Array<{ dataset_family: string; state: string; count: number }>; corporate_action_counts_by_state: Record<string, number>; corporate_actions_for_review: CorporateActionReviewItem[]; report_row_counts_by_family: Record<string, number>; report_imports: Array<{ report_date: string; filename: string; archive_sha256: string; status: string; family_counts: Record<string, Record<string, number>>; issue_count: number; imported_at: string }> }
type ShareholdingPage = ApiPage<{ category: string; period: string; value: number }> & { source_evidence_sha256?: string; validation_status?: string; validation_issues?: string[] }
type NseReportRow = { report_date: string; archive_sha256: string; row_sha256: string; symbol: string | null; series: string | null; mapping_status: string; row_payload: Record<string, string> }
type ApprovalDetection = { identity_sha256: string; pattern: string; variant: string | null; timeframe?: string; as_of: string; state: string; rulebook_version: string; rulebook_sha256: string }
type ApprovalCandidate = { company_isin: string; company_name: string; as_of: string; detection_ids: string[]; detections: ApprovalDetection[] }
type ApprovalSnapshot = { batch_id: string; status: string; snapshot: { scope: { as_of: string | null; kind: string }; snapshot_at: string; company_count: number; included: ApprovalCandidate[]; excluded: Array<{ company_isin: string; company_name: string | null; reason: string; detection_ids: string[] }> }; result: Record<string, unknown> }
type ApprovalHistory = { batch_id: string; status: string; decision: string | null; actor_id: string; created_at: string; decided_at: string | null; snapshot: { scope: { as_of: string | null }; company_count: number }; decisions: Array<{ company_isin: string; decision: string; reason: string | null; actor_id: string }> }

type FundamentalMetric = { metric: string; status: string; value: string | null; unit: string; reason?: string; formula: string; period?: { start: string | null; end: string; type: string }; accounting_basis?: string; evidence: Array<{ record_id: string; source: string; source_document_id: string | null; source_evidence_sha256: string; financial_concept: string; source_concept: string; value: string; unit: string | null; formula?: string; input_record_ids?: string[] }> }
type FundamentalBranch = { branch: number; name: string; status: string; metrics: FundamentalMetric[]; missing_evidence: string[]; classifications?: Array<{ category: string; state: string; explanation: string }> }
type FundamentalPolicyCheck = { criterion: string; state: string; unit?: string; threshold?: string; value?: string | string[] | null; reason?: string; observations?: Array<{ period_end: string; value: string }> }
type FundamentalEvaluation = { evaluation_id: string; company_isin: string; accounting_basis: string; verdict: string; created_at: string; input_snapshot_sha256: string; result: { company_name: string; branches: FundamentalBranch[]; financial_statements: Array<{ record_id: string; concept: string; value: string; unit: string; period_end: string; period_type: string; accounting_basis: string; source: string; source_confidence: string; source_reference: string; source_evidence_sha256: string }>; research_policy: { version: string; label: string; verdict: string; checks: FundamentalPolicyCheck[]; rejection_reasons: string[]; review_reasons: string[]; comparative_preferences: Array<{ criterion: string; state: string; reason: string }> }; data_quality: { eligible_source_record_count: number; rejected_record_count: number; source_confidence: string; rejected_record_reasons: Array<{ reason: string; financial_concept: string; period_end: string }> }; composition: { reasons: string[]; qualifies_potential_trade_candidate: boolean; research_qualifies?: boolean }; dataset_readiness: Array<{ dataset_family: string; state: string }> } }
type FundamentalQueueItem = { company_isin: string; company_name: string; technical_detection_count: number; detections: ApprovalDetection[]; latest_evaluations: Record<string, FundamentalEvaluation> }
type FundamentalQueue = { total_companies: number; items: FundamentalQueueItem[]; production_qualification_enabled: boolean; calculation_policy_version: string }
type AppPage = 'dashboard' | 'screener' | 'approvals' | 'fundamentals' | 'research' | 'data' | 'settings'
type CompanyDocument = { id: string; document_type: string; reporting_period_label: string; period_end: string; filing_date: string; accounting_basis: string; content_sha256: string; content_type: string; parse_status: string }
type GuidanceClaim = { claim_id: string; source_document_id: string; source_evidence_sha256: string; source_quote: string; source_location: string; metric_concept: string; comparison_operator: string; target_value: string | null; target_upper_value: string | null; canonical_unit: string; accounting_basis: string; target_period_start: string; target_period_end: string; target_period_type: string; guidance_change: string; status: string; status_reason: string | null; resolution: null | { actual_value: string | null; reason: string | null; actual_evidence: Array<{ source_document_id: string; source_evidence_sha256: string; value: string; unit: string }> } }
type OutcomeObservation = { observation_id: string; company_isin: string; decision_date: string; entry_date: string | null; status: string; pattern_tags: string[]; result: Record<string, any> }

const pendingReads = new Map<string, Promise<unknown>>()
function api<T>(path: string, init?: RequestInit): Promise<T> {
  if (init) {
    if (init.method && !['GET', 'HEAD'].includes(init.method.toUpperCase())) pendingReads.clear()
    return requestApi<T>(path, init)
  }
  const existing = pendingReads.get(path)
  if (existing) return existing as Promise<T>
  const pending = requestApi<T>(path).finally(() => {
    if (pendingReads.get(path) === pending) pendingReads.delete(path)
  })
  pendingReads.set(path, pending)
  return pending
}

async function requestApi<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api/v1${path}`, init)
  if (!response.ok) {
    const body = await response.text()
    let message = body.trim()
    try {
      const payload = JSON.parse(body) as { detail?: unknown; message?: unknown }
      const detail = payload?.detail ?? payload?.message
      if (typeof detail === 'string') message = detail
      else if (Array.isArray(detail)) {
        message = detail.map((item: unknown) => {
          if (typeof item === 'string') return item
          if (item && typeof item === 'object') {
            const issue = item as { loc?: unknown; msg?: unknown }
            const location = Array.isArray(issue.loc) ? issue.loc.map(String).join('.') : ''
            const reason = typeof issue.msg === 'string' ? issue.msg : JSON.stringify(item)
            return location ? `${location}: ${reason}` : reason
          }
          return String(item)
        }).join('; ')
      } else if (detail !== undefined) message = JSON.stringify(detail)
    } catch {
      // Keep the plain response body for non-JSON errors.
    }
    message = message || response.statusText || 'Request failed'
    throw new Error(`${response.status}: ${message.slice(0, 240)}`)
  }
  return response.json() as Promise<T>
}

const moneyCrore = (inr: string | null | undefined) => {
  const value = typeof inr !== 'string' || inr.trim() === '' ? NaN : Number(inr)
  return Number.isFinite(value) ? `\u20b9${(value / 10_000_000).toLocaleString('en-IN', { maximumFractionDigits: 2 })} Cr` : 'Unavailable'
}
const financialValueLabel = (raw: string | null | undefined, unit: string | null | undefined) => {
  if (typeof raw !== 'string' || raw.trim() === '') return 'Unavailable'
  const value = Number(raw)
  if (!Number.isFinite(value)) return 'Unavailable'
  if (unit === 'INR' || unit === 'crore') return unit === 'crore'
    ? `\u20b9${value.toLocaleString('en-IN', { maximumFractionDigits: 2 })} Cr`
    : moneyCrore(raw)
  if (unit === 'INR/share') return `\u20b9${value.toLocaleString('en-IN', { maximumFractionDigits: 2 })} per share`
  if (unit === 'percent') return `${value.toFixed(1)}%`
  if (unit === 'ratio') return value.toFixed(2)
  return `${raw}${unit ? ` ${unit}` : ''}`
}
const sourceLabel = (source: string | null | undefined) => source === 'upstox' ? 'Upstox-reported' : source === 'nse' ? 'NSE filing' : source === 'bse' ? 'BSE filing' : source === 'issuer' ? 'Company financial report' : source === 'yahoo' ? 'Yahoo Finance' : source === 'secondary_eod' ? 'Overlap-checked public quote' : source === 'nse_bhavcopy' ? 'NSE Bhavcopy' : humanLabel(source)
const priceLabel = (price: number | null | undefined) => price == null || !Number.isFinite(price) ? 'Unavailable' : `₹${price.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`
const fixedLabel = (value: number | null | undefined, digits: number) => value == null || !Number.isFinite(value) ? 'Unavailable' : value.toFixed(digits)
const percentLabel = (fraction: number | null | undefined) => fraction == null || !Number.isFinite(fraction) ? 'Unavailable' : `${(fraction * 100).toFixed(1)}%`
const screeningStatusLabel: Record<string, string> = { VERIFIED_PATTERN: 'Verified pattern', PROVISIONAL_RESEARCH_PATTERN: 'Legacy provisional result', RESEARCH_PATTERN: 'Research pattern', REVIEW_REQUIRED_PATTERN: 'Pattern requires data review', NO_VALID_PATTERN: 'No valid pattern', DATA_BLOCKED: 'Data blocked', NOT_SCREENED: 'Not screened' }
const screeningStateLabels: Record<string, string> = { FORMING: 'Forming', NEAR_PIVOT: 'Near pivot', BREAKOUT_ATTEMPT: 'Breakout attempt', BREAKOUT_PRICE_CONFIRMED: 'Price confirmed', BREAKOUT_VOLUME_CONFIRMED: 'Volume confirmed', FAILED: 'Failed setup', NO_PATTERN: 'No valid pattern', DATA_BLOCKED: 'Data blocked' }
const screeningStateLabel = (state: string | null | undefined) => typeof state === 'string' && state ? screeningStateLabels[state] ?? state.replaceAll('_', ' ').toLowerCase() : 'State unavailable'
const financialConceptLabels: Record<string, string> = {
  revenue_from_operations: 'Revenue from operations', total_income: 'Total income', total_expenses: 'Total expenses',
  other_income: 'Other income', operating_profit: 'Operating profit', ebitda: 'EBITDA',
  profit_before_tax: 'Profit before tax', net_profit: 'Profit after tax',
  total_assets: 'Total assets', total_liabilities: 'Total liabilities', current_liabilities: 'Current liabilities',
  shareholders_equity: 'Shareholders’ equity', total_debt: 'Borrowings', cash_and_cash_equivalents: 'Cash and cash equivalents',
  profit_before_exceptional_items_and_tax: 'Profit before exceptional items and tax',
  profit_attributable_to_parent: 'Profit attributable to shareholders', eps_basic: 'Basic earnings per share',
  eps_diluted: 'Diluted earnings per share', operating_cash_flow: 'Cash from operating activities',
}
const financialConceptLabel = (concept: string | null | undefined) => typeof concept === 'string' && concept
  ? financialConceptLabels[concept] ?? concept.replace(/^provider_reported:/, '').replaceAll('_', ' ').replace(/\b\w/g, letter => letter.toUpperCase())
  : 'Financial measure unavailable'
const readinessLabels: Record<string, string> = {
  market_candles_raw: 'Daily price history', market_candles_adjusted: 'Verified analytical prices',
  corporate_actions: 'Corporate-action coverage', ownership_shareholdings: 'Shareholding data',
  company_profile: 'Company profile', documents: 'Company filings',
  financial_income_quarterly_consolidated: 'Quarterly results · consolidated',
  financial_income_quarterly_standalone: 'Quarterly results · standalone',
  financial_income_annual_consolidated: 'Annual results · consolidated',
  financial_income_annual_standalone: 'Annual results · standalone',
  financial_balance_sheet_consolidated: 'Balance sheet · consolidated',
  financial_balance_sheet_standalone: 'Balance sheet · standalone',
  financial_cash_flow_consolidated: 'Cash flow · consolidated',
  financial_cash_flow_standalone: 'Cash flow · standalone',
}
const readinessLabel = (family: string | null | undefined) => typeof family === 'string' && family
  ? readinessLabels[family] ?? family.replaceAll('_', ' ')
  : 'Readiness unavailable'

class PageErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() { return { failed: true } }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('Section rendering failed', error, info.componentStack)
  }

  render() {
    return this.state.failed
      ? <section className="alert error" role="alert">This part of the site could not be displayed. Reload the page to try again.</section>
      : this.props.children
  }
}

export default function App() {
  const [page, setPage] = useState<AppPage>('dashboard')
  const [companies, setCompanies] = useState<Candidate[]>([])
  const offset = 0
  const [selected, setSelected] = useState('')
  const [runs, setRuns] = useState<JobRun[] | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [health, setHealth] = useState<SystemHealth | null>(null)

  async function refresh() {
    setError('')
    try {
      const [universe, dailyRuns] = await Promise.all([
        api<{ items: Candidate[]; total_company_count: number }>(`/universe/candidates?exchange=NSE&limit=20&offset=${offset}`),
        api<JobRun[]>('/pipeline/daily/runs?limit=5'),
      ])
      setCompanies(universe.items)
      setRuns(dailyRuns)
      if (universe.items.length) setSelected(current => current || universe.items[0].company_isin)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Local API is unavailable')
    }
  }

  useEffect(() => {
    if ((page === 'data' || page === 'research') && runs === null) void refresh()
  }, [page, runs])

  useEffect(() => {
    if (page !== 'data') return
    let active = true
    const load = () => api<SystemHealth>('/health').then(value => active && setHealth(value)).catch(() => active && setHealth(null))
    void load()
    const timer = window.setInterval(() => { void load() }, 30000)
    return () => { active = false; window.clearInterval(timer) }
  }, [page])

  async function runNow() {
    setBusy(true); setNotice(''); setError('')
    try {
      const result = await api<{ status: string; session_date?: string }>('/pipeline/daily/run-now', { method: 'POST' })
      setNotice(`Daily run ${result.status}${result.session_date ? ` for ${result.session_date}` : ''}. The worker executes the queued run.`)
      await refresh()
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not queue the daily run') }
    finally { setBusy(false) }
  }

  async function runAutonomousScreen() {
    setBusy(true); setNotice(''); setError('')
    try {
      const result = await api<{ companies_processed: number; unique_technical_candidates: number; unique_candidates_evaluated: number; latest_completed_session: string | null; watchlist_status: string }>(
        '/universe/autonomous-screening/run', { method: 'POST' },
      )
      setNotice(`Screening saved for ${result.companies_processed} companies; ${result.unique_technical_candidates} unique technical candidates, ${result.unique_candidates_evaluated} evaluations saved. Latest completed session: ${result.latest_completed_session ?? 'unavailable'}; watchlist: ${humanLabel(result.watchlist_status)}.`)
      window.dispatchEvent(new Event('screener-refresh'))
      window.dispatchEvent(new Event('dashboard-refresh'))
      window.dispatchEvent(new Event('fundamental-refresh'))
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not run autonomous screening') }
    finally { setBusy(false) }
  }

  async function importReport(file?: File) {
    if (!file) return
    setBusy(true); setNotice(''); setError('')
    try {
      const result = await api<{ report_date: string; status: string; archive_sha256: string }>(
        `/nse/reports/import?filename=${encodeURIComponent(file.name)}`,
        { method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: file },
      )
      setNotice(`Imported ${result.report_date}: ${result.status} · ${result.archive_sha256}`)
      await refresh()
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Import failed') }
    finally { setBusy(false) }
  }

  return <PageErrorBoundary><div className="app-shell">
    <aside className="sidebar">
      <div className="brand"><span className="brand-mark">S</span><div><strong>SIRIUS</strong><small>CAPITAL RESEARCH</small></div></div>
      <div className="nav-label">WORKSPACE</div>
      <button className={page === 'dashboard' ? 'nav-item active' : 'nav-item'} onClick={() => setPage('dashboard')}><span>D</span> Dashboard</button>
      <button className={page === 'screener' ? 'nav-item active' : 'nav-item'} onClick={() => setPage('screener')}><span>⌕</span> Screener</button>
      <button className={page === 'approvals' ? 'nav-item active' : 'nav-item'} onClick={() => setPage('approvals')}><span>✓</span> Detection Review</button>
      <button className={page === 'fundamentals' ? 'nav-item active' : 'nav-item'} onClick={() => setPage('fundamentals')}><span>F</span> Fundamental Evaluation</button>
      <button className={page === 'research' ? 'nav-item active' : 'nav-item'} onClick={() => setPage('research')}><span>⌕</span> Company Research</button>
      <button className={page === 'data' ? 'nav-item active' : 'nav-item'} onClick={() => setPage('data')}><span>▦</span> Data Centre</button>
      <div className="sidebar-note"><span className="dot muted" />Local research instance<br /><small>Read-only analysis · no trading</small></div>
    </aside>

    <main className="main-area">
      <header className="topbar"><div><span className="eyebrow">INDIAN EQUITY RESEARCH</span><h1>{{ dashboard: 'Dashboard', screener: 'Screener', approvals: 'Detection Review', fundamentals: 'Fundamental Evaluation', research: 'Company Research', data: 'Data Centre', settings: 'Settings' }[page]}</h1></div><div className="top-actions"><span className="connection"><i className={`dot ${health?.services.postgresql.status === 'connected' ? '' : 'muted'}`} /> {health?.services.postgresql.status === 'connected' ? 'API + PostgreSQL' : health?.status === 'degraded' ? 'Database unavailable' : 'Services unverified'}</span><button className="button subtle" onClick={() => page === 'approvals' ? window.dispatchEvent(new Event('approval-refresh')) : page === 'fundamentals' ? window.dispatchEvent(new Event('fundamental-refresh')) : page === 'dashboard' ? window.dispatchEvent(new Event('dashboard-refresh')) : page === 'screener' ? window.dispatchEvent(new Event('screener-refresh')) : page === 'research' ? window.dispatchEvent(new Event('research-refresh')) : page === 'settings' ? window.dispatchEvent(new Event('settings-refresh')) : page === 'data' ? window.dispatchEvent(new Event('data-refresh')) : void refresh()} disabled={busy}>Refresh</button><button className="button subtle" onClick={() => setPage('settings')}>Settings</button></div></header>
      <div className="content">
        {error && <div className="alert error" role="alert">{error}</div>}
        {notice && <div className="alert success" role="status">{notice}</div>}
        <PageErrorBoundary key={page}>{page === 'dashboard'
          ? <Dashboard onNavigate={setPage} onSelect={(isin) => { setSelected(isin); setPage('research') }} />
          : page === 'screener'
            ? <Screener busy={busy} onQueueScan={runNow} onRunScreen={runAutonomousScreen} onResearch={(isin) => { setSelected(isin); setPage('research') }} />
            : page === 'data'
              ? <DataCentre runs={runs} health={health} busy={busy} onRun={runNow} onImport={importReport} onSelect={(isin) => { setSelected(isin); setPage('research') }} />
              : page === 'research'
            ? <CompanyResearch isin={selected} companies={companies} onSelect={setSelected} />
            : page === 'approvals'
              ? <ApprovalQueue onReview={(isin) => { setSelected(isin); setPage('research') }} />
              : page === 'fundamentals'
                ? <FundamentalEvaluationPage onReview={(isin) => { setSelected(isin); setPage('research') }} />
                : <SettingsPage />}</PageErrorBoundary>
      </div>
    </main>
  </div></PageErrorBoundary>
}

function Dashboard({ onNavigate, onSelect }: { onNavigate: (page: AppPage) => void; onSelect: (isin: string) => void }) {
  const [summary, setSummary] = useState<(DashboardSummary & { watchlist: PotentialCandidates }) | null>(null)
  const watchlist = summary?.watchlist
  const [chartCandidate, setChartCandidate] = useState<ResearchCandidate | null>(null)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  useEffect(() => {
    let active = true
    api<DashboardSummary & { watchlist: PotentialCandidates }>('/dashboard/summary').then(value => active && setSummary(value))
      .catch(caught => active && setError(caught instanceof Error ? caught.message : 'Could not load dashboard'))
    const handler = () => setReload(value => value + 1)
    window.addEventListener('dashboard-refresh', handler)
    return () => { active = false; window.removeEventListener('dashboard-refresh', handler) }
  }, [reload])
  const labels: Array<[string, string, AppPage]> = [
    ['Eligible NSE companies', 'eligible_nse_companies', 'data'], ['Companies with stored price history', 'price_history_companies', 'data'],
    ['Companies with stored results', 'companies_with_stored_detector_results', 'screener'], ['Unique technical candidates', 'technical_candidate_companies', 'screener'],
    ['VCP detections', 'vcp_discoveries', 'screener'], ['Pole & Flag detections', 'bull_flag_discoveries', 'screener'],
    ['Fundamentals evaluated', 'fundamentally_evaluated_companies', 'fundamentals'], ['Strong fundamentals', 'strong_fundamentals', 'fundamentals'],
    ['Next-session watchlist', 'next_session_watchlist', 'screener'], ['Data readiness warnings', 'readiness_warning_rows', 'data'],
  ]
  return <>
    <section className="hero-row"><div><span className="eyebrow gold">RESEARCH WORKFLOW</span><h2>Market and pipeline overview</h2><p>Counts come from the local database. Index context is only shown when an approved stored source is available.</p></div><span className="muted-label">{summary ? `Observed ${summary.observed_at}` : 'Loading database summary'}</span></section>
    {error && <div className="alert error" role="alert">{error}</div>}
    <section className="metric-grid">{labels.map(([label, key, page]) => <button className="metric metric-link" key={key} onClick={() => onNavigate(page)}><span>{label}</span><strong>{summary?.counts[key] ?? '—'}</strong><small>Open {page === 'data' ? 'Data Centre' : page}</small></button>)}</section>
    <section className="panel blocked-panel"><span className="eyebrow">MARKET DATA FRESHNESS</span><h3>{summary?.counts.latest_completed_session ?? 'Loading'}</h3><p>Latest detected candle: {summary ? (summary.counts.latest_detected_candle_date ?? 'No persisted screening result') : 'Loading'} · a next-session list is only published when prices match the latest completed NSE session.</p><div className="readiness-row"><span className="pill neutral">Autonomous research {summary ? (summary.workflow.research_qualification_enabled ? 'enabled' : 'disabled') : 'status loading'}</span><span className="pill neutral">Trading automation disabled</span></div></section>
    <section className="panel"><div className="section-heading"><div><span className="eyebrow gold">NEXT SESSION · RESEARCH ONLY</span><h3>Top-five fundamental and technical watchlist</h3></div><button className="text-button" onClick={() => onNavigate('fundamentals')}>Open evaluations</button></div>{watchlist?.items.length && watchlist.watchlist_status === 'incomplete_research' ? <p>Partial research · {watchlist.blocked_by.map(humanLabel).join(', ')}</p> : null}{watchlist ? watchlist.items.length ? <div className="event-list">{watchlist.items.slice(0, 5).map(item => <article className="event-row" key={item.company_isin}><div><strong>#{item.research_rank} · {item.company_name} ({item.symbol})</strong><small>{item.pattern === 'BULL_FLAG' ? 'Pole & Flag' : item.pattern} · {variantLabel(item.variant)} · {humanLabel(item.stage)} · strong fundamentals</small><small>Close {priceLabel(Number(item.latest_close))} · pivot {priceLabel(item.pivot)} · price date {item.latest_candle_date} · {sourceLabel(item.market_data_source)}</small><small>Risk: {item.risk_factors.map(humanLabel).join(' · ') || 'None recorded'}</small>
      <small>{item.reasons?.join(' · ')}</small>
      <details><summary>Fundamental checks</summary>{item.fundamental_checks?.map(check => <small key={check.criterion}>{humanLabel(check.criterion)} · {Array.isArray(check.value) ? check.value.join(', ') : financialValueLabel(check.value, check.unit)} {check.threshold && `· rule ${check.threshold}`}</small>)}</details></div>
      <div>{item.technical_detection_id && <button className="text-button" onClick={() => setChartCandidate(item)}>Chart</button>}<button className="text-button" onClick={() => onSelect(item.company_isin)}>Research</button></div></article>)}</div> : <p className="empty">{watchlist.watchlist_status === 'empty_no_qualified_candidates' ? 'Screening completed with no qualifying companies.' : 'A final watchlist is unavailable.'} Status: {humanLabel(watchlist.watchlist_status)}{watchlist.blocked_by.length ? ` · ${watchlist.blocked_by.map(humanLabel).join(', ')}` : ''}</p> : <p className="empty">Loading persisted research selections…</p>}</section>
    {chartCandidate?.technical_detection_id && <PageErrorBoundary key={chartCandidate.technical_detection_id}>
      <DetectionChartEvidence detection={{ identity_sha256: chartCandidate.technical_detection_id, company_isin: chartCandidate.company_isin, company_name: chartCandidate.company_name, pattern: chartCandidate.pattern, variant: chartCandidate.variant, as_of: chartCandidate.latest_candle_date }} onClose={() => setChartCandidate(null)} onResearch={onSelect} />
    </PageErrorBoundary>}
    <section className="data-grid">
      <div className="panel"><div className="section-heading"><div><span className="eyebrow">LATEST DISCOVERIES</span><h3>Stored technical research</h3></div><button className="text-button" onClick={() => onNavigate('screener')}>Open Screener</button></div>{summary ? summary.recent_discoveries.length ? summary.recent_discoveries.map(row => <article className="event-row" key={row.identity_sha256}><div><strong>{row.company_name ?? row.company_isin} · {row.pattern === 'BULL_FLAG' ? 'Bull Flag' : row.pattern}</strong><small>{row.as_of} · {row.timeframe} · {screeningStateLabel(row.state)}</small></div><button className="text-button" onClick={() => onSelect(row.company_isin)}>Research</button></article>) : <p className="empty">No active stored detections. Data-blocked outcomes remain visible in Screener.</p> : <p className="empty">Loading stored detections...</p>}</div>
      <div className="panel"><div className="section-heading"><div><span className="eyebrow">DAILY PIPELINE</span><h3>Recent runs</h3></div><button className="text-button" onClick={() => onNavigate('data')}>Data Centre</button></div>{summary ? summary.latest_daily_runs.length ? summary.latest_daily_runs.map(run => <article className="run-row" key={run.run_id}><div><strong>{run.session_date}</strong><small>{run.error_code ?? run.run_id}</small></div><span className="pill neutral">{run.status}</span></article>) : <p className="empty">No daily runs stored.</p> : <p className="empty">Loading daily runs...</p>}</div>
    </section>
    {summary?.workflow.potential_candidate_blockers.length ? <section className="panel"><span className="eyebrow">WORKFLOW BLOCKERS</span><div className="readiness-row">{summary.workflow.potential_candidate_blockers.map(item => <span key={item} className="pill neutral">{humanLabel(item)}</span>)}</div></section> : null}
  </>
}

function Screener({ busy, onQueueScan, onRunScreen, onResearch }: { busy: boolean; onQueueScan: () => void; onRunScreen: () => void; onResearch: (isin: string) => void }) {
  const [mode, setMode] = useState<'verified' | 'research_preview' | 'autonomous_research'>('autonomous_research')
  const [category, setCategory] = useState('')
  const [search, setSearch] = useState('')
  const [searchQuery, setSearchQuery] = useState('')
  const [offset, setOffset] = useState(0)
  const [snapshot, setSnapshot] = useState<VcpScreening | null>(null)
  const [selected, setSelected] = useState<{ row: VcpScreeningRow; variant: VcpVariantResult } | null>(null)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const [screening, setScreening] = useState(true)
  useEffect(() => {
    const timer = window.setTimeout(() => { setSearchQuery(search.trim()); setOffset(0) }, 250)
    return () => window.clearTimeout(timer)
  }, [search])
  const changeCategory = (value: string) => { setCategory(value); setOffset(0) }
  useEffect(() => {
    let active = true
    const categoryQuery = category ? `&category=${encodeURIComponent(category)}` : ''
    setScreening(true)
    api<VcpScreening>(`/universe/technical-screening?mode=${mode}&limit=50&offset=${offset}&search=${encodeURIComponent(searchQuery)}${categoryQuery}`)
      .then(value => { if (active) { setSnapshot(value); setError('') } })
      .catch(caught => active && setError(caught instanceof Error ? caught.message : 'Could not load the technical screener'))
      .finally(() => active && setScreening(false))
    const handler = () => setReload(value => value + 1)
    window.addEventListener('screener-refresh', handler)
    return () => { active = false; window.removeEventListener('screener-refresh', handler) }
  }, [mode, category, searchQuery, offset, reload])
  const summary = snapshot?.summary
  const preview = mode === 'research_preview'
  const resultCategories = [
    ['vcp_good_fundamentals', 'VCP · good fundamentals'],
    ['vcp_bad_fundamentals', 'VCP · weak fundamentals'],
    ['pole_flag_good_fundamentals', 'Pole & Flag · good fundamentals'],
    ['pole_flag_bad_fundamentals', 'Pole & Flag · weak fundamentals'],
  ] as const
  const otherCategories = [
    ['fundamental_review', 'Further fundamental review'],
    ['technical_review', 'Technical data review'],
    ['provisional_patterns', 'Provisional patterns'],
    ['no_valid_patterns', 'No valid patterns'],
    ['data_blocked', 'Data blocked'],
  ] as const
  return <>
    <section className="hero-row"><div><span className="eyebrow gold">NSE DAILY TECHNICAL SCREEN</span><h2>Company screener</h2><p>Frozen VCP and Pole & Flag rulebooks run on stored provider candles. Each result states its data basis and freshness.</p></div><button className="button primary" disabled={busy} onClick={onRunScreen}>{busy ? 'Screening…' : 'Run stored-data screening'}</button></section>
    <section className="panel">
      <div className="section-heading"><div><span className="eyebrow">ELIGIBLE UNIVERSE</span><h3>{summary?.companies_screened ?? (screening ? 'Loading...' : 'Unavailable')} screened · {summary?.eligible_companies ?? (screening ? 'Loading...' : 'Unavailable')} eligible</h3><p>Official market-cap report: {snapshot?.source_report_date ?? 'unavailable'} · strict ₹5,000–₹1,00,000 crore range</p></div><label>Screening mode<select value={mode} onChange={event => { setMode(event.target.value as typeof mode); setOffset(0) }}><option value="autonomous_research">Autonomous research · stored provider prices</option><option value="verified">Verified analytical series</option><option value="research_preview">Unpersisted preview diagnostics</option></select></label></div>
      {summary && <><progress className="screening-progress" value={summary.companies_screened} max={Math.max(1, summary.eligible_companies)} /><p className="basis-note">Collection: {summary.companies_with_historical_data} / {summary.eligible_companies} with daily history · {summary.companies_collection_queued} queued · {summary.companies_collection_running} running · {summary.companies_collection_failed} failed</p><p className="basis-note">Persisted screening: {summary.companies_screened} / {summary.eligible_companies} companies · latest completed NSE session {snapshot?.items[0]?.data_freshness.latest_completed_session ?? 'unavailable'} · stale candle companies {summary.stale_price_companies}</p><div className="readiness-row"><span className="pill neutral">VCP detections {summary.research_vcp_detections ?? 0}</span><span className="pill neutral">Pole & Flag detections {summary.research_pole_flag_detections ?? 0}</span><span className="pill neutral">Fundamentals evaluated {summary.fundamentally_evaluated_companies}</span><span className="pill neutral">Strong {summary.strong_fundamentals_companies}</span><span className="pill neutral">Weak {summary.weak_fundamentals_companies}</span><span className="pill neutral">Further review {summary.fundamental_review_companies}</span><span className="pill neutral">Data blocked {summary.data_blocked_companies}</span></div></>}
      <div className="readiness-row result-category-list">{resultCategories.map(([key, label]) => <button key={key} className={`pill ${category === key ? 'good' : 'neutral'}`} onClick={() => changeCategory(category === key ? '' : key)}>{label} · {summary?.candidate_category_counts?.[key] ?? (screening ? 'Loading...' : 'Unavailable')}</button>)}</div>
      <div className="readiness-row result-category-list">{otherCategories.map(([key, label]) => <button key={key} className={`pill ${category === key ? 'good' : 'neutral'}`} onClick={() => changeCategory(category === key ? '' : key)}>{label} · {summary?.candidate_category_counts?.[key] ?? (screening ? 'Loading...' : 'Unavailable')}</button>)}</div>
      {mode === 'autonomous_research' && <p className="basis-note">Research qualification uses provider-supplied prices exactly as stored. Adjustment methodology is unspecified; this is not independent verification. Missing latest-session prices keep the next-session watchlist unavailable.</p>}
      {preview && <p className="basis-note">This is an unpersisted diagnostic preview. It does not feed the fundamental workflow.</p>}
      {error && <div className="alert error" role="alert">{error}</div>}
      <div className="screener-search"><label>Company or symbol<input value={search} onChange={event => setSearch(event.target.value)} placeholder="Search the eligible universe" /></label><label>Result section<select value={category} onChange={event => changeCategory(event.target.value)}><option value="">All eligible companies</option>{[...resultCategories, ...otherCategories].map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label></div>
      <div className="table-wrap"><table><thead><tr><th>Company</th><th>Market cap</th><th>VCP</th><th>Pole & Flag</th><th>Fundamental assessment</th><th>Qualification</th><th /></tr></thead><tbody>{snapshot?.items.map(row => <tr key={row.company_isin}>
        <td className="company-cell">{row.company_name}<small>{row.symbol} · {row.company_isin}</small><small>Daily change {row.daily_change_percent == null ? "unavailable" : Number(row.daily_change_percent).toFixed(2) + "%"}</small><small>{row.historical_candle_count.toLocaleString()} stored · {row.screening_candle_count.toLocaleString()} analysis candles · latest {row.latest_candle_date ?? 'no history'}</small></td>
        <td>{moneyCrore(row.market_cap_inr)}<small>{row.market_cap_report_date} report</small></td>
        <PatternScreeningCell result={row.patterns.VCP} preview={preview} onChart={variant => setSelected({ row, variant })} />
        <PatternScreeningCell result={row.patterns.BULL_FLAG} preview={preview} onChart={variant => setSelected({ row, variant })} />
        <td><strong>{row.fundamental_assessment === 'not_evaluated' ? 'Not evaluated' : humanLabel(row.fundamental_assessment)}</strong><small>{row.fundamental_rejection_reasons.map(reason => humanLabel(reason)).join(' · ')}</small><small>{row.fundamental_review_reasons.map(reason => humanLabel(reason)).join(' · ')}</small></td>
        <td>{row.qualification_status}<small>Research policy only · production qualification disabled</small></td>
        <td><button className="text-button" onClick={() => onResearch(row.company_isin)}>Company research</button></td>
      </tr>)}{!screening && snapshot && !snapshot.items.length && <tr><td colSpan={7} className="empty">No companies match this result section.</td></tr>}</tbody></table></div>
      <div className="pagination"><button className="button subtle" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 50))}>Previous</button><span>{snapshot ? `Companies ${snapshot.total ? offset + 1 : 0}–${Math.min(offset + snapshot.items.length, snapshot.total)} of ${snapshot.total}` : screening ? 'Loading...' : 'Unavailable'}</span><button className="button subtle" disabled={!snapshot || offset + snapshot.items.length >= snapshot.total} onClick={() => setOffset(offset + 50)}>Next</button></div>
    </section>
    {selected && <VcpChartEvidence row={selected.row} variant={selected.variant} mode={mode} onClose={() => setSelected(null)} onResearch={onResearch} />}
    <details className="panel"><summary>Advanced detector diagnostics</summary><StoredDetectionResults busy={busy} onQueueScan={onQueueScan} onResearch={onResearch} /></details>
  </>
}

function humanLabel(value: string | null | undefined) { return typeof value === 'string' && value ? value.replaceAll('_', ' ') : 'Unavailable' }

function PatternScreeningCell({ result, preview, onChart }: { result: PatternScreeningResult; preview: boolean; onChart: (variant: VcpVariantResult) => void }) {
  const variant = result.variants.find(item => item.evidence?.geometry) ?? result.variants[0]
  const geometry = variant?.evidence?.geometry
  const reasons = Array.isArray(variant?.evidence?.rejection_reasons) ? variant.evidence.rejection_reasons : []
  const breakout = variant?.evidence?.breakout
  const breakoutVolume = breakout?.volume
  const dryUp = variant?.evidence?.volume_policy?.dry_up ?? geometry?.dry_up
  const chartVariant = variant?.variant ? variant : null
  const chartAvailable = Boolean(chartVariant && (preview ? chartVariant.input_series_sha256 : chartVariant.identity_sha256))
  const flagDetails = result.pattern === 'BULL_FLAG' && geometry
    ? `Pole +${percentLabel(geometry.pole_gain_fraction)} / ${fixedLabel(geometry.pole_duration_bars, 0)} bars · flag ${fixedLabel(geometry.flag_bars, 0)} bars · retracement ${percentLabel(geometry.flag_retracement_fraction)}`
    : ''
  const statusLabel = screeningStatusLabel[result.screening_status] ?? result.screening_status ?? 'Screening status unavailable'
  return <td><span className={`pill ${result.screening_status === 'VERIFIED_PATTERN' ? 'good' : 'neutral'}`}>{statusLabel}</span>
    {variant && <><small>{variantLabel(variant.variant)} · {screeningStateLabel(variant.state)} · as of {variant.as_of ?? '—'}</small><small>Pivot {priceLabel(geometry?.pivot ?? variant.pivot)} · support {priceLabel(geometry?.support ?? variant.support)}</small>{result.pattern === 'VCP' && <small>{Array.isArray(variant.contraction_depths) ? variant.contraction_depths.length ? `Contractions ${variant.contraction_depths.map(value => percentLabel(value)).join(' → ')}` : 'No contraction geometry' : 'Contraction data unavailable'}</small>}{flagDetails && <small>{flagDetails}</small>}{breakout && <small>Breakout close {priceLabel(breakout.close)} · pivot {priceLabel(breakout.pivot)}</small>}{breakoutVolume && <small>Breakout volume {humanLabel(breakoutVolume.status)} · {fixedLabel(breakoutVolume.ratio, 3)}×{breakoutVolume.minimum_ratio == null ? '' : ` · minimum ${fixedLabel(breakoutVolume.minimum_ratio, 2)}×`}</small>}{dryUp && <small>Volume dry-up {humanLabel(dryUp.status)} · {fixedLabel(dryUp.ratio, 3)}×{dryUp.maximum_ratio == null ? '' : ` · maximum ${fixedLabel(dryUp.maximum_ratio, 2)}×`}</small>}</>}
    {result.blocked_reasons.map(item => <small key={item.code}>{item.message}</small>)}{result.verification_warnings.map((warning, index) => <small key={`${warning}-${index}`}>{warning}</small>)}{reasons.map(reason => <small key={reason}>Detector reason: {humanLabel(reason)}</small>)}
    {chartAvailable && chartVariant && <button className="text-button" onClick={() => onChart(chartVariant)}>Candlestick chart</button>}
  </td>
}

function VcpChartEvidence({ row, variant, mode, onClose, onResearch }: { row: VcpScreeningRow; variant: VcpVariantResult; mode: 'verified' | 'research_preview' | 'autonomous_research'; onClose: () => void; onResearch: (isin: string) => void }) {
  const [chart, setChart] = useState<PreviewChartPayload | DetectionChartPayload | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    setChart(null); setError('')
    let path: string
    if (mode === 'research_preview') {
      if (!variant.variant || !variant.input_series_sha256) {
        setError('Matching candle evidence is unavailable: variant identity is missing.')
        return () => { active = false }
      }
      path = `/universe/vcp-screening/${row.company_isin}/preview-chart?pattern=${variant.pattern}&variant=${encodeURIComponent(variant.variant)}&input_series_sha256=${encodeURIComponent(variant.input_series_sha256)}`
    } else {
      if (!variant.identity_sha256) {
        setError('Matching candle evidence is unavailable: stored detection identity is missing.')
        return () => { active = false }
      }
      path = `/technical-detections/${variant.identity_sha256}/chart-evidence`
    }
    api<PreviewChartPayload | DetectionChartPayload>(path).then(value => {
      if (!active) return
      setChart(value)
      if (!value.matched) setError(`Matching candle evidence is unavailable: ${value.reason ?? 'series verification pending'}.`)
    }).catch(caught => active && setError(caught instanceof Error ? caught.message : 'Could not load chart evidence'))
    return () => { active = false }
  }, [row.company_isin, variant, mode])
  const hasGeometry = Boolean(chart?.evidence?.geometry)
  const annotation = chart?.matched && chart.evidence && hasGeometry ? { pattern: variant.pattern, evidence: chart.evidence } : undefined
  const patternName = variant.pattern === 'BULL_FLAG' ? 'Pole & Flag' : 'VCP'
  return <section className="panel chart-panel"><div className="section-heading"><div><span className="eyebrow">{mode === 'research_preview' ? 'RESEARCH PREVIEW CHART' : mode === 'autonomous_research' ? 'PERSISTED RESEARCH CHART' : 'VERIFIED CHART'} · {variant.as_of}</span><h3>{row.company_name} · {patternName} · {variantLabel(variant.variant)}</h3></div><div><button className="text-button" onClick={() => onResearch(row.company_isin)}>Open Company Research</button><button className="text-button" onClick={onClose}>Close</button></div></div><p className="basis-note">{mode === 'research_preview' ? `Unverified provider prices · diagnostic only · ${screeningStateLabel(chart?.state ?? variant.state)}` : mode === 'autonomous_research' ? `${humanLabel(chart?.price_basis ?? 'provider_supplied_methodology_unspecified')} · ${screeningStateLabel(chart?.state ?? variant.state)}` : `Verified price basis · ${'verification_states' in (chart ?? {}) ? (chart as DetectionChartPayload).verification_states.join(', ') : ''}`}</p>{chart?.matched && <CandlestickChart candles={chart.candles} annotation={annotation} />}{mode !== 'verified' && chart?.matched && !hasGeometry && <p className="basis-note">No valid {patternName} geometry was found. Candles remain available for review.</p>}{error && <p className="empty">{error}</p>}<details><summary>Pattern, volume and pivot evidence</summary><pre className="evidence-json">{JSON.stringify(chart?.evidence ?? variant.evidence, null, 2)}</pre></details></section>
}

function StoredDetectionResults({ busy, onQueueScan, onResearch }: { busy: boolean; onQueueScan: () => void; onResearch: (isin: string) => void }) {
  const [pattern, setPattern] = useState('')
  const [state, setState] = useState('')
  const [timeframe, setTimeframe] = useState('1D')
  const [exchange, setExchange] = useState('NSE')
  const [readiness, setReadiness] = useState('')
  const [search, setSearch] = useState('')
  const [minimumCap, setMinimumCap] = useState('')
  const [maximumCap, setMaximumCap] = useState('')
  const [detections, setDetections] = useState<ApiPage<TechnicalDetection>>({ items: [], total: 0 })
  const [loading, setLoading] = useState(true)
  const [detectionOffset, setDetectionOffset] = useState(0)
  const [capCandidates, setCapCandidates] = useState<Candidate[]>([])
  const [selected, setSelected] = useState<TechnicalDetection | null>(null)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  useEffect(() => {
    let active = true
    setLoading(true)
    setError('')
    const params = new URLSearchParams({ exchange, timeframe, limit: '500', offset: String(detectionOffset) })
    if (pattern) params.set('pattern', pattern)
    if (state) params.set('state', state)
    if (readiness) params.set('readiness', readiness)
    if (search.trim()) params.set('search', search.trim())
    Promise.all([
      api<ApiPage<TechnicalDetection>>(`/technical-detections?${params}`),
      api<{ items: Candidate[] }>(`/universe/candidates?exchange=${exchange}&limit=500`),
    ]).then(([rows, universe]) => { if (active) { setDetections(rows); setCapCandidates(universe.items); setError('') } })
      .catch(caught => active && setError(caught instanceof Error ? caught.message : 'Could not load screening results'))
      .finally(() => active && setLoading(false))
    const handler = () => setReload(value => value + 1)
    window.addEventListener('screener-refresh', handler)
    return () => { active = false; window.removeEventListener('screener-refresh', handler) }
  }, [pattern, state, timeframe, exchange, readiness, search, detectionOffset, reload])
  const capByIsin = new Map(capCandidates.map(item => [item.company_isin, item.market_cap_inr ? Number(item.market_cap_inr) / 10_000_000 : null]))
  const shown = detections.items.filter(row => {
    const cap = capByIsin.get(row.company_isin)
    if (minimumCap && (cap == null || cap < Number(minimumCap))) return false
    if (maximumCap && (cap == null || cap > Number(maximumCap))) return false
    return true
  })
  return <>
    <section className="hero-row"><div><span className="eyebrow gold">TECHNICAL RESEARCH</span><h2>Pattern screening</h2><p>Results are persisted detector output. DATA_BLOCKED records explain missing evidence and cannot enter approval.</p></div><button className="button primary" disabled={busy} onClick={onQueueScan}>{busy ? 'Queueing…' : 'Queue daily collection & screening'}</button></section>
    <section className="panel"><div className="screener-filters">
      <label>Pattern<select value={pattern} onChange={event => setPattern(event.target.value)}><option value="">All patterns</option><option value="VCP">VCP</option><option value="BULL_FLAG">Bull Flag</option></select></label>
      <label>Exchange<select value={exchange} onChange={event => setExchange(event.target.value)}><option value="NSE">NSE</option><option value="BSE">BSE</option></select></label>
      <label>Timeframe<select value={timeframe} onChange={event => setTimeframe(event.target.value)}><option value="1D">Daily</option><option value="1W" disabled>Weekly (disabled pending coverage)</option></select></label>
      <label>Detector state<select value={state} onChange={event => setState(event.target.value)}><option value="">All stored states</option><option value="FORMING">Forming</option><option value="NEAR_PIVOT">Near pivot</option><option value="BREAKOUT_ATTEMPT">Breakout attempt</option><option value="BREAKOUT_PRICE_CONFIRMED">Price confirmed</option><option value="BREAKOUT_VOLUME_CONFIRMED">Volume confirmed</option><option value="DATA_BLOCKED">Data blocked</option><option value="NO_PATTERN">No pattern</option></select></label>
      <label>Adjusted-series readiness<select value={readiness} onChange={event => setReadiness(event.target.value)}><option value="">All readiness</option><option value="ready">Ready</option><option value="blocked">Blocked or missing</option></select></label>
      <label>Company / ISIN<input value={search} onChange={event => setSearch(event.target.value)} placeholder="Search stored results" /></label>
      <label>Min market cap (₹ Cr)<input inputMode="decimal" value={minimumCap} onChange={event => setMinimumCap(event.target.value)} /></label>
      <label>Max market cap (₹ Cr)<input inputMode="decimal" value={maximumCap} onChange={event => setMaximumCap(event.target.value)} /></label>
    </div><small className="evidence">Market-cap filters use the exchange’s stored universe snapshot. Records without a mapped cap are excluded only when a cap bound is set.</small></section>
    {error && <div className="alert error" role="alert">{error}</div>}
    <section className="panel"><div className="section-heading"><div><span className="eyebrow">DETECTION RESULTS</span><h3>{loading ? 'Loading detection results...' : error ? 'Detection results unavailable' : `${shown.length} shown · ${detections.total} stored matches before market-cap bounds`}</h3></div><span className="pill neutral">Research only</span></div><div className="table-wrap"><table><thead><tr><th>Company</th><th>Pattern</th><th>Timeframe</th><th>As of</th><th>State</th><th>Pivot known</th><th>Rulebook</th><th /></tr></thead><tbody>{!loading && !error && shown.map(row => <tr key={row.identity_sha256}><td>{row.company_name}<small>{row.company_isin} · {moneyCrore(capByIsin.has(row.company_isin) && capByIsin.get(row.company_isin) != null ? String((capByIsin.get(row.company_isin) ?? 0) * 10_000_000) : null)}</small></td><td>{row.pattern}<small>{row.variant ?? 'standard'}</small></td><td>{row.timeframe}</td><td>{row.as_of}</td><td><span className={`pill ${row.state === 'ACTIVE' ? 'good' : 'neutral'}`}>{row.state}</span></td><td>{row.pivot_known_at ?? 'Unavailable'}</td><td>{row.rulebook_version}<small>{row.rulebook_sha256.slice(0, 12)}</small></td><td><button className="text-button" onClick={() => setSelected(row)}>Chart evidence</button></td></tr>)}{!loading && !error && !shown.length && <tr><td colSpan={8} className="empty">No stored detections match these filters. This does not imply there are no patterns in unscanned companies.</td></tr>}</tbody></table></div><div className="pagination"><button className="button subtle" disabled={loading || detectionOffset === 0} onClick={() => setDetectionOffset(Math.max(0, detectionOffset - 500))}>Previous</button><span>{loading ? 'Loading...' : error ? 'Unavailable' : `Stored matches ${detections.total ? detectionOffset + 1 : 0}–${Math.min(detectionOffset + detections.items.length, detections.total)} of ${detections.total}`}</span><button className="button subtle" disabled={loading || detectionOffset + detections.items.length >= detections.total} onClick={() => setDetectionOffset(detectionOffset + 500)}>Next</button></div></section>
    {selected && <DetectionChartEvidence detection={selected} onClose={() => setSelected(null)} onResearch={onResearch} />}
    <OutcomeResearchPanel detections={detections.items} />
  </>
}

function DetectionChartEvidence({ detection, onClose, onResearch }: { detection: Pick<TechnicalDetection, 'identity_sha256' | 'company_isin' | 'company_name' | 'pattern' | 'variant' | 'as_of'> & Partial<Pick<TechnicalDetection, 'evidence' | 'rulebook_version' | 'input_series_sha256'>>; onClose?: () => void; onResearch?: (isin: string) => void }) {
  const [chartEvidence, setChartEvidence] = useState<DetectionChartPayload | null>(null)
  const [candles, setCandles] = useState<Candle[]>([])
  const [error, setError] = useState('')
  const annotation = useMemo(() => chartEvidence?.matched
    ? { pattern: detection.pattern, evidence: chartEvidence.evidence }
    : undefined, [chartEvidence, detection.pattern])
  useEffect(() => {
    let active = true
    setChartEvidence(null); setCandles([]); setError('')
    api<DetectionChartPayload>(`/technical-detections/${detection.identity_sha256}/chart-evidence`)
      .then(value => {
        if (!active) return
        setChartEvidence(value)
        if (value.matched) setCandles(value.candles)
        else setError(`Exact verified detector input is unavailable: ${value.reason ?? 'series verification pending'}.`)
      }).catch(caught => active && setError(caught instanceof Error ? caught.message : 'Could not load chart evidence'))
    return () => { active = false }
  }, [detection.identity_sha256])
  return <section className="panel chart-panel"><div className="section-heading"><div><span className="eyebrow">CHART EVIDENCE · {detection.as_of}</span><h3>{detection.company_name} · {detection.pattern} {detection.variant ?? ''}</h3></div><div>{onResearch && <button className="text-button" onClick={() => onResearch(detection.company_isin)}>Open Company Research</button>}{onClose && <button className="text-button" onClick={onClose}>Close</button>}</div></div><p className="basis-note">{chartEvidence?.matched ? `Exact detector input · ${chartEvidence.price_basis} · ${chartEvidence.verification_states.join(', ')}` : error || 'Loading detector-matched candles…'}</p>{candles.length ? <CandlestickChart candles={candles} annotation={annotation} /> : <p className="empty">{error || 'No verified detector-matched candles are available.'}</p>}<details><summary>Detection explanation and measurements</summary><pre className="evidence-json">{JSON.stringify(chartEvidence?.evidence ?? detection.evidence, null, 2)}</pre></details><small className="evidence">{detection.rulebook_version ? `Rulebook ${detection.rulebook_version} · ` : ''}{detection.input_series_sha256 ? `Input ${detection.input_series_sha256} · ` : ''}Research only</small></section>
}

function OutcomeResearchPanel({ detections }: { detections: TechnicalDetection[] }) {
  const [cost, setCost] = useState('')
  const [slippage, setSlippage] = useState('')
  const [observations, setObservations] = useState<OutcomeObservation[]>([])
  const [cohort, setCohort] = useState<Record<string, any> | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  async function refresh() {
    setError('')
    try {
      const list = await api<{ items: OutcomeObservation[] }>('/outcome-research/observations?limit=100')
      setObservations(list.items)
      if (cost.trim() && slippage.trim()) {
        setCohort(await api<Record<string, any>>(`/outcome-research/cohort?round_trip_cost_bps=${encodeURIComponent(cost)}&round_trip_slippage_bps=${encodeURIComponent(slippage)}`))
      } else setCohort(null)
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not load outcome research') }
  }
  useEffect(() => { void refresh() }, [])
  async function observe(detection: TechnicalDetection) {
    setBusy(true); setNotice(''); setError('')
    try {
      const result = await api<OutcomeObservation>(`/technical-detections/${detection.identity_sha256}/outcome-observation`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ round_trip_cost_bps: cost, round_trip_slippage_bps: slippage }),
      })
      setNotice(`Outcome observation recorded: ${result.status}${result.result && 'blockers' in result.result ? ` · ${(result.result.blockers as string[]).join(', ')}` : ''}.`)
      await refresh()
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not record outcome') }
    finally { setBusy(false) }
  }
  return <section className="panel"><div className="section-heading"><div><span className="eyebrow">HISTORICAL OUTCOME RESEARCH</span><h3>Observed daily-bar outcomes</h3></div><span className="pill neutral">No prediction or qualification</span></div><p className="basis-note">Recording uses the backend’s verified raw-price, calendar, corporate-action, freshness and timing gates. Daily bars do not establish target-versus-stop order.</p><div className="fundamental-controls"><label>Round-trip cost (bps)<input required inputMode="decimal" value={cost} onChange={event => setCost(event.target.value)} /></label><label>Round-trip slippage (bps)<input required inputMode="decimal" value={slippage} onChange={event => setSlippage(event.target.value)} /></label><button className="button subtle" onClick={() => void refresh()}>Refresh outcomes</button></div>{error && <div className="alert error" role="alert">{error}</div>}{notice && <div className="alert success" role="status">{notice}</div>}<div className="table-wrap"><table><thead><tr><th>Company / pattern</th><th>Decision date</th><th>State</th><th>Action</th></tr></thead><tbody>{detections.filter(row => row.timeframe === '1D').map(row => <tr key={row.identity_sha256}><td>{row.company_name}<small>{row.pattern} · {row.variant ?? 'standard'} · {row.company_isin}</small></td><td>{row.as_of}</td><td>{row.state}</td><td><button className="text-button" disabled={busy || !cost.trim() || !slippage.trim()} onClick={() => void observe(row)}>Record outcome</button></td></tr>)}{!detections.some(row => row.timeframe === '1D') && <tr><td colSpan={4} className="empty">No daily detections in the current filter.</td></tr>}</tbody></table></div>{cohort && <div className="basis-note">Cohort: {cohort.unique_episode_count ?? 0} completed unique episodes · costs {cohort.round_trip_cost_bps} bps · slippage {cohort.round_trip_slippage_bps} bps · {cohort.evidence_label}</div>}<div className="event-list">{observations.slice(0, 10).map(row => <article className="event-row" key={row.observation_id}><div><strong>{row.company_isin} · {row.pattern_tags.join(', ') || 'unclassified'}</strong><small>{row.decision_date} → {row.entry_date ?? 'no entry'} · {row.status}</small><small>{row.status === 'completed' ? `1D ${row.result.horizons?.['1']?.net_close_return_pct ?? '—'}% · 2D ${row.result.horizons?.['2']?.net_close_return_pct ?? '—'}% · 3D ${row.result.horizons?.['3']?.net_close_return_pct ?? '—'}%` : ((row.result.blockers ?? []) as string[]).join(', ')}</small></div><span className="pill neutral">Observed</span></article>)}{!observations.length && <p className="empty">No outcomes stored. A new observation may be blocked by live evidence gates.</p>}</div></section>
}

function SettingsPage() {
  const [settings, setSettings] = useState<Record<string, any> | null>(null)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  useEffect(() => { let active = true; const load = () => api<Record<string, any>>('/settings/status').then(value => active && setSettings(value)).catch(caught => active && setError(caught instanceof Error ? caught.message : 'Could not load settings')); void load(); const handler = () => setReload(value => value + 1); window.addEventListener('settings-refresh', handler); return () => { active = false; window.removeEventListener('settings-refresh', handler) } }, [reload])
  return <><section className="hero-row"><div><span className="eyebrow gold">LOCKED CONFIGURATION</span><h2>Research settings</h2><p>Versioned local research policies are active. Results are research-only and do not place orders.</p></div><span className="pill neutral">{settings?.editable ? 'Editable' : 'Read only'}</span></section>{error && <div className="alert error" role="alert">{error}</div>}<section className="metric-grid"><Metric label="Research mode" value={settings?.research_mode ?? 'Loading'} detail="No order execution"/><Metric label="Production qualification" value={settings?.production_qualification_enabled ? 'Enabled' : 'Disabled'} detail="Research qualification is enabled; trading remains disabled"/><Metric label="Market-cap range" value={settings ? `> ₹${settings.market_cap_floor_crore} Cr · < ₹${settings.market_cap_ceiling_crore} Cr` : 'Loading'} detail="Both limits are exclusive"/><Metric label="Upstox configuration" value={settings?.upstox_configuration ?? 'Loading'} detail="Secret value is not returned"/></section><section className="panel"><div className="section-heading"><div><span className="eyebrow">ACTIVE POLICY VERSIONS</span><h3>Technical rulebooks</h3></div></div>{settings?.technical_rulebooks && Object.entries(settings.technical_rulebooks).map(([name, value]) => <article className="event-row" key={name}><div><strong>{name}</strong><small>{(value as Record<string, string>).version} · SHA-256 {(value as Record<string, string>).sha256}</small></div><span className="pill neutral">Locked</span></article>)}<article className="event-row"><div><strong>Financial reporting periods</strong><small>{settings?.financial_reporting_period_policy ?? 'Loading'}</small></div><span className="pill neutral">Active</span></article></section><section className="data-grid"><div className="panel"><span className="eyebrow">COLLECTION SCHEDULE</span><p>{settings?.collection_schedule ? `${settings.collection_schedule.enabled ? 'Enabled' : 'Disabled'} · ${settings.collection_schedule.time} ${settings.collection_schedule.timezone} · worker poll ${settings.collection_schedule.worker_poll_seconds}s` : 'Loading schedule'}</p></div><div className="panel"><span className="eyebrow">STORAGE</span><p>{settings?.storage ? `${(settings.storage.free_bytes / 1_073_741_824).toFixed(2)} GiB free of ${(settings.storage.total_bytes / 1_073_741_824).toFixed(2)} GiB · no configured app limit` : 'Loading storage'}</p></div></section></>
}

function ApprovalQueue({ onReview }: { onReview: (isin: string) => void }) {
  const [queue, setQueue] = useState<{ as_of: string | null; total_companies: number; items: ApprovalCandidate[]; excluded_count: number; excluded: ApprovalSnapshot['snapshot']['excluded'] } | null>(null)
  const [history, setHistory] = useState<ApprovalHistory[]>([])
  const [selected, setSelected] = useState<string[]>([])
  const [confirmation, setConfirmation] = useState<{ snapshot: ApprovalSnapshot; decision: 'approved' | 'rejected' | 'deferred'; reason: string } | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const dialogRef = useRef<HTMLElement>(null)
  const returnFocusRef = useRef<HTMLElement | null>(null)

  useEffect(() => {
    if (confirmation) {
      dialogRef.current?.querySelector<HTMLElement>('textarea')?.focus()
      return
    }
    const target = returnFocusRef.current
    returnFocusRef.current = null
    if (target) (target.isConnected ? target : document.querySelector<HTMLElement>('.hero-row .button'))?.focus()
  }, [confirmation])

  async function refresh() {
    setError('')
    try {
      const [pending, batches] = await Promise.all([
        api<NonNullable<typeof queue>>('/approval-queue'),
        api<ApprovalHistory[]>('/approval-batches?limit=50'),
      ])
      setQueue(pending)
      setHistory(batches)
      setSelected(current => current.filter(isin => pending.items.some(item => item.company_isin === isin)))
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not load the approval queue') }
  }

  useEffect(() => {
    void refresh()
    const handler = () => { void refresh() }
    window.addEventListener('approval-refresh', handler)
    return () => window.removeEventListener('approval-refresh', handler)
  }, [])

  async function prepare(decision: 'approved' | 'rejected' | 'deferred', companies?: string[]) {
    if (!queue?.as_of) return
    returnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setBusy(true); setError(''); setNotice('')
    try {
      const snapshot = await api<ApprovalSnapshot>('/approval-batches/snapshot', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ idempotency_key: crypto.randomUUID(), as_of: queue.as_of,
          ...(companies ? { selected_company_isins: companies } : {}) }),
      })
      if (!snapshot.snapshot.company_count) { setNotice('The saved snapshot contains no pending companies. Refresh the queue.'); await refresh(); return }
      setConfirmation({ snapshot, decision, reason: '' })
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not create the review snapshot') }
    finally { setBusy(false) }
  }

  async function commit() {
    if (!confirmation) return
    const { snapshot, decision, reason } = confirmation
    setBusy(true); setError('')
    try {
      const result = await api<ApprovalSnapshot>(`/approval-batches/${snapshot.batch_id}/commit`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ decision, confirmed: true, expected_company_count: snapshot.snapshot.company_count,
          ...(reason.trim() ? { reason: reason.trim() } : {}) }),
      })
      setNotice(`${result.result && 'decisions_saved_count' in result.result ? String(result.result.decisions_saved_count) : '0'} company decisions saved as ${decision}.`)
      setConfirmation(null); setSelected([]); await refresh()
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not save the decision') }
    finally { setBusy(false) }
  }

  return <>
    <section className="hero-row"><div><span className="eyebrow">OPTIONAL DETECTION REVIEW</span><h2>Technical candidates</h2><p>Review and record optional human decisions for audit. Current eligible detections proceed to fundamental evaluation automatically; these decisions do not gate that workflow.</p></div><button className="button subtle" onClick={() => void refresh()} disabled={busy}>Refresh review</button></section>
    {error && <div className="alert error" role="alert">{error}</div>}
    {notice && <div className="alert success" role="status">{notice}</div>}
    <section className="metric-grid approval-metrics"><Metric label="Companies available for optional review" value={String(queue?.total_companies ?? '—')} detail={queue?.as_of ? `Detection date ${queue.as_of}` : 'No stored detections'} /><Metric label="Blocked or excluded detections" value={String(queue?.excluded_count ?? '—')} detail="Review the recorded blocker below" /><Metric label="Selected" value={String(selected.length)} detail="Unique companies" /><Metric label="Workflow" value="Automatic" detail="Human decisions remain audit-only" /></section>
    <section className="panel"><div className="section-heading"><div><span className="eyebrow">PENDING REVIEW</span><h3>Companies and matching detections</h3></div><div className="approval-actions"><button className="button outline" onClick={() => void prepare('approved', selected)} disabled={busy || !selected.length}>Approve selected</button><button className="button outline" onClick={() => void prepare('rejected', selected)} disabled={busy || !selected.length}>Reject selected</button><button className="button outline" onClick={() => void prepare('deferred', selected)} disabled={busy || !selected.length}>Defer selected</button><button className="button primary" onClick={() => void prepare('approved')} disabled={busy || !queue?.total_companies}>Approve all pending</button></div></div>
      <div className="table-wrap"><table><thead><tr><th><input type="checkbox" aria-label="Select all pending companies" checked={Boolean(queue?.items.length && selected.length === queue.items.length)} onChange={event => setSelected(event.target.checked ? (queue?.items.map(item => item.company_isin) ?? []) : [])} /></th><th>Company</th><th>ISIN</th><th>Detection date</th><th>Patterns and states</th><th>Evidence versions</th><th>Actions</th></tr></thead><tbody>
        {queue?.items.map(item => <tr key={item.company_isin}><td><input type="checkbox" aria-label={`Select ${item.company_name}`} checked={selected.includes(item.company_isin)} onChange={event => setSelected(current => event.target.checked ? [...new Set([...current, item.company_isin])] : current.filter(value => value !== item.company_isin))} /></td><td className="company-cell">{item.company_name}</td><td className="mono">{item.company_isin}</td><td>{item.as_of}</td><td>{item.detections.map(row => `${row.pattern === 'BULL_FLAG' ? 'Bull Flag' : row.pattern}${row.variant ? ` (${row.pattern === 'VCP' ? variantLabel(row.variant) : row.variant})` : ''} · ${screeningStateLabel(row.state)}`).join('; ')}</td><td>{item.detections.map(row => row.rulebook_version).join('; ')}</td><td><div className="approval-row-actions"><button className="text-button" onClick={() => onReview(item.company_isin)}>Review chart</button><button className="text-button" onClick={() => void prepare('approved', [item.company_isin])} disabled={busy}>Approve</button><button className="text-button" onClick={() => void prepare('rejected', [item.company_isin])} disabled={busy}>Reject</button><button className="text-button" onClick={() => void prepare('deferred', [item.company_isin])} disabled={busy}>Defer</button></div></td></tr>)}
        {!queue?.items.length && <tr><td colSpan={7} className="empty">No eligible pending detections. DATA_BLOCKED, NO_PATTERN and FAILED results remain visible as excluded evidence below.</td></tr>}
      </tbody></table></div>
    </section>
    {Boolean(queue?.excluded.length) && <section className="panel"><div className="section-heading"><div><span className="eyebrow">NOT APPROVABLE</span><h3>Blocked and excluded evidence</h3></div></div><div className="event-list">{queue?.excluded.map((item, index) => <article className="event-row" key={`${item.company_isin}-${item.detection_ids[0] ?? index}`}><div><strong>{item.company_name ?? item.company_isin}</strong><small>{item.company_isin} · {item.reason}</small><small>{item.detection_ids.length} detection record(s)</small></div><span className="pill neutral">Excluded</span></article>)}</div></section>}
    <section className="panel"><div className="section-heading"><div><span className="eyebrow">AUDIT HISTORY</span><h3>Approval decisions</h3></div></div><div className="table-wrap"><table><thead><tr><th>Created</th><th>Scope date</th><th>Status</th><th>Decision</th><th>Companies</th><th>Actor / reason</th></tr></thead><tbody>
      {history.flatMap(batch => batch.decisions.length ? batch.decisions.map((row, index) => <tr key={`${batch.batch_id}-${row.company_isin}-${index}`}><td>{batch.decided_at ?? batch.created_at}</td><td>{batch.snapshot.scope.as_of ?? '—'}</td><td>{batch.status}</td><td>{row.decision}</td><td>{row.company_isin}</td><td>{row.actor_id}{row.reason ? ` · ${row.reason}` : ''}</td></tr>) : <tr key={batch.batch_id}><td>{batch.created_at}</td><td>{batch.snapshot.scope.as_of ?? '—'}</td><td>{batch.status}</td><td>Awaiting decision</td><td>{batch.snapshot.company_count} companies in saved snapshot</td><td>{batch.actor_id}</td></tr>)}
      {!history.some(batch => batch.decisions.length) && <tr><td colSpan={6} className="empty">No human decisions recorded.</td></tr>}
    </tbody></table></div></section>
    {confirmation && <div className="approval-backdrop"><section ref={dialogRef} className="approval-dialog" role="dialog" aria-modal="true" aria-labelledby="approval-confirm-title" onKeyDown={event => {
      if (event.key === 'Escape') { setConfirmation(null); return }
      if (event.key !== 'Tab') return
      const controls = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('textarea:not(:disabled), button:not(:disabled)'))
      const first = controls[0]
      const last = controls.at(-1)
      if (!first || !last) return
      const active = document.activeElement
      if (event.shiftKey && (active === first || !event.currentTarget.contains(active))) {
        event.preventDefault(); last.focus()
      } else if (!event.shiftKey && (active === last || !event.currentTarget.contains(active))) {
        event.preventDefault(); first.focus()
      }
    }}><span className="eyebrow">CONFIRM REVIEW ACTION</span><h2 id="approval-confirm-title">{confirmation.decision === 'approved' ? 'Approve' : confirmation.decision === 'rejected' ? 'Reject' : 'Defer'} {confirmation.snapshot.snapshot.company_count} unique {confirmation.snapshot.snapshot.company_count === 1 ? 'company' : 'companies'}?</h2><p>Detection date: <strong>{confirmation.snapshot.snapshot.scope.as_of ?? 'Unavailable'}</strong>. Approval only makes a company eligible for the next research stage.</p><strong>Included in this exact snapshot</strong><ul>{confirmation.snapshot.snapshot.included.map(item => <li key={item.company_isin}>{item.company_name} · {item.company_isin} · {item.detections.map(row => row.pattern).join(', ')}</li>)}</ul><strong>Excluded from this snapshot: {confirmation.snapshot.snapshot.excluded.length}</strong><ul>{confirmation.snapshot.snapshot.excluded.slice(0, 8).map((item, index) => <li key={`${item.company_isin}-${index}`}>{item.company_name ?? item.company_isin} · {item.reason}</li>)}{confirmation.snapshot.snapshot.excluded.length > 8 && <li>{confirmation.snapshot.snapshot.excluded.length - 8} more excluded records</li>}</ul><p>Later detections stay outside this saved batch.</p><label className="reason-label">Review reason (optional)<textarea value={confirmation.reason} maxLength={1000} onChange={event => setConfirmation(current => current ? { ...current, reason: event.target.value } : null)} /></label><div className="approval-actions"><button className="button subtle" onClick={() => setConfirmation(null)} disabled={busy}>Cancel</button><button className="button primary" onClick={() => void commit()} disabled={busy}>Confirm {confirmation.decision}</button></div></section></div>}
  </>
}

function FundamentalEvaluationPage({ onReview }: { onReview: (isin: string) => void }) {
  const [queue, setQueue] = useState<FundamentalQueue | null>(null)
  const [potential, setPotential] = useState<PotentialCandidates | null>(null)
  const [isin, setIsin] = useState('')
  const [basis, setBasis] = useState<'consolidated' | 'standalone'>('consolidated')
  const [evaluation, setEvaluation] = useState<FundamentalEvaluation | null>(null)
  const [history, setHistory] = useState<FundamentalEvaluation[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function refresh() {
    setError('')
    try {
      const [nextQueue, nextPotential] = await Promise.all([
        api<FundamentalQueue>('/fundamental-evaluation/queue'),
        api<NonNullable<typeof potential>>('/fundamental-evaluation/potential-candidates'),
      ])
      setQueue(nextQueue)
      setPotential(nextPotential)
      setIsin(current => nextQueue.items.some(item => item.company_isin === current)
        ? current : nextQueue.items[0]?.company_isin ?? '')
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not load fundamental evaluation data')
    }
  }

  useEffect(() => {
    void refresh()
    const handler = () => { void refresh() }
    window.addEventListener('fundamental-refresh', handler)
    return () => window.removeEventListener('fundamental-refresh', handler)
  }, [])

  useEffect(() => {
    setEvaluation(null)
    setHistory([])
    if (!isin) return
    let active = true
    api<{ items: FundamentalEvaluation[] }>(`/companies/${isin}/fundamental-evaluations?accounting_basis=${basis}`)
      .then(value => { if (active) setHistory(value.items) })
      .catch(caught => active && setError(caught instanceof Error ? caught.message : 'Could not load evaluation history'))
    return () => { active = false }
  }, [isin, basis])

  async function runEvaluation() {
    if (!isin) return
    setBusy(true); setError('')
    try {
      const result = await api<FundamentalEvaluation>(`/companies/${isin}/fundamental-evaluations`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ accounting_basis: basis }),
      })
      setEvaluation(result)
      const stored = await api<{ items: FundamentalEvaluation[] }>(`/companies/${isin}/fundamental-evaluations?accounting_basis=${basis}`)
      setHistory(stored.items)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not run evaluation')
    } finally { setBusy(false) }
  }

  const selected = queue?.items.find(item => item.company_isin === isin)
  return <>
    <section className="hero-row"><div><span className="eyebrow gold">AUTOMATED RESEARCH INPUTS</span><h2>Evidence-backed fundamental evaluation</h2><p>Current detections enter evaluation automatically. Provider-reported figures retain their source confidence; missing mandatory evidence requires review.</p></div><button className="button subtle" onClick={() => void refresh()} disabled={busy}>Refresh evaluations</button></section>
    {error && <div className="alert error" role="alert">{error}</div>}
    <section className="metric-grid approval-metrics"><Metric label="Technical candidate companies" value={String(queue?.total_companies ?? '—')} detail="Current active autonomous detections" /><Metric label="Evaluation policy" value={queue?.calculation_policy_version ?? '—'} detail="Versioned and reproducible" /><Metric label="Trading automation" value="Disabled" detail="Research qualification only" /><Metric label="Strong fundamental evaluations" value={String(potential?.strong_evaluation_count ?? '—')} detail={potential ? `${potential.items.length} companies currently meet watchlist freshness checks` : 'Loading stored evaluations'} /></section>
    {potential && <div className="basis-note">Next-session watchlist: {humanLabel(potential.watchlist_status)}{potential.blocked_by.length ? ` · Blockers: ${potential.blocked_by.map(humanLabel).join(', ')}` : ''}</div>}
    <section className="panel"><div className="section-heading"><div><span className="eyebrow">AUTOMATIC EVALUATION</span><h3>Technical candidate companies</h3></div><div className="fundamental-controls"><select aria-label="Technical candidate company" value={isin} onChange={event => setIsin(event.target.value)}><option value="">Select a candidate</option>{queue?.items.map(item => <option key={item.company_isin} value={item.company_isin}>{item.company_name} · {item.company_isin}</option>)}</select><select aria-label="Accounting basis" value={basis} onChange={event => setBasis(event.target.value as 'consolidated' | 'standalone')}><option value="consolidated">Consolidated</option><option value="standalone">Standalone</option></select><button className="button primary" onClick={() => void runEvaluation()} disabled={!isin || busy}>{busy ? 'Evaluating…' : 'Recalculate evaluation'}</button></div></div>
      {selected ? <div className="basis-note">{selected.technical_detection_count} current technical detection(s) · {selected.detections.map(item => `${item.pattern} ${item.state} (${item.as_of})`).join(' · ')}</div> : <p className="empty">No active autonomous technical candidate is currently persisted.</p>}
    </section>
    {potential && <section className="panel blocked-panel"><span className="eyebrow">RESEARCH POLICY</span><h3>Automated research selection · trading disabled</h3><p>Strong fundamentals and current technical evidence are required for the research watchlist. Failed growth checks classify a company as weak; missing mandatory evidence is shown as further review. Thresholds remain unchanged.</p><p>Margins, ownership, pledging, peer growth and competitor comparisons are context; they do not block a completed core assessment unless the applicable sector policy requires the evidence.</p><div className="readiness-row">{potential.blocked_by.map(item => <span className="pill neutral" key={item}>{humanLabel(item)}</span>)}</div></section>}
    {evaluation && <>
      <section className="panel"><div className="section-heading"><div><span className="eyebrow">{evaluation.result.company_name} · {evaluation.accounting_basis}</span><h3>Evaluation result</h3><p>{evaluation.result.research_policy.label} · {evaluation.result.research_policy.version}</p></div><span className="pill neutral">{humanLabel(evaluation.result.research_policy.verdict)}</span></div><div className="metric-grid approval-metrics"><Metric label="Accepted source records" value={String(evaluation.result.data_quality.eligible_source_record_count)} detail={humanLabel(evaluation.result.data_quality.source_confidence)} /><Metric label="Rejected or blocked records" value={String(evaluation.result.data_quality.rejected_record_count)} detail="See quality reasons below" /><Metric label="Trading automation" value="Disabled" detail="Research result only" /><button className="text-button" onClick={() => onReview(isin)}>Open Company Research →</button></div><div className="basis-note">Evaluation {evaluation.evaluation_id} · input snapshot SHA-256 {evaluation.input_snapshot_sha256} · {evaluation.created_at}</div></section>
      <section className="panel"><div className="section-heading"><div><span className="eyebrow">NORMALIZED FINANCIAL STATEMENTS</span><h3>Source-linked reported figures</h3></div><span className="pill neutral">Provider-reported evidence is identified by source</span></div><div className="table-wrap"><table><thead><tr><th>Period</th><th>Statement concept</th><th>Value</th><th>Basis</th><th>Source confidence</th><th>Evidence</th></tr></thead><tbody>{evaluation.result.financial_statements.map(row => <tr key={row.record_id}><td>{row.period_end} · {row.period_type}</td><td>{financialConceptLabel(row.concept)}</td><td>{financialValueLabel(row.value, row.unit)}</td><td>{row.accounting_basis}</td><td>{humanLabel(row.source_confidence)}</td><td className="mono">{row.source_evidence_sha256.slice(0, 16)}</td></tr>)}</tbody></table></div>{!evaluation.result.financial_statements.length && <p className="empty">No source-linked normalized figures passed validation.</p>}</section>
      <section className="panel"><div className="section-heading"><div><span className="eyebrow">V1 HARD CHECKS</span><h3>Fundamental decision evidence</h3></div></div><div className="event-list">{evaluation.result.research_policy.checks.map((check, index) => <article className="event-row" key={`${check.criterion}-${index}`}><div><strong>{humanLabel(check.criterion)} · {humanLabel(check.state)}</strong><small>{check.threshold ? `Rule: ${check.threshold} · ` : ''}{Array.isArray(check.value) ? check.value.join(', ') : check.value ?? check.reason ?? 'Evidence is missing'}</small>{check.reason && <small>{humanLabel(check.reason)}</small>}</div></article>)}</div>{evaluation.result.research_policy.comparative_preferences.map(item => <p className="basis-note" key={item.criterion}><strong>{humanLabel(item.criterion)}:</strong> {item.reason}</p>)}</section>
      <div className="fundamental-branches">{evaluation.result.branches.map(branch => <section className="panel" key={branch.branch}><div className="section-heading"><div><span className="eyebrow">BRANCH {branch.branch}</span><h3>{humanLabel(branch.name)}</h3></div><span className="pill neutral">{humanLabel(branch.status)}</span></div>{branch.classifications?.map(item => <div className="classification-row" key={item.category}><strong>{humanLabel(item.category)}</strong><span>{humanLabel(item.state)}</span><small>{item.explanation}</small></div>)}{branch.metrics.map((metric, index) => <article className="fundamental-metric" key={`${metric.metric}-${index}`}><div><strong>{humanLabel(metric.metric)}</strong><span className="pill neutral">{humanLabel(metric.status)}</span><small>{metric.value === null ? humanLabel(metric.reason ?? 'Not calculated from eligible inputs') : financialValueLabel(metric.value, metric.unit)}</small>{metric.period && <small>{metric.period.start ?? 'Start unavailable'} to {metric.period.end} · {humanLabel(metric.period.type)} · {humanLabel(metric.accounting_basis)}</small>}</div><div className="fundamental-evidence"><code>{metric.formula}</code>{metric.evidence.map(item => <small key={item.record_id}>{sourceLabel(item.source)} · {item.source_concept}: {financialValueLabel(item.value, item.unit)} · {item.source_document_id ?? 'document unavailable'} · SHA-256 {item.source_evidence_sha256.slice(0, 16)}</small>)}</div></article>)}{!branch.metrics.length && <p className="empty">{branch.missing_evidence.length ? `Missing evidence: ${branch.missing_evidence.join(', ')}` : 'No metric calculation is available.'}</p>}</section>)}</div>
      {evaluation.result.data_quality.rejected_record_reasons.length > 0 && <section className="panel"><div className="section-heading"><div><span className="eyebrow">DATA QUALITY</span><h3>Excluded evidence</h3></div></div><div className="event-list">{evaluation.result.data_quality.rejected_record_reasons.map((item, index) => <article className="event-row" key={`${item.reason}-${item.period_end}-${index}`}><div><strong>{item.financial_concept} · {item.period_end}</strong><small>{humanLabel(item.reason)}</small></div></article>)}</div></section>}
    </>}
    <section className="panel"><div className="section-heading"><div><span className="eyebrow">EVALUATION HISTORY</span><h3>Stored calculation snapshots</h3></div></div>{history.length ? <div className="table-wrap"><table><thead><tr><th>Created</th><th>Basis</th><th>Verdict</th><th>Input snapshot</th><th>Evaluation</th></tr></thead><tbody>{history.map(item => <tr key={item.evaluation_id}><td>{item.created_at}</td><td>{item.accounting_basis}</td><td>{item.verdict}</td><td className="mono">{item.input_snapshot_sha256}</td><td className="mono">{item.evaluation_id}</td></tr>)}</tbody></table></div> : <p className="empty">No stored evaluations for the selected company and basis.</p>}</section>
  </>
}

function reviewMetadataHeader(metadata: Record<string, unknown>) {
  const bytes = new TextEncoder().encode(JSON.stringify(metadata))
  return btoa(String.fromCharCode(...bytes))
}

function CorporateActionReviewForm({ item, onReviewed }: {
  item: CorporateActionReviewItem; onReviewed: () => void
}) {
  const [decision, setDecision] = useState<'verify' | 'reject' | 'defer'>('verify')
  const [sourceKind, setSourceKind] = useState<'nse' | 'bse' | 'issuer' | 'other_official'>('issuer')
  const [title, setTitle] = useState('')
  const [reference, setReference] = useState('')
  const [publishedDate, setPublishedDate] = useState('')
  const [reason, setReason] = useState('')
  const [multiplier, setMultiplier] = useState(item.normalized_share_multiplier ?? '')
  const [convention, setConvention] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const ratioRequired = decision === 'verify' && ['bonus', 'split'].includes(item.event_type)
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!file) { setMessage('Attach the official source evidence first.'); return }
    setBusy(true)
    setMessage('')
    try {
      const fallbackType = file.name.toLowerCase().endsWith('.pdf') ? 'application/pdf' : file.name.toLowerCase().endsWith('.html') || file.name.toLowerCase().endsWith('.htm') ? 'text/html' : 'text/plain'
      const mediaType = ['application/pdf', 'text/plain', 'text/html'].includes(file.type) ? file.type : fallbackType
      const metadata = {
        decision, confirmed, source_kind: sourceKind, source_title: title,
        source_reference: reference, published_date: publishedDate || null,
        reason: reason || null, share_multiplier: ratioRequired ? multiplier : null,
        ratio_convention: ratioRequired ? convention : null,
      }
      const saved = await api<{ evidence_sha256: string }>(`/corporate-actions/${item.id}/reviews`, {
        method: 'POST', headers: { 'Content-Type': mediaType, 'X-Review-Metadata': reviewMetadataHeader(metadata) }, body: file,
      })
      setMessage(`Decision recorded with evidence SHA-256 ${saved.evidence_sha256}.`)
      setFile(null)
      setConfirmed(false)
      onReviewed()
    } catch (caught) {
      setMessage(caught instanceof Error ? caught.message : 'Could not save the evidence review')
    } finally { setBusy(false) }
  }
  return <details className="guidance-form">
    <summary>Review and attach official evidence</summary>
    <form onSubmit={event => void submit(event)}>
      <div className="review-form-grid">
        <label>Decision<select value={decision} onChange={event => setDecision(event.target.value as typeof decision)}><option value="verify">Verify event evidence</option><option value="defer">Defer for more evidence</option><option value="reject">Reject this evidence</option></select></label>
        <label>Official source<select value={sourceKind} onChange={event => setSourceKind(event.target.value as typeof sourceKind)}><option value="issuer">Issuer</option><option value="nse">NSE</option><option value="bse">BSE</option><option value="other_official">Other official source</option></select></label>
        <label>Source title<input required maxLength={200} value={title} onChange={event => setTitle(event.target.value)} /></label>
        <label>Source URL or document reference<input required maxLength={500} value={reference} onChange={event => setReference(event.target.value)} /></label>
        <label>Publication date<input type="date" value={publishedDate} onChange={event => setPublishedDate(event.target.value)} /></label>
        {ratioRequired && <label>Verified share multiplier<input required inputMode="decimal" value={multiplier} onChange={event => setMultiplier(event.target.value)} /></label>}
        {ratioRequired && <label>Ratio convention<input required maxLength={120} value={convention} onChange={event => setConvention(event.target.value)} placeholder="e.g. 1 new share for each 1 existing share" /></label>}
        <label className="review-file">Attach PDF, text, or HTML evidence (5 MiB max)<input required type="file" accept=".pdf,.txt,.text,.html,.htm,application/pdf,text/plain,text/html" onChange={event => setFile(event.target.files?.[0] ?? null)} /></label>
        <label className="review-reason">Review reason{decision !== 'verify' ? ' (required)' : ''}<textarea required={decision !== 'verify'} maxLength={1000} value={reason} onChange={event => setReason(event.target.value)} /></label>
      </div>
      <label className="review-confirm"><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />I reviewed the attached official evidence and confirm that it applies to this event.</label>
      {message && <p className="notice" role="status">{message}</p>}
      <button className="button primary" type="submit" disabled={busy || !confirmed}>{busy ? 'Saving review…' : 'Record review'}</button>
      <small className="evidence">Local review only. No provider or exchange site is contacted. Event review does not establish complete corporate-action coverage.</small>
    </form>
  </details>
}

function DataCentre({ runs, health, busy, onRun, onImport, onSelect }: {
  runs: JobRun[] | null; health: SystemHealth | null; busy: boolean; onRun: () => void; onImport: (file?: File) => void
  onSelect: (isin: string) => void
}) {
  const [operations, setOperations] = useState<OperationsSummary | null>(null)
  const [reviewHistory, setReviewHistory] = useState<CorporateActionReviewHistory[]>([])
  const [eligibleUniverse, setEligibleUniverse] = useState<EligibleUniverse | null>(null)
  const [directorySearch, setDirectorySearch] = useState('')
  const [directoryOffset, setDirectoryOffset] = useState(0)
  const [directoryLoading, setDirectoryLoading] = useState(true)
  const [directoryError, setDirectoryError] = useState('')
  const [operationsError, setOperationsError] = useState('')
  const [retryingJobId, setRetryingJobId] = useState('')
  const [retryResult, setRetryResult] = useState('')
  const [reload, setReload] = useState(0)
  useEffect(() => {
    let active = true
    const load = () => Promise.all([
      api<OperationsSummary>('/operations/summary'),
      api<{ items: CorporateActionReviewHistory[] }>('/corporate-action-reviews?limit=50'),
    ]).then(([value, reviews]) => { if (active) { setOperations(value); setReviewHistory(reviews.items); setOperationsError('') } })
      .catch(caught => active && setOperationsError(caught instanceof Error ? caught.message : 'Could not load collection coverage'))
    void load()
    const handler = () => setReload(value => value + 1)
    window.addEventListener('data-refresh', handler)
    return () => { active = false; window.removeEventListener('data-refresh', handler) }
  }, [reload])
  useEffect(() => {
    let active = true
    const timer = window.setTimeout(() => {
      setDirectoryLoading(true)
      const query = new URLSearchParams({ limit: '50', offset: String(directoryOffset), search: directorySearch })
      api<EligibleUniverse>(`/universe/eligible?${query.toString()}`)
        .then(value => { if (active) { setEligibleUniverse(value); setDirectoryError('') } })
        .catch(caught => active && setDirectoryError(caught instanceof Error ? caught.message : 'Could not load the eligible universe'))
        .finally(() => active && setDirectoryLoading(false))
    }, 150)
    return () => { active = false; window.clearTimeout(timer) }
  }, [directoryOffset, directorySearch, reload])
  const queueRetry = async (job: OperationsSummary['recent_jobs'][number]) => {
    if (!window.confirm(`Queue a retry for ${job.company_name} / ${job.operation}? Only a classified, due failure within the existing attempt limit can be requeued. The worker may issue another provider request.`)) return
    setRetryingJobId(job.id)
    setRetryResult('')
    try {
      const result = await api<{ job_id: string; status: string; retry: OperationsSummary['recent_jobs'][number]['retry'] }>(`/jobs/${encodeURIComponent(job.id)}/retry`, { method: 'POST' })
      setRetryResult(result.status === 'queued' ? 'Retry queued; the worker will apply the existing source limits.' : `Retry not queued: ${humanLabel(result.retry.reason)}${result.retry.retry_after_seconds > 0 ? ` (${Math.ceil(result.retry.retry_after_seconds)} seconds remain)` : ''}.`)
    } catch (error) {
      setRetryResult(error instanceof Error ? error.message : 'Retry request failed')
    } finally {
      setRetryingJobId('')
      setReload(value => value + 1)
    }
  }
  const last = runs?.[0]
  const worker = health?.services.collection_worker
  const storage = health?.services.storage_capacity
  const services: Array<[string, string, string]> = [
    ['FastAPI', health?.services.fastapi.status ?? 'unverified', health ? `Observed ${health.observed_at}` : 'Health API has not responded'],
    ['PostgreSQL query', health?.services.postgresql.status ?? 'unverified', health?.services.postgresql.query ?? health?.services.postgresql.error_class ?? 'Not checked'],
    ['Upstox configuration', health?.services.upstox_configuration.status ?? 'unverified', 'Credential value is never returned'],
    ['Upstox authenticated request', health?.services.upstox_authenticated_request.status ?? 'unverified', health?.services.upstox_authenticated_request.reason ?? 'Not checked'],
    ['Collection worker', worker?.status ?? 'unverified', worker ? `${worker.active_process_count ?? 0} active · ${worker.current_operation ?? worker.last_completed_operation ?? 'idle'}` : 'No persisted heartbeat observed'],
    ['NSE market-cap report', health?.services.nse_market_cap_report.status ?? 'unverified', health?.services.nse_market_cap_report.report_date ?? 'No imported report'],
    ['Latest raw candle', health?.services.latest_raw_candle_date ? 'available' : 'unavailable', health?.services.latest_raw_candle_date ?? 'No stored daily candle'],
    ['Storage free', storage ? 'measured' : 'unavailable', storage ? `${(storage.free_bytes / 1_073_741_824).toFixed(2)} GiB of ${(storage.total_bytes / 1_073_741_824).toFixed(2)} GiB` : 'Not measured'],
  ]
  return <>
    <section className="hero-row">
      <div><span className="eyebrow gold">PIPELINE CONTROL</span><h2>Stored market data and collection status</h2><p>Review persisted company coverage, import an authorized NSE report, or queue the daily collection run.</p></div>
      <button className="button primary" onClick={onRun} disabled={busy}>▶ &nbsp; Run collection now</button>
    </section>
    <section className="metric-grid">
      <Metric label="Cap eligible companies" value={eligibleUniverse ? String(eligibleUniverse.eligible_company_count) : '—'} detail="Strictly > ₹5,000 Cr and < ₹1,00,000 Cr" />
      <Metric label="Registered and mapped" value={eligibleUniverse ? String(eligibleUniverse.registered_mapped_company_count) : '—'} detail="Verified listed EQ ISIN and Upstox key" />
      <Metric label="Unresolved listed EQ identities" value={eligibleUniverse ? String(eligibleUniverse.unresolved_identity_count) : '—'} detail={eligibleUniverse ? `${eligibleUniverse.eligible_unresolved_identity_count} within eligible range · ${eligibleUniverse.source_report_date ?? 'report unavailable'}` : 'Loading eligible universe...'} />
      <Metric label="Latest daily run" value={runs === null ? 'Loading...' : last?.status ?? 'No run'} detail={runs === null ? 'Loading collection runs...' : last ? `${last.session_date}${last.error_code ? ` · ${last.error_code}` : ''}` : 'No persisted collection run'} />
    </section>
    {operationsError && <div className="alert error" role="alert">{operationsError}</div>}
    <section className="panel"><div className="section-heading"><div><span className="eyebrow">SERVICE HEALTH</span><h3>Observed services and source evidence</h3></div><span className="muted-label">{health ? `Checked ${health.observed_at}` : 'Health unavailable'}</span></div><div className="event-list">{services.map(([label, status, detail]) => <article className="event-row" key={label}><div><strong>{label}</strong><small>{detail}</small></div><span className={`pill ${['connected', 'configured', 'available', 'measured', 'idle'].includes(status) ? 'good' : 'neutral'}`}>{status}</span></article>)}</div><small className="evidence">An API response does not establish provider authentication or market-data freshness. Upstox is not contacted by this health check.</small></section>
    <section className="panel import-panel">
      <div><span className="eyebrow">NSE REPORT ARCHIVE</span><h3>Import an authorized PR report</h3><p>Use a ZIP named PRddMMyy.zip, for example PR231126.zip. The report date is read from the filename. Automatic NSE downloading is disabled.</p></div>
      <label className="button outline file-button">Choose ZIP<input type="file" accept=".zip,application/zip" disabled={busy} onChange={event => { void onImport(event.target.files?.[0]); event.currentTarget.value = '' }} /></label>
    </section>
    <section className="panel">
      <div className="section-heading"><div><span className="eyebrow">ELIGIBLE COMPANY UNIVERSE</span><h3>Listed NSE equities in the capitalization range</h3><p>Eligibility is based on the imported report. Historical data availability and technical screening readiness are separate checks.</p></div><span className="muted-label">{eligibleUniverse?.market_cap_coverage_count ?? '—'} listed EQ market-cap records · source {eligibleUniverse?.source_report_date ?? 'unavailable'}</span></div>
      <div className="universe-controls"><label>Search company, NSE symbol or ISIN<input aria-label="Search eligible companies" type="search" value={directorySearch} onChange={event => { setDirectorySearch(event.target.value); setDirectoryOffset(0) }} placeholder="e.g. INFY or company name" /></label><span>{directoryLoading ? 'Loading…' : eligibleUniverse ? `${eligibleUniverse.total} result(s)` : 'Unavailable'}</span></div>
      {directoryError && <div className="alert error" role="alert">{directoryError}</div>}
      <div className="table-wrap"><table><thead><tr><th>Company</th><th>Sector</th><th>Market cap</th><th>Historical data</th><th>Screening readiness</th><th /></tr></thead><tbody>
        {eligibleUniverse?.items.map(item => <tr key={item.company_isin}><td className="company-cell">{item.company_name}<small>{item.symbol} · {item.company_isin}</small></td><td>{item.sector ?? 'Unavailable'}</td><td>{moneyCrore(item.market_cap_inr)}<small>{item.market_cap_report_date} report · last trade {item.market_cap_last_trade_date ?? 'Unavailable'}</small></td><td><span className={`pill ${item.raw_candle_count ? 'good' : 'neutral'}`}>{item.historical_data_status === 'available' ? `${item.raw_candle_count.toLocaleString()} candles` : 'Not collected'}</span><small>{item.latest_candle_date ?? 'No stored daily candle'}</small></td><td><span className={`pill ${item.technical_screening_ready ? 'good' : 'neutral'}`}>{humanLabel(item.screening_readiness)}</span></td><td><button className="text-button" onClick={() => onSelect(item.company_isin)}>Research →</button></td></tr>)}
        {!directoryLoading && !directoryError && eligibleUniverse && !eligibleUniverse.items.length && <tr><td colSpan={6} className="empty">No eligible company records match this search.</td></tr>}
      </tbody></table></div>
      <div className="pagination"><button className="button subtle" disabled={directoryOffset === 0 || directoryLoading} onClick={() => setDirectoryOffset(Math.max(0, directoryOffset - 50))}>Previous</button><span>{eligibleUniverse ? `Rows ${eligibleUniverse.total ? directoryOffset + 1 : 0}–${Math.min(directoryOffset + eligibleUniverse.items.length, eligibleUniverse.total)} of ${eligibleUniverse.total}` : directoryLoading ? 'Loading…' : 'Unavailable'}</span><button className="button subtle" disabled={directoryLoading || !eligibleUniverse || directoryOffset + eligibleUniverse.items.length >= eligibleUniverse.total} onClick={() => setDirectoryOffset(directoryOffset + 50)}>Next</button></div>
    </section>
    <section className="data-grid">
      <div className="panel"><div className="section-heading"><div><span className="eyebrow">DATASET READINESS</span><h3>Coverage by family and state</h3></div><span className="muted-label">Observed {operations?.observed_at ?? 'unavailable'}</span></div><div className="table-wrap"><table><thead><tr><th>Dataset family</th><th>State</th><th>Companies</th></tr></thead><tbody>{operations?.readiness_counts.map(item => <tr key={`${item.dataset_family}-${item.state}`}><td>{item.dataset_family}</td><td>{item.state}</td><td>{item.count}</td></tr>)}{operations && !operations.readiness_counts.length && <tr><td colSpan={3} className="empty">No readiness snapshots stored.</td></tr>}</tbody></table></div></div>
      <div className="panel"><div className="section-heading"><div><span className="eyebrow">EXCHANGE REPORTS</span><h3>Imported report history</h3></div></div><div className="event-list">{operations?.report_imports.map(item => <article className="event-row" key={item.archive_sha256}><div><strong>{item.filename} · {item.report_date}</strong><small>{item.status} · {item.issue_count} import issue(s) · {item.imported_at}</small><small>Market-cap rows {item.family_counts.market_cap?.security_rows ?? 0} · listed EQ rows {item.family_counts.market_cap?.listed_eq_rows ?? 0} · daily-price rows {item.family_counts.daily_price?.security_rows ?? 0} · corporate-action rows {item.family_counts.corporate_action?.security_rows ?? 0} · archive {item.archive_sha256.slice(0, 16)}</small></div></article>)}{operations && !operations.report_imports.length && <p className="empty">No imported report history.</p>}</div></div>
    </section>
    <section className="panel"><div className="section-heading"><div><span className="eyebrow">COLLECTION JOBS</span><h3>Recent attempts and failures</h3></div><span className="muted-label">Manual retry only queues a due, classified failure; the worker applies source limits</span></div>{retryResult && <p className="notice" role="status">{retryResult}</p>}<div className="table-wrap"><table><thead><tr><th>Company</th><th>Operation / source</th><th>Status</th><th>Attempts</th><th>Last update</th><th>Error</th></tr></thead><tbody>{operations?.recent_jobs.map(job => <tr key={job.id}><td>{job.company_name}<small>{job.company_isin}</small></td><td>{job.operation}<small>{job.source}</small></td><td>{job.status}{job.status === 'failed' && (job.retry.eligible ? <button className="text-button" disabled={retryingJobId === job.id} onClick={() => void queueRetry(job)}>{retryingJobId === job.id ? 'Queuing…' : 'Queue retry'}</button> : <small>{job.retry.reason === 'retry_delay' || job.retry.reason === 'source_circuit_open' || job.retry.reason === 'source_busy' ? `Retry waits ${Math.ceil(job.retry.retry_after_seconds)}s` : `Retry unavailable: ${humanLabel(job.retry.reason)}`}</small>)}</td><td>{job.attempts}</td><td>{job.updated_at}</td><td>{job.error_code ?? '—'}</td></tr>)}{operations && !operations.recent_jobs.length && <tr><td colSpan={6} className="empty">No collection jobs stored.</td></tr>}</tbody></table></div></section>
    <section className="panel"><div className="section-heading"><div><span className="eyebrow">CORPORATE-ACTION REVIEW</span><h3>Unverified material events</h3></div><span className="pill neutral">Manual evidence review</span></div><div className="event-list">{operations?.corporate_actions_for_review.map(item => <article className="event-row review-event" key={item.id}><div><strong>{item.company_name} · {item.event_type}</strong><small>{item.company_isin} · ex-date {item.ex_date ?? 'unavailable'} · {item.source}</small><small>Provider evidence SHA-256 {item.evidence_sha256} · current state {item.verification_state}</small><CorporateActionReviewForm item={item} onReviewed={() => setReload(value => value + 1)} /></div><button className="text-button" onClick={() => onSelect(item.company_isin)}>Research</button></article>)}{operations && !operations.corporate_actions_for_review.length && <p className="empty">No material events currently need review. An empty queue does not establish complete event coverage.</p>}</div></section>
    <section className="panel"><div className="section-heading"><div><span className="eyebrow">CORPORATE-ACTION HISTORY</span><h3>Local review decisions</h3></div></div><div className="event-list">{reviewHistory.map(item => <article className="event-row" key={item.id}><div><strong>{item.company_name} · {item.event_type} · {item.decision}</strong><small>{item.company_isin} · {item.source_title} · {item.source_kind} · {item.published_date ?? 'publication date unavailable'}</small><small>{item.source_reference.startsWith('https://') ? <a href={item.source_reference} target="_blank" rel="noreferrer">{item.source_reference}</a> : item.source_reference}</small><small>{item.actor_id} · {item.created_at} · evidence SHA-256 {item.evidence_sha256}</small>{item.reason && <small>Reason: {item.reason}</small>}</div></article>)}{operations && !reviewHistory.length && <p className="empty">No local corporate-action review decisions stored.</p>}</div></section>
    <section className="panel"><div className="section-heading"><div><span className="eyebrow">SESSION CHECKPOINTS</span><h3>Daily collection runs</h3></div></div>
      {runs === null ? <p className="empty">Loading daily runs...</p> : runs.length ? runs.map(run => <div className="run-row" key={run.run_id}><div><strong>{run.session_date}</strong><small>{run.run_id}</small></div><span className={`pill ${run.status === 'completed' ? 'good' : 'neutral'}`}>{run.status}</span><span className="run-error">{run.error_code ?? '—'}</span></div>) : <p className="empty">No daily runs have been stored yet.</p>}
    </section>
  </>
}

type StatementRow = Pick<FundamentalEvaluation['result']['financial_statements'][number],
  'record_id' | 'concept' | 'value' | 'unit' | 'period_end' | 'period_type' | 'accounting_basis' | 'source' | 'source_reference'>

function FinancialTables({ records, basis }: { records: StatementRow[]; basis: string }) {
  const earnings = ['revenue_from_operations', 'total_expenses', 'operating_profit', 'other_income', 'finance_costs',
    'depreciation_and_amortization', 'profit_before_tax', 'total_tax_expense', 'profit_attributable_to_parent',
    'net_profit', 'eps_basic', 'eps_diluted']
  const groups = [
    { title: 'Quarterly results', concepts: earnings, period: 'quarterly', limit: 8 },
    { title: 'Annual profit and loss', concepts: earnings, period: 'annual', limit: 5 },
    { title: 'Balance sheet', concepts: ['total_assets', 'current_assets', 'current_liabilities', 'total_liabilities',
      'total_debt', 'cash_and_cash_equivalents', 'shareholders_equity'], period: 'point_in_time', limit: 5 },
    { title: 'Annual cash flow', concepts: ['operating_cash_flow', 'investing_cash_flow', 'financing_cash_flow',
      'capital_expenditure', 'free_cash_flow'], period: 'annual', limit: 5 },
  ]
  return <>{groups.map(group => {
    const rows = records.filter(row => (row.period_type === group.period ||
      (group.period === 'point_in_time' && row.period_type === 'annual')) && group.concepts.includes(row.concept)
      && row.accounting_basis === basis)
    const periods = [...new Set(rows.map(row => row.period_end))].sort().reverse().slice(0, group.limit).reverse()
    return <section key={group.title}><h3>{group.title}</h3><small>{humanLabel(basis)} · Period ending</small>
      {periods.length ? <div className="table-wrap"><table><thead><tr><th>Measure</th>{periods.map(period =>
        <th key={period}>{period}</th>)}</tr></thead><tbody>{group.concepts.map(concept => <tr key={concept}>
          <th scope="row">{financialConceptLabel(concept)}</th>{periods.map(period => {
            const matches = rows.filter(row => row.concept === concept && row.period_end === period)
            const distinct = new Set(matches.map(row => row.value + ' ' + row.unit))
            return <td key={period}>{distinct.size === 1 ? <details><summary>{financialValueLabel(matches[0].value, matches[0].unit)}</summary>
              {matches.map(row => <small key={row.record_id}>{sourceLabel(row.source)} · {row.source_reference}</small>)}</details>
              : distinct.size ? 'Conflicting values' : 'Unavailable'}</td>
          })}</tr>)}</tbody></table></div> : <p>No accepted observations for this statement.</p>}</section>
  })}</>
}

async function companyFinancials(isin: string, signal: AbortSignal) {
  const items: Financial[] = []
  let total = 0
  do {
    const page = await api<ApiPage<Financial>>(`/companies/${isin}/financial-records?limit=500&offset=${items.length}`, { signal })
    total = page.total
    items.push(...page.items)
    if (!page.items.length) break
  } while (items.length < total)
  return items
}

function CompanyResearch({ isin, companies, onSelect }: { isin: string; companies: Candidate[]; onSelect: (isin: string) => void }) {
  const [researchTab, setResearchTab] = useState<'overview' | 'technical' | 'financials' | 'ownership' | 'documents' | 'announcements'>('overview')
  const [researchReload, setResearchReload] = useState(0)
  const [company, setCompany] = useState<CompanyData | null>(null)
  const [seriesType, setSeriesType] = useState<'research' | 'raw' | 'adjusted'>('research')
  const [series, setSeries] = useState<CandleSeries[]>([])
  const [seriesId, setSeriesId] = useState('')
  const [candles, setCandles] = useState<Candle[]>([])
  const [financials, setFinancials] = useState<Financial[]>([])
  const [companyEvaluation, setCompanyEvaluation] = useState<FundamentalEvaluation | null>(null)
  const [holdings, setHoldings] = useState<ShareholdingPage | null>(null)
  const [actions, setActions] = useState<ApiPage<Record<string, unknown>> | null>(null)
  const [nsePrices, setNsePrices] = useState<ApiPage<NseReportRow> | null>(null)
  const [nseActions, setNseActions] = useState<ApiPage<NseReportRow> | null>(null)
  const [detections, setDetections] = useState<ApiPage<Record<string, unknown>> | null>(null)
  const [error, setError] = useState('')
  const [researchLoading, setResearchLoading] = useState(true)

  useEffect(() => { const handler = () => setResearchReload(value => value + 1); window.addEventListener('research-refresh', handler); return () => window.removeEventListener('research-refresh', handler) }, [])

  useEffect(() => {
    if (!isin) return
    let active = true
    const controller = new AbortController()
    setResearchLoading(true)
    setError(''); setCompany(null); setFinancials([]); setCompanyEvaluation(null); setHoldings(null); setActions(null); setDetections(null)
    setNsePrices(null); setNseActions(null); setSeries([]); setSeriesId(''); setCandles([])
    Promise.all([
      api<CompanyData>(`/companies/${isin}`),
      companyFinancials(isin, controller.signal),
      api<ShareholdingPage>(`/companies/${isin}/shareholdings?limit=100`),
      api<ApiPage<Record<string, unknown>>>(`/companies/${isin}/corporate-actions?limit=100`),
      api<ApiPage<NseReportRow>>(`/companies/${isin}/nse-report-rows?family=daily_price&limit=100`),
      api<ApiPage<NseReportRow>>(`/companies/${isin}/nse-report-rows?family=corporate_action&limit=100`),
      api<ApiPage<Record<string, unknown>>>(`/companies/${isin}/technical-detections?limit=100`),
      api<{ items: FundamentalEvaluation[] }>(`/companies/${isin}/fundamental-evaluations?limit=1`),
    ]).then(([data, finance, ownership, corpActions, reportPrices, reportActions, patterns, evaluations]) => {
      if (!active) return
      setCompany(data); setFinancials(finance); setHoldings(ownership); setActions(corpActions); setDetections(patterns)
      setNsePrices(reportPrices); setNseActions(reportActions); setCompanyEvaluation(evaluations.items[0] ?? null)
      setBasis(finance.some(row => row.accounting_basis === 'consolidated') ? 'consolidated' :
        finance.some(row => row.accounting_basis === 'standalone') ? 'standalone' : 'consolidated')
    }).catch(caught => active && setError(caught instanceof Error ? caught.message : 'Could not load company research data'))
      .finally(() => active && setResearchLoading(false))
    return () => { active = false; controller.abort() }
  }, [isin, researchReload])

  useEffect(() => {
    if (!isin) return
    let active = true
    setSeries([]); setSeriesId(''); setCandles([])
    if (seriesType === 'research') return
    api<{ items: CandleSeries[] }>(`/companies/${isin}/market-data/candle-series?series_type=${seriesType}`)
      .then(result => {
        if (!active) return
        setSeries(result.items)
        if (result.items.length) setSeriesId(result.items[0].series_id)
      }).catch(caught => active && setError(caught instanceof Error ? caught.message : 'Could not load candle series'))
    return () => { active = false }
  }, [isin, seriesType, researchReload])

  const activeSeries = useMemo(() => series.find(item => item.series_id === seriesId), [series, seriesId])
  useEffect(() => {
    if (!isin || !activeSeries) { setCandles([]); return }
    let active = true
    const offset = Math.max(0, activeSeries.count - 130)
    api<ApiPage<Candle>>(`/companies/${isin}/market-data/candles?series_id=${activeSeries.series_id}&limit=130&offset=${offset}`)
      .then(result => active && setCandles(result.items))
      .catch(caught => active && setError(caught instanceof Error ? caught.message : 'Could not load candles'))
    return () => { active = false }
  }, [isin, activeSeries])

  const latestResearch = detections?.items.filter(row =>
    (row.evidence as any)?.autonomous_research?.policy_version && Number((row.evidence as any)?.input_bars) > 0)
  const researchDay = latestResearch?.[0]?.as_of
  const researchDetection = latestResearch?.find(row => row.as_of === researchDay &&
    (row.evidence as any)?.geometry && !['FAILED', 'NO_PATTERN'].includes(String(row.state))) ?? latestResearch?.[0]
  const name = company?.legal_name ?? companies.find(item => item.company_isin === isin)?.legal_name ?? 'Select a company'
  const cap = moneyCrore(company?.market_cap_inr ?? companies.find(item => item.company_isin === isin)?.market_cap_inr ?? null)
  const policyChecks = companyEvaluation?.result.research_policy.checks ?? []
  const [basis, setBasis] = useState('consolidated')
  const statements: StatementRow[] = financials.flatMap(row =>
    row.canonical_value != null && row.canonical_unit && ['normalized', 'provider_reported_unverified'].includes(row.validation_state)
      ? [{ record_id: row.id, concept: row.financial_concept, value: row.canonical_value, unit: row.canonical_unit,
           period_end: row.period_end, period_type: row.period_type, accounting_basis: row.accounting_basis,
           source: row.source, source_reference: row.source_ref || row.source_evidence_sha256 }] : [])
  const ownership = holdings?.items ?? []
  const periods = [...new Set(ownership.map(row => row.period))].sort((a,b) => Date.parse(a) - Date.parse(b))
  const categories = [...new Set(ownership.map(row => row.category))]
  const orderedFinancials = useMemo(() => [...financials].sort((a, b) =>
    b.period_end.localeCompare(a.period_end) || a.financial_concept.localeCompare(b.financial_concept)), [financials])
  return <>
    <section className="hero-row research-hero"><div><span className="eyebrow gold">COMPANY DATA</span><h2>{name}</h2><p className="mono">{isin || 'Choose an ISIN to view persisted research data'}</p></div><select aria-label="Select company" value={isin} onChange={e => onSelect(e.target.value)}><option value="">Select company</option>{companies.map(item => <option key={item.company_isin} value={item.company_isin}>{item.legal_name} · {item.company_isin}</option>)}</select></section>
    {error && <div className="alert error" role="alert">{error}</div>}
    {isin && <section className="panel"><div className="section-heading"><div><span className="eyebrow">FUNDAMENTAL SUMMARY</span><h3>{companyEvaluation ? humanLabel(companyEvaluation.result.research_policy.verdict) : researchLoading ? 'Loading saved assessment…' : 'Not evaluated'}</h3></div><span className="pill neutral">{companyEvaluation?.accounting_basis ?? 'Consolidated'}</span></div>{companyEvaluation ? <><p>{companyEvaluation.result.research_policy.label} · {companyEvaluation.created_at}</p><div className="readiness-row"><span className="pill good">Passed {policyChecks.filter(item => item.state === 'met').length}</span><span className="pill neutral">Failed {policyChecks.filter(item => item.state === 'failed').length}</span><span className="pill neutral">Further review {policyChecks.filter(item => item.state === 'review_required').length}</span><span className="pill neutral">Eligible financial records {companyEvaluation.result.data_quality.eligible_source_record_count}</span></div>{policyChecks.map(item => <small className="basis-note" key={item.criterion}>{humanLabel(item.criterion)} ? {humanLabel(item.state)} ? Value {item.value == null ? 'Unavailable' : Array.isArray(item.value) ? item.value.length ? item.value.join(', ') : 'Unavailable' : item.value}{item.threshold ? ` ? Threshold ${item.threshold}` : ''}{item.reason ? ` ? ${humanLabel(item.reason)}` : ''}</small>)}</> : <p className="empty">No persisted fundamental verdict is available for this company. Missing values remain unavailable.</p>}</section>}
    {!isin ? <div className="panel empty">Select a company from the Data Centre to begin.</div> : <>
      <nav className="research-tabs" aria-label="Company research sections">{(['overview', 'technical', 'financials', 'ownership', 'documents', 'announcements'] as const).map(tab => <button key={tab} className={researchTab === tab ? 'research-tab active' : 'research-tab'} aria-pressed={researchTab === tab} onClick={() => setResearchTab(tab)}>{tab === 'technical' ? 'Technical Setup' : tab === 'documents' ? 'Documents & Calls' : tab[0].toUpperCase() + tab.slice(1)}</button>)}</nav>
      {researchTab === 'overview' && <section className="metric-grid research-metrics">
        <Metric label="Daily close-to-close change" value={company?.daily_change_percent == null ? "Unavailable" : Number(company.daily_change_percent).toFixed(2) + "%"} detail={company?.change_session ?? "Session unavailable"} />
        <Metric label="Market capitalization" value={cap} detail={`${company?.market_cap_source ?? 'Source unavailable'}${company?.market_cap_report_date ? ` · ${company.market_cap_report_date}` : ''}`} />
        <Metric label="Universe status" value={company ? company.eligible ? 'Eligible' : 'Not eligible' : researchLoading ? 'Loading...' : 'Unavailable'} detail={company?.eligibility_reasons?.join(', ') || (company ? 'No rejection reasons reported' : 'Company data not loaded')} />
        <Metric label="Sector" value={company?.profile?.sector ?? 'Unavailable'} detail={company?.profile?.source ? `Source: ${company.profile.source}` : 'No stored profile'} />
        <Metric label="Readiness coverage" value={company ? String(company.readiness.length) : researchLoading ? 'Loading...' : 'Unavailable'} detail={company?.readiness.map(row => `${readinessLabel(row.dataset_family)}: ${humanLabel(row.state)}`).join(' · ') || (company ? 'No readiness records' : 'Company data not loaded')} />
      </section>}
      {researchTab === 'overview' && company?.profile?.description && <section className="panel profile-panel"><span className="eyebrow">STORED COMPANY PROFILE</span><p>{company.profile.description}</p><small>Source evidence: {company.profile.source_evidence_sha256 ?? 'not recorded'}</small></section>}
      {researchTab === 'technical' && <section className="panel chart-panel"><div className="section-heading"><div><span className="eyebrow">DAILY OHLCV</span><h3>Historical candles</h3></div><div className="chart-controls"><select value={seriesType} onChange={e => setSeriesType(e.target.value as 'research' | 'raw' | 'adjusted')}><option value="research">Detector input</option><option value="raw">Provider series</option><option value="adjusted">Policy-adjusted series</option></select>{series.length > 1 && <select value={seriesId} onChange={e => setSeriesId(e.target.value)}>{series.map(item => <option key={item.series_id} value={item.series_id}>{item.source} · {item.policy_version ?? item.from_date}</option>)}</select>}</div></div>
        {seriesType === 'research' ? researchDetection ? <DetectionChartEvidence detection={{
          identity_sha256: String(researchDetection.identity_sha256), company_isin: isin, company_name: name,
          pattern: researchDetection.pattern as 'VCP' | 'BULL_FLAG', variant: researchDetection.variant as string | null,
          as_of: String(researchDetection.as_of), rulebook_version: String(researchDetection.rulebook_version),
          input_series_sha256: String(researchDetection.input_series_sha256),
        }} /> : <p>{researchLoading ? 'Loading detector history…' : 'No detector input is recorded for this company.'}</p> : <>
        <div className="basis-note">{activeSeries ? `${activeSeries.source} · ${activeSeries.series_type === 'raw' ? 'provider price basis unverified' : `adjustment policy ${activeSeries.policy_version}`} · ${activeSeries.from_date} to ${activeSeries.to_date}` : 'No stored candle series.'}</div>
        {activeSeries?.verification_states && <div className="basis-note">Series verification: {activeSeries.verification_states.join(', ')}</div>}
        {candles.length ? <CandlestickChart candles={candles} /> : <div className="empty chart-empty">No candles in the selected persisted series.</div>}</>}
        <div className="readiness-row">{company?.readiness.map(row => <div key={row.dataset_family} className="readiness-item"><span className={`dot ${row.state === 'ready' ? '' : 'muted'}`} /><strong>{readinessLabel(row.dataset_family)}</strong><span>{humanLabel(row.state)}</span>{row.failure_reasons?.length > 0 && <small>{row.failure_reasons.map(reason => humanLabel(reason)).join(', ')}</small>}</div>)}</div>
      </section>}
      <div className="data-grid">
        <section className="panel" hidden={researchTab !== 'financials'}><div className="section-heading"><div><span className="eyebrow">QUARTERLY & ANNUAL RESULTS · BALANCE SHEET · CASH FLOW</span><h3>Financial statements and EPS</h3></div></div><label>Reporting basis <select value={basis} onChange={e => setBasis(e.target.value)}><option value="consolidated">Consolidated</option><option value="standalone">Standalone</option></select></label><FinancialTables basis={basis} records={statements.length ? statements : companyEvaluation?.result.financial_statements ?? []} /><details><summary>Source records</summary><div className="table-wrap"><table><thead><tr><th>Period</th><th>Financial measure</th><th>Basis</th><th>Value</th><th>Source</th></tr></thead><tbody>{orderedFinancials.map((row, i) => <tr key={`${row.financial_concept}-${row.period_end}-${i}`}><td>{row.period_end}<small>{humanLabel(row.period_type)}</small></td><td><strong>{financialConceptLabel(row.financial_concept)}</strong></td><td>{row.accounting_basis}</td><td>{financialValueLabel(row.canonical_value ?? row.original_value, row.canonical_unit ?? row.original_unit)}<small>{humanLabel(row.validation_state)}</small></td><td>{sourceLabel(row.source)}<small>{row.source_document_id ?? row.source_evidence_sha256.slice(0, 12)}</small></td></tr>)}{researchLoading ? <tr><td colSpan={5} className="empty">Loading financial records...</td></tr> : !error && !financials.length && <tr><td colSpan={5} className="empty">No financial statement records are stored.</td></tr>}</tbody></table></div></details></section>
        <section className="panel" hidden={researchTab !== 'ownership'}><div className="section-heading"><div><span className="eyebrow">OWNERSHIP</span><h3>Shareholding</h3></div></div><div className="table-wrap"><table><thead><tr><th>Category</th>{periods.map(period => <th key={period}>{period}</th>)}</tr></thead><tbody>{categories.map(category => <tr key={category}><th scope="row">{humanLabel(category)}</th>{periods.map(period => {
          const values = [...new Set(ownership.filter(row => row.category === category && row.period === period).map(row => row.value))]
          return <td key={period}>{values.length === 1 ? `${values[0]}%` : values.length ? 'Conflicting values' : 'Unavailable'}</td>
        })}</tr>)}{!ownership.length && <tr><td className="empty">{researchLoading ? 'Loading shareholding records…' : 'No stored shareholding values.'}</td></tr>}</tbody></table></div><small className="evidence">Validation: {holdings?.validation_status ?? 'unavailable'}{holdings?.validation_issues?.length ? ` | ${holdings.validation_issues.join(', ')}` : ''}{holdings?.source_evidence_sha256 ? ` | Evidence SHA-256: ${holdings.source_evidence_sha256}` : ''}</small></section>
        <section className="panel" hidden={researchTab !== 'announcements'}><div className="section-heading"><div><span className="eyebrow">CORPORATE ACTIONS</span><h3>Event evidence</h3></div></div><div className="event-list">{actions?.items.map((row, i) => <article className="event-row" key={`${row.event_fingerprint}-${i}`}><div><strong>{String(row.event_type)}</strong><small>{String(row.ex_date ?? 'Date unavailable')} · {String(row.source)}</small><small>Evidence {String(row.evidence_sha256).slice(0, 16)}</small></div><span className="pill neutral">{String(row.verification_state)}</span></article>)}{researchLoading ? <p className="empty">Loading corporate-action events...</p> : !error && !actions?.items.length && <p className="empty">No corporate-action events stored.</p>}</div></section>
        <section className="panel" hidden={researchTab !== 'documents'}><div className="section-heading"><div><span className="eyebrow">NSE DAILY REPORT</span><h3>Exchange price evidence</h3></div></div><div className="table-wrap"><table><thead><tr><th>Report date</th><th>OHLC</th><th>Volume</th><th>Symbol mapping</th></tr></thead><tbody>{nsePrices?.items.map((row, i) => <tr key={`${row.row_sha256}-${i}`}><td>{row.report_date}</td><td>{row.row_payload.OPEN_PRICE} / {row.row_payload.HIGH_PRICE} / {row.row_payload.LOW_PRICE} / {row.row_payload.CLOSE_PRICE}</td><td>{row.row_payload.NET_TRDQTY}</td><td>{row.symbol} · {row.series} · {row.mapping_status}<small>{row.archive_sha256.slice(0, 16)}</small></td></tr>)}{researchLoading ? <tr><td colSpan={4} className="empty">Loading exchange price evidence...</td></tr> : !error && !nsePrices?.items.length && <tr><td colSpan={4} className="empty">No mapped NSE daily-price report rows.</td></tr>}</tbody></table></div></section>
        <section className="panel" hidden={researchTab !== 'announcements'}><div className="section-heading"><div><span className="eyebrow">NSE ACTION SCHEDULE</span><h3>Exchange report evidence</h3></div><span className="pill neutral">Schedule only</span></div><div className="event-list">{nseActions?.items.map((row, i) => <article className="event-row" key={`${row.row_sha256}-${i}`}><div><strong>{row.row_payload.PURPOSE ?? 'Action purpose unavailable'}</strong><small>{row.report_date} · ex-date {row.row_payload.EX_DT ?? 'unavailable'} · {row.mapping_status}</small><small>Archive SHA-256 {row.archive_sha256}</small></div></article>)}{researchLoading ? <p className="empty">Loading exchange action schedule...</p> : !error && !nseActions?.items.length && <p className="empty">No mapped NSE corporate-action schedule rows.</p>}</div><small className="evidence">Imported schedule rows are evidence only; they do not independently verify or adjust an event.</small></section>
        <section className="panel" hidden={researchTab !== 'technical'}><div className="section-heading"><div><span className="eyebrow">STORED TECHNICAL EVIDENCE</span><h3>Pattern detections</h3></div><span className="pill neutral">Research only</span></div><div className="event-list">{detections?.items.map((row, i) => <article className="event-row" key={`${row.identity_sha256}-${i}`}><div><strong>{String(row.pattern) === 'BULL_FLAG' ? 'Bull Flag' : String(row.pattern)} · {String(row.pattern) === 'VCP' ? variantLabel(String(row.variant ?? '')) : String(row.variant ?? 'pattern')}</strong><small>{String(row.as_of)} · {screeningStateLabel(String(row.state))}</small><small>Technical rulebook {String(row.rulebook_version)} · trading disabled</small></div></article>)}{researchLoading ? <p className="empty">Loading stored pattern results...</p> : !error && !detections?.items.length && <p className="empty">No stored pattern results. Blocked companies remain visible in Screener.</p>}</div></section>
      </div>
      {researchTab === 'documents' && <GuidanceWorkspace isin={isin} />}
    </>}
  </>
}

function GuidanceWorkspace({ isin }: { isin: string }) {
  const [documents, setDocuments] = useState<CompanyDocument[]>([])
  const [claims, setClaims] = useState<GuidanceClaim[]>([])
  const [indicator, setIndicator] = useState<Record<string, number | string | null> | null>(null)
  const [documentId, setDocumentId] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  async function refresh() {
    setError('')
    try {
      const [docs, ledger] = await Promise.all([
        api<CompanyDocument[]>(`/companies/${isin}/documents`),
        api<{ items: GuidanceClaim[]; reliability_indicator: Record<string, number | string | null> }>(`/companies/${isin}/guidance-claims`),
      ])
      setDocuments(docs); setClaims(ledger.items); setIndicator(ledger.reliability_indicator)
      setDocumentId(current => docs.some(doc => doc.id === current) ? current : docs.find(doc => doc.parse_status === 'parsed')?.id ?? '')
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not load research documents and guidance') }
  }
  useEffect(() => { if (isin) void refresh() }, [isin])
  const usableDocuments = documents.filter(doc => doc.parse_status === 'parsed' && (doc.content_type.startsWith('text/') || ['application/xhtml+xml'].includes(doc.content_type)))
  const selectedDocument = usableDocuments.find(doc => doc.id === documentId)
  async function saveClaim(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const formElement = event.currentTarget
    const form = new FormData(formElement)
    const metric = String(form.get('metric_concept'))
    const operator = String(form.get('comparison_operator'))
    const payload: Record<string, string> = {
      source_document_id: documentId,
      source_quote: String(form.get('source_quote')),
      source_location: String(form.get('source_location')),
      metric_concept: metric,
      comparison_operator: operator,
      accounting_basis: selectedDocument?.accounting_basis ?? 'consolidated',
      target_period_start: String(form.get('target_period_start')),
      target_period_end: String(form.get('target_period_end')),
      target_period_type: String(form.get('target_period_type')),
      guidance_change: 'new',
      target_value: String(form.get('target_value')),
    }
    if (operator === 'range') payload.target_upper_value = String(form.get('target_upper_value'))
    if (metric.endsWith('_growth_pct')) {
      payload.baseline_period_start = String(form.get('baseline_period_start'))
      payload.baseline_period_end = String(form.get('baseline_period_end'))
    }
    if (form.get('assumptions')) payload.assumptions = String(form.get('assumptions'))
    setBusy(true); setError(''); setNotice('')
    try {
      await api<GuidanceClaim>(`/companies/${isin}/guidance-claims`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
      setNotice('Source-verified management guidance claim saved.')
      formElement.reset()
      await refresh()
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not save guidance claim') }
    finally { setBusy(false) }
  }
  async function compareActuals(claimId: string) {
    setBusy(true); setError(''); setNotice('')
    try { await api<GuidanceClaim>(`/companies/${isin}/guidance-claims/${claimId}/resolve`, { method: 'POST' }); setNotice('Actual comparison refreshed from verified normalized records.'); await refresh() }
    catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not compare actuals') }
    finally { setBusy(false) }
  }
  return <section className="panel"><div className="section-heading"><div><span className="eyebrow">DOCUMENTS & MANAGEMENT GUIDANCE</span><h3>Source-linked research ledger</h3></div><span className="pill neutral">No credibility score</span></div>{error && <div className="alert error" role="alert">{error}</div>}{notice && <div className="alert success" role="status">{notice}</div>}<p className="basis-note">Only parsed HTML/plain-text documents can support exact quote verification. Document URLs and credentials are not displayed here.</p><div className="event-list">{documents.map(doc => <article className="event-row" key={doc.id}><div><strong>{doc.document_type} · {doc.reporting_period_label}</strong><small>{doc.filing_date} · {doc.accounting_basis} · {doc.parse_status}</small><small>Evidence SHA-256 {doc.content_sha256}</small></div><span className="pill neutral">{doc.content_type}</span></article>)}{!documents.length && <p className="empty">No source documents stored for this company.</p>}</div><div className="basis-note">Guidance evidence floor: {indicator?.resolved_comparable_claims ?? 0}/{indicator?.minimum_resolved_claims ?? 8} resolved comparable claims across {indicator?.distinct_resolved_quarters ?? 0}/{indicator?.minimum_distinct_quarters ?? 6} quarters · {indicator?.status ?? 'unavailable'}.</div>
    <details className="guidance-form"><summary>Add a manually reviewed guidance claim</summary>{usableDocuments.length ? <form onSubmit={event => void saveClaim(event)}><div className="screener-filters"><label>Parsed source document<select required value={documentId} onChange={event => setDocumentId(event.target.value)}>{usableDocuments.map(doc => <option key={doc.id} value={doc.id}>{doc.document_type} · {doc.reporting_period_label} · {doc.filing_date}</option>)}</select></label><label>Metric<select name="metric_concept"><option value="revenue_amount_inr">Revenue amount (INR)</option><option value="profit_attributable_to_parent_inr">Profit attributable to parent (INR)</option><option value="eps_basic">Basic EPS</option><option value="revenue_growth_pct">Revenue growth (%)</option><option value="profit_growth_pct">Profit growth (%)</option><option value="eps_growth_pct">EPS growth (%)</option></select></label><label>Comparison<select name="comparison_operator"><option value="minimum">At least</option><option value="maximum">At most</option><option value="range">Between</option><option value="exact">Exact (actual comparison unavailable)</option></select></label><label>Target value<input name="target_value" type="number" step="any" required /></label><label>Upper target (range only)<input name="target_upper_value" type="number" step="any" /></label><label>Period type<select name="target_period_type"><option value="quarterly">Quarterly</option><option value="annual">Annual</option></select></label><label>Target start<input name="target_period_start" type="date" required /></label><label>Target end<input name="target_period_end" type="date" required /></label><label>Growth baseline start<input name="baseline_period_start" type="date" /></label><label>Growth baseline end<input name="baseline_period_end" type="date" /></label><label>Source location<input name="source_location" placeholder="Page / paragraph / slide / timestamp" required maxLength={250} /></label></div><label className="reason-label">Exact source quote<textarea name="source_quote" required minLength={12} maxLength={2000} /></label><label className="reason-label">Assumptions (optional)<textarea name="assumptions" maxLength={2000} /></label><button className="button primary" disabled={busy || !selectedDocument}>{busy ? 'Saving…' : 'Verify quote and save claim'}</button></form> : <p className="empty">No supported parsed HTML/plain-text document is available. Import an authorized document before entering a claim.</p>}</details>
    <div className="event-list">{claims.map(claim => <article className="event-row" key={claim.claim_id}><div><strong>{claim.metric_concept} · {claim.status} · {claim.target_value ?? 'withdrawn'} {claim.canonical_unit}</strong><small>{claim.target_period_start} to {claim.target_period_end} · {claim.accounting_basis} · source {claim.source_location}</small><small>“{claim.source_quote}”</small><small>Document {claim.source_document_id} · SHA-256 {claim.source_evidence_sha256}</small>{claim.resolution && <small>Actual {claim.resolution.actual_value ?? 'unavailable'} · {claim.resolution.reason ?? 'comparison stored'} · evidence {(claim.resolution.actual_evidence ?? []).map(row => row.source_evidence_sha256.slice(0, 12)).join(', ')}</small>}</div><div><span className="pill neutral">{claim.status}</span>{!['met', 'missed', 'revised', 'withdrawn'].includes(claim.status) && <button className="text-button" disabled={busy} onClick={() => void compareActuals(claim.claim_id)}>Compare actuals</button>}</div></article>)}{!claims.length && <p className="empty">No management guidance claims are stored.</p>}</div>
  </section>
}

function Metric({ label, value, detail }: { label: string; value: string; detail: string }) {
  return <article className="metric"><span>{label}</span><strong>{value}</strong><small>{detail}</small></article>
}

