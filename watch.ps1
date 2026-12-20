# Visible, read-only monitor. Windows PowerShell 5.1; ASCII UI.
[CmdletBinding()]
param(
    [ValidatePattern('^http://127\.0\.0\.1:[0-9]+$')]
    [string]$ApiBase = 'http://127.0.0.1:8000',
    [ValidateRange(1, 3600)][int]$RefreshSeconds = 30,
    [switch]$Once,
    [switch]$NoClear
)

function Get-GiftRadarMonitorMutexName {
    param([string]$WorkspacePath)
    $identity = [IO.Path]::GetFullPath($WorkspacePath).TrimEnd('\').ToUpperInvariant()
    $identity += '|' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $hash = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($identity))).Replace('-', '')
        return 'Local\GiftRadarVisibleMonitor-' + $hash.Substring(0, 24)
    }
    finally { $sha.Dispose() }
}

function Get-GiftRadarMonitorData {
    param([string]$Base)
    $productHealth = $null
    try { $productHealth = Invoke-RestMethod -Uri ($Base + '/health') -Method Get -TimeoutSec 2 -ErrorAction Stop } catch { }
    if ($null -ne $productHealth -and $productHealth.product_mode -eq 'getgems_only') {
        $collector = $null; $evidence = $null; $flow = $null; $bot = $null
        try { $collector = Invoke-RestMethod -Uri ($Base + '/research/collector-status') -Method Get -TimeoutSec 5 -ErrorAction Stop } catch { }
        try { $evidence = Invoke-RestMethod -Uri ($Base + '/getgems/status') -Method Get -TimeoutSec 5 -ErrorAction Stop } catch { }
        try { $flow = Invoke-RestMethod -Uri ($Base + '/getgems/liquidity/status') -Method Get -TimeoutSec 5 -ErrorAction Stop } catch { }
        try { $bot = Invoke-RestMethod -Uri 'http://127.0.0.1:8002/alerts/status' -Method Get -TimeoutSec 2 -ErrorAction Stop } catch { }
        $missing = @()
        foreach ($entry in @(@{Name='collector-status';Value=$collector},@{Name='getgems-status';Value=$evidence},@{Name='getgems-liquidity';Value=$flow},@{Name='alert-bot';Value=$bot})) {
            if ($null -eq $entry.Value) { $missing += $entry.Name }
        }
        return [pscustomobject]@{ Online=$true; Complete=($missing.Count -eq 0); GetgemsOnly=$true; Status=$collector; Getgems=$evidence; GetgemsFlow=$flow; AlertBot=$bot; Growth=$null; UnavailableEndpoints=$missing }
    }
    $status = $null
    $growth = $null
    $learning = $null
    $sales = $null
    $fragment = $null
    $coverageV2 = $null
    $watcherV2 = $null
    $identity = $null
    $getgems = $null
    $getgemsFlow = $null
    $tonapi = $null
    $flip = $null
    $alertBot = $null
    # Only these local read endpoints are contacted; credentials are never loaded.
    try {
        $candidate = Invoke-RestMethod -Uri ($Base + '/research/collector-status') -Method Get -TimeoutSec 5 -ErrorAction Stop
        if ($null -ne $candidate.telegram -or $null -ne $candidate.portals -or $null -ne $candidate.tonnel) { $status = $candidate }
    }
    catch { } # Never display exception/request bodies.
    try {
        # Totals/source counts cover all history regardless of hours. The monitor
        # does not use a 24h histogram, so avoid reading that unused large window.
        $candidate = Invoke-RestMethod -Uri ($Base + '/research/dataset-growth?hours=1') -Method Get -TimeoutSec 5 -ErrorAction Stop
        if ($null -ne $candidate.total_snapshots -and $null -ne $candidate.sources) { $growth = $candidate }
    }
    catch { }
    try {
        $learning = Invoke-RestMethod -Uri 'http://127.0.0.1:8001/learning/status' -Method Get -TimeoutSec 2 -ErrorAction Stop
    }
    catch { }
    try {
        $sales = Invoke-RestMethod -Uri ($Base + '/sales/status') -Method Get -TimeoutSec 8 -ErrorAction Stop
    }
    catch { }
    try {
        $fragment = Invoke-RestMethod -Uri ($Base + '/fragment/status') -Method Get -TimeoutSec 3 -ErrorAction Stop
    }
    catch { }
    try { $coverageV2 = Invoke-RestMethod -Uri ($Base + '/coverage/status') -Method Get -TimeoutSec 8 -ErrorAction Stop } catch { }
    try { $watcherV2 = Invoke-RestMethod -Uri ($Base + '/coverage/watcher-queue?limit=1') -Method Get -TimeoutSec 5 -ErrorAction Stop } catch { }
    try { $identity = Invoke-RestMethod -Uri ($Base + '/identity/status') -Method Get -TimeoutSec 8 -ErrorAction Stop } catch { }
    try { $getgems = Invoke-RestMethod -Uri ($Base + '/getgems/status') -Method Get -TimeoutSec 3 -ErrorAction Stop } catch { }
    try { $getgemsFlow = Invoke-RestMethod -Uri ($Base + '/getgems/liquidity/status') -Method Get -TimeoutSec 2 -ErrorAction Stop } catch { }
    try { $tonapi = Invoke-RestMethod -Uri 'http://127.0.0.1:8001/tonapi/status' -Method Get -TimeoutSec 2 -ErrorAction Stop } catch { }
    try { $flip = Invoke-RestMethod -Uri 'http://127.0.0.1:8001/flip/status' -Method Get -TimeoutSec 2 -ErrorAction Stop } catch { }
    try { $alertBot = Invoke-RestMethod -Uri 'http://127.0.0.1:8002/alerts/status' -Method Get -TimeoutSec 1 -ErrorAction Stop } catch { }
    $unavailable = @()
    foreach ($entry in @(
        @{Name='collector-status';Value=$status}, @{Name='dataset-growth';Value=$growth},
        @{Name='learning-status';Value=$learning}, @{Name='sales-status';Value=$sales},
        @{Name='fragment-status';Value=$fragment}, @{Name='coverage-status';Value=$coverageV2},
        @{Name='watcher-queue';Value=$watcherV2}, @{Name='identity-status';Value=$identity},
        @{Name='getgems-status';Value=$getgems}
    )) { if ($null -eq $entry.Value) { $unavailable += $entry.Name } }
    return [pscustomobject]@{
        Online = ($null -ne $status -or $null -ne $growth)
        Complete = ($null -ne $status -and $null -ne $growth -and $null -ne $learning -and $null -ne $sales -and $null -ne $fragment -and $null -ne $coverageV2 -and $null -ne $watcherV2 -and $null -ne $identity -and $null -ne $getgems)
        Status = $status
        Growth = $growth
        Learning = $learning
        Sales = $sales
        Fragment = $fragment
        CoverageV2 = $coverageV2
        WatcherV2 = $watcherV2
        Identity = $identity
        Getgems = $getgems
        GetgemsFlow = $getgemsFlow
        Tonapi = $tonapi
        Flip = $flip
        AlertBot = $alertBot
        UnavailableEndpoints = $unavailable
    }
}

