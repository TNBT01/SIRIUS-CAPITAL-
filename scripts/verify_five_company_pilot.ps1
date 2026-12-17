[CmdletBinding()]
param(
    [string]$BaseUrl = 'http://127.0.0.1:8002',
    [string]$NseReportPath,
    [ValidateRange(1, 120)]
    [int]$MaxPolls = 120,
    [ValidateRange(5, 30)]
    [int]$PollSeconds = 15
)

$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')

$api = [Uri]$BaseUrl
if ($api.Scheme -ne 'http' -or $api.Host -notin @('127.0.0.1', 'localhost') -or $api.Port -ne 8002) {
    throw 'This unauthenticated pilot helper only accepts the localhost API at port 8002.'
}
$BaseUrl = $api.ToString().TrimEnd('/')

function Invoke-LocalApi {
    param([string]$Method, [string]$Path, $Body)
    $arguments = @{
        Method = $Method
        Uri = "$BaseUrl$Path"
        TimeoutSec = 30
        ErrorAction = 'Stop'
    }
    if ($null -ne $Body) {
        $arguments.ContentType = 'application/json'
        $arguments.Body = $Body | ConvertTo-Json -Depth 20 -Compress
    }
    Invoke-RestMethod @arguments
}

$pilot = @(
    @{ isin = 'INE009A01021'; name = 'Infosys Limited' },
    @{ isin = 'INE040A01034'; name = 'HDFC Bank Limited' },
    @{ isin = 'INE044A01036'; name = 'Sun Pharmaceutical Industries Limited' },
    @{ isin = 'INE397D01024'; name = 'Bharti Airtel Limited' },
    @{ isin = 'INE733E01010'; name = 'NTPC Limited' }
)
$requiredDatasets = @(
    @{ name = 'NSE instrument mapping'; operation = 'refresh_instrument_mappings' },
    @{ name = 'daily candles'; operation = 'collect_daily_candles' },
    @{ name = 'quarterly income standalone'; operation = 'collect_quarterly_income_statement'; basis = 'standalone' },
    @{ name = 'quarterly income consolidated'; operation = 'collect_quarterly_income_statement'; basis = 'consolidated' },
    @{ name = 'annual income standalone'; operation = 'collect_annual_income_statement'; basis = 'standalone' },
    @{ name = 'annual income consolidated'; operation = 'collect_annual_income_statement'; basis = 'consolidated' },
    @{ name = 'balance sheet standalone'; operation = 'collect_balance_sheet'; basis = 'standalone' },
    @{ name = 'balance sheet consolidated'; operation = 'collect_balance_sheet'; basis = 'consolidated' },
    @{ name = 'cash flow standalone'; operation = 'collect_cash_flow'; basis = 'standalone' },
    @{ name = 'cash flow consolidated'; operation = 'collect_cash_flow'; basis = 'consolidated' },
    @{ name = 'shareholding'; operation = 'collect_share_holdings' },
    @{ name = 'corporate actions'; operation = 'collect_corporate_actions' },
    @{ name = 'company profile'; operation = 'collect_company_profile' }
)

$import = $null
if ($NseReportPath) {
    $resolvedPath = (Resolve-Path -LiteralPath $NseReportPath).Path
    $filename = [IO.Path]::GetFileName($resolvedPath)
    if ($filename -notmatch '^PR\d{6}\.zip$') { throw 'NSE report name must match PRddMMyy.zip.' }
    $escapedName = [Uri]::EscapeDataString($filename)
    $import = Invoke-RestMethod -Method Post `
        -Uri "$BaseUrl/api/v1/nse/reports/import?filename=$escapedName" `
        -ContentType 'application/zip' -InFile $resolvedPath -TimeoutSec 60 -ErrorAction Stop
    if ($import.status -notin @('completed', 'completed_with_issues', 'already_imported')) {
        throw "NSE report import did not complete: $($import.status)"
    }
}

$startedAt = [DateTime]::UtcNow.ToString('o')
$sourceMissing = $false
$waitTimedOut = $false
$run = Invoke-LocalApi -Method Post -Path '/api/v1/pipeline/daily/run-now' -Body @{}
if (-not $run.run_id) { throw 'The daily pipeline did not return a persisted run ID.' }
$terminal = @('completed', 'completed_with_issues', 'failed')
for ($poll = 0; $poll -lt $MaxPolls -and $run.status -notin $terminal; $poll++) {
    if ($run.status -eq 'waiting_for_source' -and $run.error_code -eq 'authorized_nse_report_missing') {
        $sourceMissing = $true
        break
    }
    Start-Sleep -Seconds $PollSeconds
    $runs = Invoke-LocalApi -Method Get -Path '/api/v1/pipeline/daily/runs?limit=100' -Body $null
    $matchingRuns = @($runs | Where-Object { $_.run_id -eq $run.run_id } | Select-Object -First 1)
    if ($matchingRuns.Count -eq 0) { throw 'The persisted daily run could not be found while polling.' }
    $run = $matchingRuns[0]
}
if ($run.status -notin $terminal) {
    $waitTimedOut = $true
}
$submittedJobIds = @($run.summary.job_ids |
    Where-Object { $null -ne $_ -and -not [string]::IsNullOrWhiteSpace([string]$_) } |
    Select-Object -Unique)

