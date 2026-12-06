# CPU / 主板温度兜底探针（Windows ACPI 热区）
# psutil 在 Windows 上通常拿不到温度；ACPI 热区至少能给出一个可解释的机箱/主板温度。
$ErrorActionPreference = 'Stop'
try {
    $zones = @(Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction Stop)
    $values = @()
    foreach ($z in $zones) {
        try {
            $c = [math]::Round(([double]$z.CurrentTemperature / 10.0) - 273.15, 1)
            if ($c -gt -20 -and $c -lt 150) { $values += $c }
        } catch { }
    }
    if ($values.Count -gt 0) {
        $max = ($values | Measure-Object -Maximum).Maximum
        [pscustomobject]@{
            ok = $true; source = 'acpi'; temp = [double]$max; zones = $values; error = ''
        } | ConvertTo-Json -Compress
    } else {
        [pscustomobject]@{
            ok = $false; source = 'acpi'; temp = $null; zones = @(); error = 'thermal zone returned no valid value'
        } | ConvertTo-Json -Compress
    }
} catch {
    $msg = $_.Exception.Message
    $err = $msg
    if ($msg -match 'Access|denied|权限|拒绝') { $err = 'permission_denied' }
    [pscustomobject]@{
        ok = $false; source = 'acpi'; temp = $null; zones = @(); error = $err
    } | ConvertTo-Json -Compress
}