function Format-GiftRadarTime {
    param($Value)
    if ($null -eq $Value -or [string]::IsNullOrWhiteSpace([string]$Value)) { return 'unknown' }
    try { return ([DateTimeOffset]$Value).ToLocalTime().ToString('yyyy-MM-dd HH:mm:ss') }
    catch { return 'unknown' }
}

function Format-GiftRadarAge {
    param($Seconds)
    if ($null -eq $Seconds) { return 'unknown' }
    try {
        $age = [Math]::Max(0, [double]$Seconds)
        if ($age -lt 60) { return ('{0:0}s' -f $age) }
        if ($age -lt 3600) { return ('{0:0.0}m' -f ($age / 60)) }
        return ('{0:0.0}h' -f ($age / 3600))
    }
    catch { return 'unknown' }
}

function Format-GiftRadarHistoryClock {
    param($Value)
    $milliseconds = [long]0
    if ([long]::TryParse([string]$Value, [ref]$milliseconds) -and $milliseconds -ge 946684800000 -and $milliseconds -le 4102444800000) {
        return [DateTimeOffset]::FromUnixTimeMilliseconds($milliseconds).ToLocalTime().ToString('yyyy-MM-dd HH:mm:ss')
    }
    return Format-GiftRadarTime $Value
}

function Format-GiftRadarCount {
    param($Value)
    if ($null -eq $Value) { return 'unknown' }
    $count = [long]0
    $valid = [long]::TryParse([string]$Value, [Globalization.NumberStyles]::Integer, [Globalization.CultureInfo]::InvariantCulture, [ref]$count)
    if (-not $valid -or $count -lt 0) { return 'unknown' }
    return $count.ToString([Globalization.CultureInfo]::InvariantCulture)
}

