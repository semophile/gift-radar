"""PowerShell 5.1 native product view excludes paused legacy endpoint warnings."""

import os
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell 5.1 monitor")
def test_native_monitor_reads_only_product_endpoints_and_renders_paused(tmp_path):
    monitor = (Path(__file__).resolve().parents[1] / "watch.ps1").as_posix()
    script = tmp_path / "monitor-smoke.ps1"
    script.write_text(
        f". '{monitor}'\n"
        + r"""
$script:calls = @()
function Invoke-RestMethod {
    param($Uri, $Method, $TimeoutSec, $ErrorAction)
    $script:calls += $Uri
    if ($Uri -like '*/health') { return [pscustomobject]@{product_mode='getgems_only'} }
    if ($Uri -like '*/research/collector-status') {
        $source = [pscustomobject]@{
            worker_alive=$true;worker_state='waiting';data_stale=$false;data_age_seconds=3
        }
        return [pscustomobject]@{getgems=$source}
    }
    if ($Uri -like '*/getgems/status') {
        return [pscustomobject]@{records=100;provider_reported_sold=12}
    }
    if ($Uri -like '*/getgems/liquidity/status') {
        return [pscustomobject]@{
            status='SHADOW_RUNNING';age_seconds=2;decisions=20;watch=0
            signal_funnel=@{total_evaluated=40}
            history=@{watermark='2026-10-20T10:00:00Z'};controls_pending=$false
        }
    }
    if ($Uri -like '*/alerts/status') { return [pscustomobject]@{status='ONLINE'} }
    throw 'UNEXPECTED_ENDPOINT'
}
$data = Get-GiftRadarMonitorData 'http://127.0.0.1:8000'
if (-not $data.Complete) { throw 'PRODUCT_NOT_COMPLETE' }
$source = [pscustomobject]@{paused=$true;worker_alive=$false;data_stale=$true}
$paused = Get-GiftRadarCollectorHealth $source
if ($paused.Label -ne 'PAUSED') { throw 'PAUSED_RENDERED_AS_ERROR' }
$now = Get-Date
Write-GiftRadarMonitor -Data $data -Baseline 0 -LastSuccess $now -Started $now -Interval 30
Write-Output ('CALLS:' + ($script:calls -join ','))
""",
        encoding="utf-8-sig",
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-File", str(script)],
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    output = result.stdout.decode(errors="replace")
    assert "PRODUCT: GETGEMS ONLY" in output
    assert "GETGEMS: OK" in output
    assert "Telegram marketplace: PAUSED" in output
    assert "Portals: PAUSED | Tonnel: PAUSED | Fragment: PAUSED" in output
    assert "some read endpoints unavailable" not in output
    assert "/coverage" not in output
    assert "/learning/status" not in output
    assert "/fragment/status" not in output
