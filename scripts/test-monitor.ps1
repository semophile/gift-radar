# Focused PowerShell 5.1 smoke checks; no database/collector changes.
param([switch]$SkipLive)
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
. (Join-Path $workspacePath 'watch.ps1')
function Assert-Monitor {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw $Message }
}
foreach ($path in @((Join-Path $workspacePath 'watch.ps1')) + @(Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*monitor*.ps1' | ForEach-Object { $_.FullName })) {
    $tokens = $null
    $errors = $null
    [void][Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$errors)
    Assert-Monitor ($errors.Count -eq 0) ('Parse failure: ' + $path)
    Assert-Monitor (@([IO.File]::ReadAllBytes($path) | Where-Object { $_ -gt 127 }).Count -eq 0) ('Non-ASCII script: ' + $path)
}
# Render the actual monitor with sparse/invalid TONAPI counters, without API calls.
$executionCases = @(
    @{ Name = 'missing'; Expected = 'unknown' }
    @{ Name = 'null'; Value = $null; Expected = 'unknown' }
    @{ Name = 'empty'; Value = ''; Expected = 'unknown' }
    @{ Name = 'whitespace'; Value = ' '; Expected = 'unknown' }
    @{ Name = 'zero'; Value = 0; Expected = '0' }
    @{ Name = 'positive'; Value = 7; Expected = '7' }
    @{ Name = 'large integer'; Value = [long]2147483648; Expected = '2147483648' }
    @{ Name = 'fractional'; Value = [decimal]1.5; Expected = 'unknown' }
    @{ Name = 'negative'; Value = -1; Expected = 'unknown' }
    @{ Name = 'invalid'; Value = 'unavailable'; Expected = 'unknown' }
)
foreach ($case in $executionCases) {
    $tonapiFields = @{
        status = 'SHADOW_RUNNING'
        checked_candidates = 1
        execution_prices_verified = 0
        metrics = [pscustomobject]@{ requests_total = 1 }
    }
    if ($case.ContainsKey('Value')) { $tonapiFields['EXECUTION_VERIFIED'] = $case.Value }
    $frame = [pscustomobject]@{ Online = $false; Tonapi = [pscustomobject]$tonapiFields }
    $rendered = (Write-GiftRadarMonitor -Data $frame -Baseline $null -LastSuccess $null -Started (Get-Date) -Interval 30) 6>&1 | Out-String
    Assert-Monitor ($rendered.Contains(('Executions: {0} |' -f $case.Expected))) ('TONAPI ' + $case.Name + ' execution count must render ' + $case.Expected)
    Assert-Monitor ($rendered -notmatch 'Executions:\s*\|') 'Execution count must never be blank.'
    Assert-Monitor ($rendered -like '*Transfers: unknown*Prices: 0*Requests: 1*429: unknown*') 'Sparse TONAPI counts must remain unknown; explicit zero must stay zero.'
}
Write-Output 'TONAPI counts: missing/null/empty/zero/integer/invalid regression: PASS'

if (-not $SkipLive) {
    $live = Get-GiftRadarMonitorData 'http://127.0.0.1:8000'
    Assert-Monitor $live.Complete 'Live read endpoints unavailable.'
    foreach ($name in @('telegram', 'portals', 'tonnel')) {
        Assert-Monitor ($null -ne $live.Status.$name) ('Live source absent: ' + $name)
    }
    Write-Output 'PS5.1 parsing, ASCII scripts, real read-only API: PASS'
} else {
    Write-Output 'PS5.1 parsing / ASCII: PASS | Live endpoint checks: SKIPPED (unit mode)'
}

# Synthetic status transitions and color policy, including partial scans.
$source = [pscustomobject]@{ worker_alive = $true; worker_state = 'not_due'; last_run_status = 'partial'; worker_error_code = $null; data_stale = $false; data_age_seconds = 10 }
Assert-Monitor ((Get-GiftRadarCollectorHealth $source).Color -eq 'Green') 'Healthy worker must be green.'
$source.data_stale = $true
Assert-Monitor ((Get-GiftRadarCollectorHealth $source).Color -eq 'Yellow') 'Stale data must be yellow.'
$source.worker_alive = $false
Assert-Monitor ((Get-GiftRadarCollectorHealth $source).Color -eq 'Red') 'Offline worker must be red.'
$source.worker_alive = $true
$source.worker_error_code = 'storage_unavailable'
Assert-Monitor ((Get-GiftRadarCollectorHealth $source).Label -eq 'ERROR') 'Worker errors must be visible.'
Assert-Monitor ((Get-GiftRadarCollectorHealth $null).Label -eq 'UNKNOWN') 'Missing source must remain unknown.'
Assert-Monitor ((Format-GiftRadarTime '2026-10-11T12:00:00Z') -ne 'unknown') 'ISO timestamps must parse.'
Assert-Monitor ((Format-GiftRadarAge $null) -eq 'unknown') 'Unknown age must remain unknown.'
Write-Output 'Health / stale / error / missing-source / timestamps: PASS'

$script:fakeOnline = $false
$script:fakeGrowthOnly = $false
$script:fakeCoverageOffline = $false
$script:fakeCount = 20
$script:calls = @()
function Invoke-RestMethod {
    param($Uri, $Method, $TimeoutSec, $ErrorAction)
    Assert-Monitor ($Method -eq 'Get') 'Monitor must use GET only.'
    $script:calls += $Uri
    if (-not $script:fakeOnline) { throw 'Synthetic API offline' }
    if ($Uri -like '*/collector-status') {
        if ($script:fakeGrowthOnly) { throw 'Synthetic status unavailable' }
        return [pscustomobject]@{ telegram = $source; portals = $source; tonnel = $source }
    }
    if ($Uri -like '*/dataset-growth*') {
        return [pscustomobject]@{ total_snapshots = $script:fakeCount; sources = @() }
    }
    if ($Uri -like '*/learning/status') { return [pscustomobject]@{ state = 'waiting'; worker_alive = $true; scopes = @() } }
    if ($Uri -like '*/sales/status') { return [pscustomobject]@{ confirmed_sales_count = 0; confirmed_listing_executions = 0; ambiguous_delistings = 2; relisted_listings = 1; median_time_to_sale_seconds = $null; sale_model = 'INSUFFICIENT_HISTORY' } }
    if ($Uri -like '*/fragment/status') { return [pscustomobject]@{ status = 'PUBLIC_OBSERVATIONS_UNVERIFIED_IDENTITY'; stale = $false; source_quote_proxies = 60; reported_historical_claims = 2 } }
    if ($Uri -like '*/coverage/status') { if ($script:fakeCoverageOffline) { throw 'Synthetic coverage unavailable' }; return [pscustomobject]@{total_verified_gifts=100;valueinfo_baseline_obtained=10;checked_at_least_twice=5;checked_after_1h=3;checked_after_6h=1;active_listing_gifts=20;active_listing_gifts_with_valueinfo=4;high_priority_coverage_percent=50;baseline_throughput_per_hour_last_6h=2} }
    if ($Uri -like '*/coverage/watcher-queue*') { return [pscustomobject]@{state='budget_exhausted';rpc_used=20;hourly_limit=20;queue_size=80;high_priority_queue=5;rotation_queue=70;oldest_due_item=$null;next_allowed_poll=$null} }
    if ($Uri -like '*/identity/status') { return [pscustomobject]@{confirmed_mappings=120;probable=5;conflicts=2;same_gift_multi_source_active=0;fresh_simultaneous_same_gift_spreads=0} }
    if ($Uri -like '*/getgems/status') { return [pscustomobject]@{enabled=$true;records=150;provider_reported_sold=20;verified_scopes=9;confirmed_executions=0;freshness_seconds=10} }
    if ($Uri -like '*/tonapi/status') { return [pscustomobject]@{status='TONAPI_NOT_CONFIGURED';mode='shadow'} }
    if ($Uri -like '*/flip/status') { return [pscustomobject]@{status='PAPER_RESEARCH_RUNNING';cycle=[pscustomobject]@{at='2026-10-15T10:00:00Z';decisions_saved=20;paper_entries=0;errors=0}} }
    if ($Uri -like '*/alerts/status') { return [pscustomobject]@{status='ONLINE';sent_24h=0;pending_outcomes=0;delivery_failures=0;suppressed_today=0} }
    throw 'Unexpected endpoint'
}
try {
    $offline = Get-GiftRadarMonitorData 'http://127.0.0.1:8000'
    Assert-Monitor (-not $offline.Online -and -not $offline.Complete) 'Offline state must survive read failures.'
    $script:fakeOnline = $true
    $online = Get-GiftRadarMonitorData 'http://127.0.0.1:8000'
    Assert-Monitor $online.Complete 'Retry must recover without restarting monitor.'
    $script:fakeGrowthOnly = $true
    $partial = Get-GiftRadarMonitorData 'http://127.0.0.1:8000'
    Assert-Monitor ($partial.Online -and -not $partial.Complete) 'One failed endpoint must be marked degraded.'
    Assert-Monitor ('collector-status' -in $partial.UnavailableEndpoints) 'Failed read endpoint must be named safely.'
    $script:fakeGrowthOnly = $false
    $script:fakeCount = 27
    $grown = Get-GiftRadarMonitorData 'http://127.0.0.1:8000'
    $screen = (Write-GiftRadarMonitor -Data $grown -Baseline 20 -LastSuccess ([DateTimeOffset]::Now) -Started (Get-Date) -Interval 30) 6>&1 | Out-String
    Assert-Monitor ($screen -like '*Added since monitor start: +7*') 'Snapshot growth baseline must persist.'
    Assert-Monitor ($screen -match 'scan=\s*PARTIAL') 'Partial scan must be explicitly displayed.'
    Assert-Monitor ($screen -like '*SALES EVIDENCE*Confirmed: 0*Listing executions: 0*Ambiguous: 2*Relisted: 1*') 'Sales summary must be compact and keep provider transitions separate.'
    Assert-Monitor ($screen -like '*Median time-to-sale: unknown*Sale model: INSUFFICIENT_HISTORY*') 'Unavailable sale models cannot claim a probability.'
    Assert-Monitor ($screen -like '*FRAGMENT:*Quote proxies: 60*Historical claims: 2*') 'Fragment public data must stay separate from confirmed sales.'
    Assert-Monitor ($screen -like '*COVERAGE: Verified 100*Baseline 10*') 'Coverage must distinguish baseline and verified gifts.'
    Assert-Monitor ($screen -like '*WATCHER: budget_exhausted*RPC 20/20*Rotation 70*') 'Safe budget and rotation must be visible.'
    Assert-Monitor ($screen -like '*IDENTITY: Confirmed 120*Conflicts 2*') 'Identity conflicts must be visible.'
    Assert-Monitor ($screen -like '*GETGEMS EVIDENCE:*Provider SOLD*20*') 'Provider SOLD must remain separate from confirmed executions.'
    $grown.Learning = [pscustomobject]@{ state = 'training'; worker_alive = $true }
    $trainingScreen = (Write-GiftRadarMonitor -Data $grown -Baseline 20 -LastSuccess ([DateTimeOffset]::Now) -Started (Get-Date) -Interval 30) 6>&1 | Out-String
    Assert-Monitor ($trainingScreen -like '*Trained: unknown*Validated: unknown*') 'Training heartbeat without scopes must not claim zero models.'
    $grown.Learning = [pscustomobject]@{ state = 'training'; worker_alive = $true; recorded_at='2026-10-14T17:00:00Z'; last_completed=[pscustomobject]@{trained=49;validated=0;recorded_at='2026-10-14T16:40:00Z'} }
    $completedScreen = (Write-GiftRadarMonitor -Data $grown -Baseline 20 -LastSuccess ([DateTimeOffset]::Now) -Started (Get-Date) -Interval 30) 6>&1 | Out-String
    Assert-Monitor ($completedScreen -like '*Trained: 49*Validated: 0*Counts from completed cycle:*Current event:*') 'Training must show dated completed counts without presenting them as current progress.'
    Assert-Monitor ($completedScreen -like '*TONAPI: TONAPI_NOT_CONFIGURED*SHADOW*Labels: 0*') 'Unavailable TONAPI is not a sale or a collector failure.'
    Assert-Monitor ($screen -like '*FLIP: PAPER_RESEARCH_RUNNING*Decisions: 20*Entries: 0*') 'Precomputed flip status must distinguish paper decisions from fills.'
    Assert-Monitor ($script:calls.Count -eq 48) 'Each update must make exactly twelve read requests.'
    Assert-Monitor ($screen -like '*ALERT BOT: ONLINE*PRIVATE*PAPER ONLY*Sent 24h: 0*') 'Bot monitor must read only precomputed counts.'
    $grown.Identity | Add-Member -NotePropertyName read_cache -NotePropertyValue ([pscustomobject]@{age_seconds=42}) -Force
    $grown.Identity | Add-Member -NotePropertyName as_of -NotePropertyValue '2026-10-15T15:00:00Z' -Force
    $cacheScreen = (Write-GiftRadarMonitor -Data $grown -Baseline 20 -LastSuccess ([DateTimeOffset]::Now) -Started (Get-Date) -Interval 30) 6>&1 | Out-String
    Assert-Monitor ($cacheScreen -like '*As of:*Status cache age: 42s*') 'Cached status must disclose original cutoff and age.'
    Assert-Monitor (@($script:calls | Where-Object { $_ -like '*/dataset-growth?hours=1' }).Count -eq 4) 'Monitor needs full totals but only a bounded recent histogram.'
    $script:fakeCoverageOffline = $true
    $coverageFailed = Get-GiftRadarMonitorData 'http://127.0.0.1:8000'
    Assert-Monitor ($coverageFailed.Online -and -not $coverageFailed.Complete) 'Unavailable coverage must not be reported as a complete update.'
    Write-Output 'OFFLINE -> ONLINE / degraded endpoints / growth / partial scans / GET allowlist: PASS'
}
finally { Remove-Item -LiteralPath Function:\Invoke-RestMethod }