$requiredReadinessFamilies = @(
    'market_candles_adjusted', 'corporate_actions',
    'financial_income_quarterly_standalone', 'financial_income_quarterly_consolidated',
    'financial_income_annual_standalone', 'financial_income_annual_consolidated',
    'financial_balance_sheet_standalone', 'financial_balance_sheet_consolidated',
    'financial_cash_flow_standalone', 'financial_cash_flow_consolidated',
    'ownership_shareholdings', 'company_profile', 'documents'
)

$companyEvidence = foreach ($company in $pilot) {
    $companyData = Invoke-LocalApi -Method Get -Path "/api/v1/companies/$($company.isin)" -Body $null
    $jobs = Invoke-LocalApi -Method Get `
        -Path "/api/v1/companies/$($company.isin)/collection-jobs?limit=500" -Body $null
    $jobItems = @($jobs.items)
    $readiness = Invoke-LocalApi -Method Get -Path "/api/v1/companies/$($company.isin)/readiness/summary" -Body $null
    try {
        $rawReadiness = Invoke-LocalApi -Method Get `
            -Path "/api/v1/companies/$($company.isin)/readiness/market_candles_raw" -Body $null
    } catch {
        $rawReadiness = [pscustomobject]@{ state = 'not_available'; reason = $_.Exception.Message }
    }
    try {
        $adjustedReadiness = Invoke-LocalApi -Method Get `
            -Path "/api/v1/companies/$($company.isin)/readiness/market_candles_adjusted" -Body $null
    } catch {
        $adjustedReadiness = [pscustomobject]@{ state = 'not_available'; reason = $_.Exception.Message }
    }
    $missingDatasets = foreach ($required in $requiredDatasets) {
        $matching = @($jobItems | Where-Object { $_.operation -eq $required.operation })
        if ($required.basis) {
            $matching = @($matching | Where-Object { $_.scope.accounting_basis -eq $required.basis })
        }
        $latestJob = if ($matching.Count) { $matching[0] } else { $null }
        $evidenceRefs = if ($latestJob -and $latestJob.output_refs) {
            @($latestJob.output_refs.PSObject.Properties | Where-Object { $_.Value })
        } else { @() }
        if (-not $latestJob -or $latestJob.status -ne 'completed' -or $evidenceRefs.Count -eq 0) {
            [pscustomobject]@{
                dataset = $required.name
                latest_status = if ($latestJob) { $latestJob.status } else { 'not_collected' }
                latest_job_id = if ($latestJob) { $latestJob.id } else { $null }
                immutable_evidence_ref_present = ($evidenceRefs.Count -gt 0)
            }
        }
    }
    $acceptanceBlockers = [Collections.Generic.List[string]]::new()
    if ($companyData.company_isin -ne $company.isin) { $acceptanceBlockers.Add('identity_mismatch') }
    if ($companyData.market_cap_status -ne 'available' -or -not $companyData.market_cap_inr) {
        $acceptanceBlockers.Add('market_cap_unavailable')
    } else {
        try {
            $cap = [decimal]::Parse([string]$companyData.market_cap_inr, [Globalization.CultureInfo]::InvariantCulture)
            if ($cap -lt 50000000000) { $acceptanceBlockers.Add('market_cap_below_inclusive_5000_crore_floor') }
        } catch { $acceptanceBlockers.Add('market_cap_value_invalid') }
    }
    if (-not $companyData.eligible) { $acceptanceBlockers.Add('company_not_universe_eligible') }
    $nseListings = @($companyData.listings | Where-Object { $_.exchange -eq 'NSE' })
    if ($nseListings.Count -ne 1) { $acceptanceBlockers.Add('nse_instrument_mapping_not_unique') }
    if ($companyData.market_cap_report_date -ne $run.session_date) {
        $acceptanceBlockers.Add('market_cap_report_date_does_not_match_run_session')
    }
    if (-not $companyData.market_cap_evidence_sha256) {
        $acceptanceBlockers.Add('market_cap_source_evidence_missing')
    }
    $observedBars = $rawReadiness.observed_coverage.lookback_bars_observed
    if ($null -eq $observedBars -or [int]$observedBars -lt 130) {
        $acceptanceBlockers.Add('130_completed_candle_lookback_unavailable')
    }
    if ($rawReadiness.observed_coverage.price_basis_status -ne 'verified') {
        $acceptanceBlockers.Add('raw_candle_price_basis_unverified')
    }
    if ($adjustedReadiness.state -ne 'ready') { $acceptanceBlockers.Add('verified_adjusted_series_not_ready') }
    if (-not $readiness.technical_screening_eligible) {
        foreach ($reason in @($readiness.technical_block_reasons)) {
            if ($reason) { $acceptanceBlockers.Add("technical_blocked:$reason") }
        }
    }
    foreach ($family in $requiredReadinessFamilies) {
        $state = $readiness.family_states.$family
        if ($state -ne 'ready') { $acceptanceBlockers.Add("dataset_not_ready:${family}:$state") }
    }
    if ($jobItems.Count -eq 0) { $acceptanceBlockers.Add('no_persisted_collection_job_evidence') }
    if (@($missingDatasets).Count -gt 0) { $acceptanceBlockers.Add('required_collection_job_or_immutable_evidence_missing') }
    if ($submittedJobIds.Count -eq 0 -and @($missingDatasets).Count -gt 0) {
        $acceptanceBlockers.Add('no_new_jobs_and_reused_dataset_evidence_incomplete')
    }
    if ($run.status -ne 'completed') { $acceptanceBlockers.Add("daily_run_not_completed:$($run.status)") }
    [pscustomobject]@{
        company_isin = $company.isin
        expected_name = $company.name
        legal_name = $companyData.legal_name
        collection_job_count = $jobs.total
        jobs = $jobItems
        missing_datasets = @($missingDatasets)
        readiness = $readiness
        raw_candle_readiness = $rawReadiness
        adjusted_candle_readiness = $adjustedReadiness
        market_cap = [pscustomobject]@{
            value_inr = $companyData.market_cap_inr
            status = $companyData.market_cap_status
            report_date = $companyData.market_cap_report_date
            evidence_sha256 = $companyData.market_cap_evidence_sha256
        }
        nse_mapping_count = $nseListings.Count
        newly_submitted_job_count = $submittedJobIds.Count
        accepted = ($acceptanceBlockers.Count -eq 0)
        acceptance_blockers = @($acceptanceBlockers.ToArray())
    }
}

$requestedJobEvidence = @()
$nonterminalJobIds = @()
$failedJobIds = @()
foreach ($jobId in $submittedJobIds) {
    $detail = Invoke-LocalApi -Method Get -Path "/api/v1/jobs/$jobId" -Body $null
    if ($detail.id -ne $jobId) { throw "API returned a different job for requested ID $jobId." }
    $requestedJobEvidence += $detail
    if ($detail.status -notin $terminal) { $nonterminalJobIds += $jobId }
    if ($detail.status -eq 'failed') { $failedJobIds += $jobId }
}
$reportDirectory = Join-Path (Get-Location) 'data/reports'
New-Item -ItemType Directory -Path $reportDirectory -Force | Out-Null
$tag = "$(Get-Date -Format 'yyyyMMdd_HHmmss')_$([guid]::NewGuid().ToString('N'))"
$reportPath = Join-Path $reportDirectory "five_company_pilot_$tag.json"
$evidence = [ordered]@{
    captured_at_utc = [DateTime]::UtcNow.ToString('o')
    started_at_utc = $startedAt
    api_base = $BaseUrl
    nse_report_import = $import
    daily_run = $run
    companies = @($companyEvidence)
    run_job_evidence = @($requestedJobEvidence)
    nonterminal_job_ids = $nonterminalJobIds
    failed_job_ids = $failedJobIds
}
$json = $evidence | ConvertTo-Json -Depth 40
[IO.File]::WriteAllText($reportPath, $json, [Text.UTF8Encoding]::new($false))

$summary = [pscustomobject]@{
    session_date = $run.session_date
    daily_run_id = $run.run_id
    daily_run_status = $run.status
    pilot_accepted = (@($companyEvidence | Where-Object { -not $_.accepted }).Count -eq 0)
    pilot_companies = @($companyEvidence | ForEach-Object {
        [pscustomobject]@{
            isin = $_.company_isin
            jobs = $_.collection_job_count
            accepted = $_.accepted
            acceptance_blockers = $_.acceptance_blockers
            market_data_ready = $_.readiness.technical_screening_eligible
            block_reasons = $_.readiness.technical_block_reasons
            missing_datasets = $_.missing_datasets
            candle_sessions_observed = $_.raw_candle_readiness.observed_coverage.lookback_bars_observed
            candle_latest_date = $_.raw_candle_readiness.observed_coverage.latest_observed_date
        }
    })
    evidence_file = $reportPath
}
$summary | ConvertTo-Json -Depth 12

if ($sourceMissing) {
    throw "No imported authorized NSE report matches session $($run.session_date). Supply -NseReportPath after authorized download. Evidence: $reportPath"
}
if ($waitTimedOut) {
    throw "Pilot run exceeded the bounded wait and remains resumable as $($run.status). Evidence: $reportPath"
}
if ($run.status -eq 'failed') {
    throw "Pilot orchestration failed; inspect saved errors at $reportPath."
}
if ($nonterminalJobIds.Count -or $failedJobIds.Count) {
    throw "Pilot collection jobs are incomplete or failed; inspect job IDs and attempt evidence at $reportPath."
}
if ($run.status -eq 'completed_with_issues') {
    Write-Warning "Collection finished with readiness or data-quality issues; review the saved report before relying on any dataset. Evidence: $reportPath"
}
if (@($companyEvidence | Where-Object { -not $_.accepted }).Count -gt 0) {
    throw "Five-company pilot acceptance is blocked by the saved per-company readiness/evidence blockers. Evidence: $reportPath"
}