function Get-GiftRadarCollectorHealth {
    param($Source)
    if ($null -eq $Source) { return [pscustomobject]@{ Label = 'UNKNOWN'; Color = 'Yellow' } }
    if ($Source.paused -or $Source.worker_state -eq 'paused') { return [pscustomobject]@{ Label = 'PAUSED'; Color = 'DarkGray' } }
    if (-not $Source.worker_alive -or $Source.worker_state -eq 'stopped') {
        return [pscustomobject]@{ Label = 'OFFLINE'; Color = 'Red' }
    }
    if ($Source.worker_error_code -or $Source.last_run_status -in @('failed', 'error') -or $Source.worker_state -eq 'storage_unavailable') {
        return [pscustomobject]@{ Label = 'ERROR'; Color = 'Red' }
    }
    if ($Source.data_stale) { return [pscustomobject]@{ Label = 'STALE'; Color = 'Yellow' } }
    if ($Source.worker_state -in @('cooldown', 'starting') -or $null -eq $Source.data_age_seconds) {
        return [pscustomobject]@{ Label = 'WARNING'; Color = 'Yellow' }
    }
    return [pscustomobject]@{ Label = 'OK'; Color = 'Green' }
}

function Write-GiftRadarGetgemsProduct {
    param($Data)
    Write-Host 'PRODUCT: GETGEMS ONLY | PAPER ONLY | No live execution' -ForegroundColor Cyan
    $source = $Data.Status.getgems
    $health = Get-GiftRadarCollectorHealth $source
    Write-Host ('GETGEMS: {0} | worker={1} | freshness={2}' -f $health.Label, $source.worker_state, (Format-GiftRadarAge $source.data_age_seconds)) -ForegroundColor $health.Color
    Write-Host ('  Last observation: {0}' -f (Format-GiftRadarTime $source.last_data_observed_at))
    $gg = $Data.Getgems
    Write-Host ('  Evidence records: {0} | Provider SOLD: {1}' -f (Format-GiftRadarCount $gg.records), (Format-GiftRadarCount $gg.provider_reported_sold))
    Write-Host '  Provider SOLD is not independent execution evidence.' -ForegroundColor DarkGray
    $flow = $Data.GetgemsFlow
    if ($null -ne $flow) {
        $flowColor = if ($flow.status -eq 'DEGRADED' -or $flow.age_seconds -gt 300) { 'Yellow' } else { 'Cyan' }
        Write-Host ('LIQUIDITY: {0} | Cycle age: {1} | Policy: {2}' -f $flow.status, (Format-GiftRadarAge $flow.age_seconds), $flow.policy_status) -ForegroundColor $flowColor
        Write-Host ('  Candidates evaluated: {0} | Decisions: {1} | WATCH: {2}' -f (Format-GiftRadarCount $flow.signal_funnel.total_evaluated), (Format-GiftRadarCount $flow.decisions), (Format-GiftRadarCount $flow.watch))
        Write-Host ('  Last cycle cutoff: {0}' -f (Format-GiftRadarTime $flow.cutoff))
        $watermark = 'unknown'
        if ($null -ne $flow.history.watermark) { $watermark = Format-GiftRadarHistoryClock $flow.history.watermark }
        Write-Host ('HISTORY: watermark={0} | Completed through: {1}' -f $watermark, (Format-GiftRadarHistoryClock $flow.history.completed_through))
        Write-Host ('  Last history poll: {0}' -f (Format-GiftRadarTime $flow.history.last_success_at))
        $registryTime = 'unknown'
        if ($null -ne $flow.registry_epoch -and $flow.registry_epoch -gt 0) {
            $registryTime = [DateTimeOffset]::FromUnixTimeSeconds([long]$flow.registry_epoch).ToLocalTime().ToString('yyyy-MM-dd HH:mm:ss')
        }
        Write-Host ('REGISTRY: {0} | Offers observed: {1}' -f $registryTime, (Format-GiftRadarTime $flow.offers_observed_at))
        Write-Host ('NATIVE OUTCOMES: enabled in liquidity worker | Controls pending: {0}' -f $flow.controls_pending)
    } else { Write-Host 'LIQUIDITY / HISTORY / OFFERS: unavailable' -ForegroundColor Yellow }
    Write-Host ''
    Write-Host 'LEGACY SOURCES - FROZEN RESEARCH HISTORY PRESERVED' -ForegroundColor DarkGray
    Write-Host '  Telegram marketplace: PAUSED | Telegram watcher: PAUSED' -ForegroundColor DarkGray
    Write-Host '  Portals: PAUSED | Tonnel: PAUSED | Fragment: PAUSED' -ForegroundColor DarkGray
    Write-Host '  Legacy ask ML / Flip / sales research: PAUSED | TONAPI: PAUSED' -ForegroundColor DarkGray
    $botColor = if ($Data.AlertBot.status -eq 'ONLINE') { 'Green' } else { 'Yellow' }
    Write-Host ('ALERT BOT: {0} | GETGEMS ONLY | Exact listing links | PAPER ONLY' -f $Data.AlertBot.status) -ForegroundColor $botColor
}

function Write-GiftRadarMonitor {
    param($Data, $Baseline, $LastSuccess, [DateTime]$Started, [int]$Interval)
    Write-Host 'GIFT RADAR - LIVE MONITOR' -ForegroundColor Cyan
    Write-Host ('Time: {0} | Started: {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Started.ToString('HH:mm:ss'))
    try {
        $diskFree = (Get-PSDrive -Name C -ErrorAction Stop).Free
        $diskColor = if ($diskFree -lt 10GB) { 'Red' } elseif ($diskFree -lt 40GB) { 'Yellow' } else { 'Green' }
        Write-Host ('DISK C: {0:N1} GB free' -f ($diskFree / 1GB)) -ForegroundColor $diskColor -NoNewline
        $backupStatusPath = Join-Path $PSScriptRoot '.local-runtime\disk-backup-status.json'
        if (Test-Path -LiteralPath $backupStatusPath) {
            $backupStatus = Get-Content -LiteralPath $backupStatusPath -Raw | ConvertFrom-Json
            $statusAge = ((Get-Date).ToUniversalTime() - [datetime]::Parse($backupStatus.checked_at).ToUniversalTime()).TotalMinutes
            $backupColor = if ($backupStatus.physical_phase -ne 'BASE_COPIED' -or $backupStatus.retention_status -notin @('OFFSITE_VERIFIED_CACHE_ONLY','VERIFIED_NEW_BASE_RETENTION') -or $backupStatus.offsite_status -eq 'CRITICAL' -or $statusAge -gt 30) { 'Yellow' } else { 'Green' }
            Write-Host (' | BACKUP: {0} | Offsite: {1} | Check age: {2:N0}m' -f $backupStatus.physical_phase, $backupStatus.offsite_status, $statusAge) -ForegroundColor $backupColor
        } else { Write-Host ' | BACKUP: status unknown' -ForegroundColor Yellow }
    } catch { Write-Host ' | DISK/BACKUP: unknown' -ForegroundColor Yellow }

    if ($Data.Online) {
        Write-Host 'API: ONLINE' -ForegroundColor Green -NoNewline
        if (-not $Data.Complete) { Write-Host ' | WARNING: some read endpoints unavailable' -ForegroundColor Yellow }
        else { Write-Host '' }
    }
    else { Write-Host 'API: OFFLINE | Retrying automatically; monitor stays open.' -ForegroundColor Red }
    if (@($Data.UnavailableEndpoints).Count -gt 0) {
        Write-Host ('Unavailable reads: {0}' -f ($Data.UnavailableEndpoints -join ', ')) -ForegroundColor Yellow
    }
    Write-Host ('Last successful update: {0}' -f (Format-GiftRadarTime $LastSuccess))
    if ($Data.GetgemsOnly) {
        Write-GiftRadarGetgemsProduct -Data $Data
        Write-Host ('Refresh: every {0}s | Ctrl+C closes ONLY this monitor.' -f $Interval) -ForegroundColor DarkGray
        return
    }
    if ($null -ne $Data.Learning) {
        $scopes = @($Data.Learning.scopes)
        $trained = 'unknown'
        $validated = 'unknown'
        if ($null -ne $Data.Learning.scopes) {
            $trained = @($scopes | Where-Object { $_.status -eq 'EXPERIMENTAL' -or $_.status -eq 'SHADOW_VALIDATED' }).Count
            $validated = @($scopes | Where-Object { $_.status -eq 'SHADOW_VALIDATED' }).Count
        }
        elseif ($null -ne $Data.Learning.last_completed) {
            $trained = $Data.Learning.last_completed.trained
            $validated = $Data.Learning.last_completed.validated
        }
        $historyState = if ($scopes.Count -gt 0 -and @($scopes | Where-Object { $_.status -ne 'INSUFFICIENT_HISTORY' }).Count -eq 0) { ' | INSUFFICIENT_HISTORY' } else { '' }
        $color = if (-not $Data.Learning.worker_alive) { 'Red' } elseif ($validated -gt 0) { 'Green' } else { 'Yellow' }
        Write-Host ('LEARNING: {0}{1} | Trained: {2} | Validated: {3} | PAPER ONLY' -f $Data.Learning.state, $historyState, $trained, $validated) -ForegroundColor $color
        if ($null -ne $Data.Learning.last_completed) {
            Write-Host ('  Counts from completed cycle: {0} | Current event: {1}' -f (Format-GiftRadarTime $Data.Learning.last_completed.recorded_at), (Format-GiftRadarTime $Data.Learning.recorded_at)) -ForegroundColor DarkGray
        }
    }
    else { Write-Host 'LEARNING: OFFLINE / not started | Collector continues independently.' -ForegroundColor Yellow }
    Write-Host ''
    foreach ($name in @('telegram', 'portals', 'tonnel', 'getgems')) {
        $item = $Data.Status.$name
        Write-Host ($name.ToUpperInvariant() + ': ') -NoNewline
        if (-not $Data.Online -or $null -eq $Data.Status) {
            Write-Host 'UNAVAILABLE' -ForegroundColor Red
            Write-Host '  Last run / heartbeat / freshness: unknown (API unavailable)' -ForegroundColor DarkGray
            Write-Host '  No cached status is treated as current.' -ForegroundColor DarkGray
            continue
        }
        $health = Get-GiftRadarCollectorHealth $item
        Write-Host $health.Label -ForegroundColor $health.Color -NoNewline
        Write-Host (' | worker={0} | scan=' -f $item.worker_state) -NoNewline
        $scan = if ($item.last_run_status) { ([string]$item.last_run_status).ToUpperInvariant() } else { 'UNKNOWN' }
        $scanColor = if ($scan -in @('FAILED', 'ERROR')) { 'Red' } elseif ($scan -in @('PARTIAL', 'UNKNOWN')) { 'Yellow' } else { 'Green' }
        Write-Host $scan -ForegroundColor $scanColor
        Write-Host ('  Last run: {0} | heartbeat: {1} | freshness: {2}' -f (Format-GiftRadarTime $item.last_run_ended_at), (Format-GiftRadarAge $item.heartbeat_age_seconds), (Format-GiftRadarAge $item.data_age_seconds))
        Write-Host ('  Observed: {0}' -f (Format-GiftRadarTime $item.last_data_observed_at)) -NoNewline
        # Partial scans are warnings, never proof of a complete market.
        if ($item.error_code -or $item.worker_error_code) {
            $code = if ($item.worker_error_code) { $item.worker_error_code } else { $item.error_code }
            $safeCode = ([string]$code) -replace '[^a-zA-Z0-9_-]', ''
            if ($safeCode.Length -gt 48) { $safeCode = $safeCode.Substring(0, 48) }
            Write-Host (' | note: ' + $safeCode) -ForegroundColor $scanColor
        }
        else { Write-Host '' }
    }
    Write-Host ''
    Write-Host 'DATASET (observations, not sales)' -ForegroundColor Cyan
    if ($null -ne $Data.Growth) {
        $count = [long]$Data.Growth.total_snapshots
        $delta = if ($null -ne $Baseline) { $count - [long]$Baseline } else { 0 }
        Write-Host ('Snapshots: {0} | Added since monitor start: {1:+0;-0;0}' -f $count.ToString('N0', [Globalization.CultureInfo]::InvariantCulture), $delta)
        if ($null -ne $Data.Growth.read_model_age_seconds) {
            $countColor = if ($Data.Growth.read_model_stale) { 'Yellow' } else { 'DarkGray' }
            Write-Host ('  Count as of: {0} | Read model age: {1:N0}s' -f (Format-GiftRadarTime $Data.Growth.as_of), $Data.Growth.read_model_age_seconds) -ForegroundColor $countColor
        }
        foreach ($row in @($Data.Growth.sources | Sort-Object source, currency)) {
            Write-Host ('  {0,-9} {1,-3} {2,8} snapshots | {3,6} unique listings' -f $row.source, $row.currency, ([long]$row.snapshots).ToString('N0', [Globalization.CultureInfo]::InvariantCulture), ([long]$row.unique_listings).ToString('N0', [Globalization.CultureInfo]::InvariantCulture))
        }
        if ($delta -lt 0) { Write-Host 'WARNING: snapshot counter decreased; baseline was not reset.' -ForegroundColor Yellow }
    }
    else { Write-Host 'Snapshots / growth: unavailable until API responds.' -ForegroundColor Red }
    Write-Host ''
    Write-Host 'SALES EVIDENCE (observed coverage only)' -ForegroundColor Cyan
    if ($null -ne $Data.Sales) {
        $saleState = $Data.Sales
        $numbers = @{}
        foreach ($field in @('confirmed_sales_count', 'confirmed_listing_executions', 'ambiguous_delistings', 'relisted_listings')) {
            $numbers[$field] = if ($null -ne $saleState.$field) { [string]$saleState.$field } else { 'unknown' }
        }
        Write-Host ('Confirmed: {0} | Listing executions: {1} | Ambiguous: {2} | Relisted: {3}' -f $numbers['confirmed_sales_count'], $numbers['confirmed_listing_executions'], $numbers['ambiguous_delistings'], $numbers['relisted_listings'])
        Write-Host ('Historical claims: {0} | New confirmed: {1} | Executions evidence: unavailable' -f $saleState.historical_last_sale_claims, $numbers['confirmed_sales_count']) -ForegroundColor Yellow
        $medianSale = if ($null -eq $saleState.median_time_to_sale_seconds) { 'unknown' } else { Format-GiftRadarAge $saleState.median_time_to_sale_seconds }
        $saleModel = if ($saleState.sale_model) { ([string]$saleState.sale_model) -replace '[^A-Z_]', '' } else { 'INSUFFICIENT_HISTORY' }
        $saleColor = if ($saleModel -eq 'SHADOW_VALIDATED') { 'Green' } else { 'Yellow' }
        Write-Host ('Median time-to-sale: {0} | Sale model: {1}' -f $medianSale, $saleModel) -ForegroundColor $saleColor
        $coverage = $saleState.coverage
        if ($null -ne $coverage) {
            $coveragePercent = if ($null -ne $coverage.coverage_fraction) { '{0:0.00}%' -f ([double]$coverage.coverage_fraction * 100) } else { 'unknown' }
            Write-Host ('Watcher coverage: {0}/{1} gifts ({2}) | Historical claims: {3}' -f $coverage.observed_unique_gifts, $coverage.known_verified_gifts, $coveragePercent, $saleState.historical_last_sale_claims) -ForegroundColor Yellow
            Write-Host ('Value polls: {0} | Owner polls: {1} | Last official poll: {2}' -f $saleState.provider_observations, $saleState.owner_observations, (Format-GiftRadarTime $saleState.latest_provider_observed_at))
        }
        if ($null -ne $saleState.sales_research) {
            Write-Host ('Sales research: {0} | Last audit: {1} | SHADOW ONLY' -f $saleState.sales_research.state, (Format-GiftRadarTime $saleState.sales_research.last_completed_at)) -ForegroundColor Yellow
        }
    }
    else { Write-Host 'Confirmed / executions / ambiguous / relisted: unknown | Sale model: unavailable' -ForegroundColor Yellow }
    if ($null -ne $Data.Getgems -and $Data.Getgems.enabled) {
        $gg = $Data.Getgems
        Write-Host ('GETGEMS EVIDENCE: {0} records | Provider SOLD: {1} | Verified scopes: {2}' -f $gg.records, $gg.provider_reported_sold, $gg.verified_scopes) -ForegroundColor Cyan
        Write-Host ('  Confirmed executions: {0} | Freshness: {1} | Partial coverage; provider reports are separate.' -f $gg.confirmed_executions, (Format-GiftRadarAge $gg.freshness_seconds)) -ForegroundColor Yellow
    }
    if ($null -ne $Data.CoverageV2) {
        $c = $Data.CoverageV2
        Write-Host ('COVERAGE: Verified {0} | Baseline {1} | >=2x {2} | >=1h {3} | >=6h {4}' -f $c.total_verified_gifts, $c.valueinfo_baseline_obtained, $c.checked_at_least_twice, $c.checked_after_1h, $c.checked_after_6h) -ForegroundColor Cyan
        if ($null -ne $c.read_cache) {
            Write-Host ('  As of: {0} | Status cache age: {1}' -f (Format-GiftRadarTime $c.as_of), (Format-GiftRadarAge $c.read_cache.age_seconds)) -ForegroundColor DarkGray
        }
        $highCoverage = if ($null -ne $c.high_priority_coverage_percent) { '{0:0.0}%' -f [double]$c.high_priority_coverage_percent } else { 'unknown' }
        Write-Host ('  Active covered: {0}/{1} | High-priority: {2} | New baselines/h: {3}' -f $c.active_listing_gifts_with_valueinfo, $c.active_listing_gifts, $highCoverage, $c.baseline_throughput_per_hour_last_6h)
    } else { Write-Host 'COVERAGE: unavailable' -ForegroundColor Yellow }
    if ($null -ne $Data.WatcherV2) {
        $w = $Data.WatcherV2
        $watchColor = if ($w.state -eq 'budget_exhausted') { 'Yellow' } else { 'Green' }
        Write-Host ('WATCHER: {0} | RPC {1}/{2} | Queue {3} | High {4} | Rotation {5}' -f $w.state, $w.rpc_used, $w.hourly_limit, $w.queue_size, $w.high_priority_queue, $w.rotation_queue) -ForegroundColor $watchColor
        Write-Host ('  Oldest due: {0} | Next poll: {1}' -f (Format-GiftRadarTime $w.oldest_due_item), (Format-GiftRadarTime $w.next_allowed_poll))
    } else { Write-Host 'WATCHER: queue unavailable' -ForegroundColor Yellow }
    if ($null -ne $Data.Identity) {
        $i = $Data.Identity
        $identityColor = if ($i.conflicts -gt 0) { 'Yellow' } else { 'Green' }
        Write-Host ('IDENTITY: Confirmed {0} | Probable {1} | Conflicts {2} | Multi-source active {3} | Fresh spreads {4}' -f $i.confirmed_mappings, $i.probable, $i.conflicts, $i.same_gift_multi_source_active, $i.fresh_simultaneous_same_gift_spreads) -ForegroundColor $identityColor
        if ($null -ne $i.read_cache) {
            Write-Host ('  As of: {0} | Status cache age: {1}' -f (Format-GiftRadarTime $i.as_of), (Format-GiftRadarAge $i.read_cache.age_seconds)) -ForegroundColor DarkGray
        }
    } else { Write-Host 'IDENTITY: unavailable' -ForegroundColor Yellow }
    if ($null -ne $Data.Fragment) {
        $fragmentColor = if ($Data.Fragment.stale -or $Data.Fragment.status -in @('BLOCKED', 'NETWORK_ERROR', 'NOT_STARTED')) { 'Red' } else { 'Yellow' }
        Write-Host ('FRAGMENT: {0} | Quote proxies: {1} | Historical claims: {2}' -f $Data.Fragment.status, $Data.Fragment.source_quote_proxies, $Data.Fragment.reported_historical_claims) -ForegroundColor $fragmentColor
        Write-Host '  Identity unverified: source observations excluded from canonical learning labels.' -ForegroundColor DarkGray
        if ($null -ne $Data.Fragment.source_proxy_research) {
            Write-Host ('  Ask-proxy research: {0} | Quotes: {1} | Sale probability: unknown' -f $Data.Fragment.source_proxy_research.status, $Data.Fragment.source_proxy_research.quote_count) -ForegroundColor Yellow
        }
    }
    else { Write-Host 'FRAGMENT: status unavailable | Existing collectors continue.' -ForegroundColor Yellow }
    if ($null -ne $Data.Tonapi) {
        $ta = $Data.Tonapi
        $taColor = if ($ta.status -eq 'SHADOW_RUNNING') { 'Green' } else { 'Yellow' }
        Write-Host ('TONAPI: {0} | SHADOW | Labels: 0' -f $ta.status) -ForegroundColor $taColor
        if ($null -ne $ta.checked_candidates) {
            # Sparse or null API counters are unknown, never an inferred zero.
            $tonapiCounts = @(
                (Format-GiftRadarCount $ta.checked_candidates)
                (Format-GiftRadarCount $ta.NFT_TRANSFER_VERIFIED)
                (Format-GiftRadarCount $ta.EXECUTION_VERIFIED)
                (Format-GiftRadarCount $ta.execution_prices_verified)
                (Format-GiftRadarCount $ta.metrics.requests_total)
                (Format-GiftRadarCount $ta.metrics.'429_total')
            )
            Write-Host ('  Checks: {0} | Transfers: {1} | Executions: {2} | Prices: {3} | Requests: {4} | 429: {5}' -f $tonapiCounts)
        }
    }
    Write-Host ''
    if ($null -ne $Data.Flip) {
        Write-Host ('FLIP: {0} | PAPER ONLY | No live execution' -f $Data.Flip.status) -ForegroundColor Yellow
        if ($null -ne $Data.Flip.cycle) {
            $fc = $Data.Flip.cycle
            Write-Host ('  Cycle: {0} | Decisions: {1} | Entries: {2} | Errors: {3}' -f (Format-GiftRadarTime $fc.at), (Format-GiftRadarCount $fc.decisions_saved), (Format-GiftRadarCount $fc.paper_entries), (Format-GiftRadarCount $fc.errors))
            if ($null -ne $fc.input_error_codes) {
                $safeCodes = @('DB_POOL_TIMEOUT','DB_STATEMENT_TIMEOUT','DB_LOCK_TIMEOUT','DB_CONNECTION_UNAVAILABLE','DB_READ_ERROR','INPUT_DEADLINE_EXCEEDED','INPUT_VALUE_INVALID','INPUT_TYPE_INVALID','INPUT_UNEXPECTED_ERROR')
                $parts = @($fc.input_error_codes.PSObject.Properties | Where-Object { $_.Name -in $safeCodes } | ForEach-Object { '{0}={1}' -f $_.Name, (Format-GiftRadarCount $_.Value) })
                if ($parts.Count -gt 0) { Write-Host ('  Input failures: {0}' -f ($parts -join ', ')) -ForegroundColor Yellow }
            }
            Write-Host '  Bounded rotating sample; ask outcomes are proxies. Aesthetic premium: INSUFFICIENT_HISTORY' -ForegroundColor DarkGray
        }
    }
    if ($null -ne $Data.AlertBot) {
        $ab = $Data.AlertBot
        $abColor = if ($ab.status -eq 'ONLINE') { 'Green' } else { 'Yellow' }
        Write-Host ('ALERT BOT: {0} | PRIVATE | PAPER ONLY' -f $ab.status) -ForegroundColor $abColor
        Write-Host ('  Sent 24h: {0} | Pending outcomes: {1} | Delivery failures: {2} | Suppressed today: {3}' -f (Format-GiftRadarCount $ab.sent_24h), (Format-GiftRadarCount $ab.pending_outcomes), (Format-GiftRadarCount $ab.delivery_failures), (Format-GiftRadarCount $ab.suppressed_today))
    }
    else { Write-Host 'ALERT BOT: unavailable | PRIVATE | PAPER ONLY' -ForegroundColor Yellow }
    if ($null -ne $Data.GetgemsFlow -and $Data.GetgemsFlow.status -ne 'NOT_STARTED') {
        $flow = $Data.GetgemsFlow
        Write-Host ''
        Write-Host ('GETGEMS LIQUIDITY: {0} | PAPER ONLY | Policy: {1}' -f $flow.status, $flow.policy_status) -ForegroundColor Cyan
        Write-Host ('  Collection/currency groups: {0} | Provider SOLD rows: {1} | Decisions: {2} | Watch: {3}' -f $flow.provider_collection_currency_groups, $flow.sales_rows, $flow.decisions, $flow.watch)
        Write-Host ('  Cutoff: {0} | {1} | Provider reports, not independent executions' -f $flow.cutoff, $flow.economic_status) -ForegroundColor Yellow
    }
    Write-Host ('Refresh: every {0}s | Ctrl+C closes ONLY this monitor.' -f $Interval) -ForegroundColor DarkGray
}

# Dot-sourcing exposes functions to the launcher and smoke tests only.
if ($MyInvocation.InvocationName -eq '.') { return }
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath($PSScriptRoot)
$mutex = New-Object Threading.Mutex($false, (Get-GiftRadarMonitorMutexName $workspacePath))
$ownsMutex = $false
try {
    try { $ownsMutex = $mutex.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $ownsMutex = $true }
    if (-not $ownsMutex) {
        # Protect direct -NoExit -File invocations from leaving a second shell.
        $mutex.Dispose()
        [Environment]::Exit(0)
    }
    try {
        $Host.UI.RawUI.WindowTitle = 'Gift Radar - Live Monitor'
        $raw = $Host.UI.RawUI
        $size = $raw.WindowSize
        $size.Width = [Math]::Min(104, $raw.MaxPhysicalWindowSize.Width)
        $size.Height = [Math]::Min(48, $raw.MaxPhysicalWindowSize.Height)
        $buffer = $raw.BufferSize
        $buffer.Width = [Math]::Max($buffer.Width, $size.Width)
        $buffer.Height = [Math]::Max($buffer.Height, $size.Height)
        $raw.BufferSize = $buffer
        $raw.WindowSize = $size
    }
    catch { } # Windows Terminal can manage the size itself.
    $baseline = $null
    $lastSuccess = $null
    $started = Get-Date
    do {
        $cycle = [Diagnostics.Stopwatch]::StartNew()
        $data = Get-GiftRadarMonitorData $ApiBase
        if ($null -ne $data.Growth -and $null -eq $baseline) { $baseline = [long]$data.Growth.total_snapshots }
        if ($data.Complete) { $lastSuccess = [DateTimeOffset]::Now }
        if (-not $NoClear) { Clear-Host }
        Write-GiftRadarMonitor -Data $data -Baseline $baseline -LastSuccess $lastSuccess -Started $started -Interval $RefreshSeconds
        if ($Once) { break }
        $remaining = [Math]::Max(0, $RefreshSeconds * 1000 - [int]$cycle.ElapsedMilliseconds)
        if ($remaining -gt 0) { Start-Sleep -Milliseconds $remaining }
    } while ($true)
}
finally {
    if ($ownsMutex) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
    # Explicit host exit closes a -NoExit window after Ctrl+C, too.
    if (-not $Once) { $Host.SetShouldExit(0) }
}
