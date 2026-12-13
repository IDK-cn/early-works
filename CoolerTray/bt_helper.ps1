param(
  [string]$Mode = 'list',
  [string]$Address = '',
  [string]$ServiceUuid = '',
  [string]$CharUuid = '',
  [string]$HexPayload = ''
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

function Out-Json {
  param([Parameter(ValueFromPipeline = $true)][object]$o)
  process { $o | ConvertTo-Json -Compress -Depth 6 }
}

# ---- WMI monitor classification (no WinRT needed) ----
if ($Mode -eq 'wmi') {
  $basic = @(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBasicDisplayParams -ErrorAction SilentlyContinue)
  $conn  = @(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorConnectionParams -ErrorAction SilentlyContinue)
  $ids   = @(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorID -ErrorAction SilentlyContinue)
  $rows = @()
  foreach ($b in $basic) {
    $vot = -1; $name = ''
    $c = @($conn | Where-Object { $_.InstanceName -eq $b.InstanceName })[0]
    if ($c -ne $null) { $vot = [int64]$c.VideoOutputTechnology }
    $i = @($ids | Where-Object { $_.InstanceName -eq $b.InstanceName })[0]
    if ($i -ne $null -and $i.UserFriendlyName -ne $null) {
      $name = (@($i.UserFriendlyName | Where-Object { $_ -ne 0 } | ForEach-Object { [char]$_ }) -join '')
    }
    $internal = ($vot -eq 2147483648 -or $vot -eq 7 -or $vot -eq 12 -or $vot -eq 13)
    $rows += @{ name = $name; active = [bool]$b.Active; vot = $vot; internal = $internal }
  }
  $ext = 0
  foreach ($r in $rows) { if ($r.active -and (-not $r.internal)) { $ext = $ext + 1 } }
  @{ monitors = $rows; externalActive = ($ext -gt 0); wmiEmpty = ($basic.Count -eq 0) } | Out-Json
  exit 0
}

try {
  Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null
  $null = [Windows.Devices.Enumeration.DeviceInformation, Windows.Devices.Enumeration, ContentType = WindowsRuntime]
  $null = [Windows.Devices.Enumeration.DeviceInformationCollection, Windows.Devices.Enumeration, ContentType = WindowsRuntime]
  $null = [Windows.Devices.Bluetooth.BluetoothLEDevice, Windows.Devices.Bluetooth, ContentType = WindowsRuntime]
  $null = [Windows.Devices.Bluetooth.BluetoothDevice, Windows.Devices.Bluetooth, ContentType = WindowsRuntime]
  $null = [Windows.Devices.Bluetooth.BluetoothCacheMode, Windows.Devices.Bluetooth, ContentType = WindowsRuntime]
  $null = [Windows.Devices.Bluetooth.GenericAttributeProfile.GattSession, Windows.Devices.Bluetooth.GenericAttributeProfile, ContentType = WindowsRuntime]
  $null = [Windows.Devices.Bluetooth.GenericAttributeProfile.GattDeviceServicesResult, Windows.Devices.Bluetooth.GenericAttributeProfile, ContentType = WindowsRuntime]
  $null = [Windows.Devices.Bluetooth.GenericAttributeProfile.GattCharacteristicsResult, Windows.Devices.Bluetooth.GenericAttributeProfile, ContentType = WindowsRuntime]
  $null = [Windows.Devices.Bluetooth.GenericAttributeProfile.GattCommunicationStatus, Windows.Devices.Bluetooth.GenericAttributeProfile, ContentType = WindowsRuntime]
  $null = [Windows.Devices.Bluetooth.Rfcomm.RfcommDeviceServicesResult, Windows.Devices.Bluetooth.Rfcomm, ContentType = WindowsRuntime]
  $null = [Windows.Storage.Streams.DataWriter, Windows.Storage.Streams, ContentType = WindowsRuntime]

  $asTaskOp = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
  $asTaskAct = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' })[0]

  function AwaitOp([object]$op, [type]$t) {
    $m = $asTaskOp.MakeGenericMethod($t)
    $task = $m.Invoke($null, @($op))
    if (-not $task.Wait(20000)) { throw 'WinRT op timeout' }
    return $task.Result
  }
  function AwaitAct([object]$act) {
    $task = $asTaskAct.Invoke($null, @($act))
    if (-not $task.Wait(20000)) { throw 'WinRT act timeout' }
  }
  function Get-Prop([object]$p, [string]$k) {
    try { foreach ($kv in $p) { if ($kv.Key -eq $k) { return $kv.Value } } } catch {}
    return ''
  }
  function Norm-Mac([string]$s) {
    if ([string]::IsNullOrWhiteSpace($s)) { return '' }
    return (($s -replace '[^0-9A-Fa-f]', '').ToUpper())
  }

  function Get-PairedList {
    $props = [string[]]@('System.ItemNameDisplay','System.Devices.Aep.IsConnected','System.Devices.Aep.DeviceAddress')
    $selC = [Windows.Devices.Bluetooth.BluetoothDevice]::GetDeviceSelector()
    $selL = [Windows.Devices.Bluetooth.BluetoothLEDevice]::GetDeviceSelector()
    $col = @()
    try { $col += @(AwaitOp ([Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync($selC, $props)) ([Windows.Devices.Enumeration.DeviceInformationCollection])) } catch {}
    try { $col += @(AwaitOp ([Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync($selL, $props)) ([Windows.Devices.Enumeration.DeviceInformationCollection])) } catch {}
    $list = @()
    $seen = @{}
    foreach ($d in $col) {
      $p = $d.Properties
      $name = $d.Name
      $ind = [string](Get-Prop $p 'System.ItemNameDisplay')
      if ($ind -ne '') { $name = $ind }
      $c = Get-Prop $p 'System.Devices.Aep.IsConnected'
      $conn = ($c -is [bool]) -and [bool]$c
      $mac = Norm-Mac ([string](Get-Prop $p 'System.Devices.Aep.DeviceAddress'))
      if ($mac -eq '') { $m = [regex]::Match($d.Id, '(?i)([0-9A-F]{12})$'); if ($m.Success) { $mac = $m.Groups[1].Value.ToUpper() } }
      if ($mac -eq '' -or $seen.ContainsKey($mac)) { continue }
      $seen[$mac] = $true
      $list += @{ name = $name; id = $d.Id; mac = $mac; connected = $conn }
    }
    return $list
  }

  switch ($Mode) {
    'list' {
      $out = @{ devices = @(Get-PairedList); ok = $true }
      Out-Json $out
    }
    'connect' {
      $mac = Norm-Mac $Address
      if ($mac.Length -ne 12) { throw 'bad address' }
      $addr = [Convert]::ToUInt64($mac, 16)
      $triggered = $false
      $cerr = ''
      try {
        $ble = AwaitOp ([Windows.Devices.Bluetooth.BluetoothLEDevice]::FromBluetoothAddressAsync($addr)) ([Windows.Devices.Bluetooth.BluetoothLEDevice])
        if ($ble -ne $null) {
          $null = AwaitOp ($ble.GetGattServicesAsync([Windows.Devices.Bluetooth.BluetoothCacheMode]::Uncached)) ([Windows.Devices.Bluetooth.GenericAttributeProfile.GattDeviceServicesResult])
          try {
            $sid = AwaitOp ([Windows.Devices.Bluetooth.GenericAttributeProfile.GattSession]::FromDeviceIdAsync($ble.BluetoothDeviceId)) ([Windows.Devices.Bluetooth.GenericAttributeProfile.GattSession])
            if ($sid -ne $null) { $sid.MaintainConnection = $true }
          } catch {}
          $triggered = $true
        }
      } catch { $cerr = $_.Exception.Message }
      if (-not $triggered) {
        try {
          $cl = AwaitOp ([Windows.Devices.Bluetooth.BluetoothDevice]::FromBluetoothAddressAsync($addr)) ([Windows.Devices.Bluetooth.BluetoothDevice])
          if ($cl -ne $null) {
            $null = AwaitOp ($cl.GetRfcommServicesAsync()) ([Windows.Devices.Bluetooth.Rfcomm.RfcommDeviceServicesResult])
            $triggered = $true
          }
        } catch { $cerr = $_.Exception.Message }
      }
      $now = $false; $name = ''
      for ($i = 0; $i -lt 3 -and (-not $now); $i++) {
        Start-Sleep -Milliseconds 900
        $t2 = @((Get-PairedList) | Where-Object { $_.mac -eq $mac })[0]
        if ($t2 -ne $null) { $now = [bool]$t2.connected; $name = [string]$t2.name }
      }
      @{ ok = $triggered; connected = $now; mac = $mac; name = $name; err = $cerr } | Out-Json
    }
    'send' {
      $mac = Norm-Mac $Address
      if ($mac.Length -ne 12) { throw 'bad address' }
      $addr = [Convert]::ToUInt64($mac, 16)
      $ble = AwaitOp ([Windows.Devices.Bluetooth.BluetoothLEDevice]::FromBluetoothAddressAsync($addr)) ([Windows.Devices.Bluetooth.BluetoothLEDevice])
      if ($ble -eq $null) { throw 'LE device not available' }
      $svcU = [Guid]$ServiceUuid
      $chrU = [Guid]$CharUuid
      $gcs = [Windows.Devices.Bluetooth.GenericAttributeProfile.GattCommunicationStatus]
      $svcs = AwaitOp ($ble.GetGattServicesForUuidAsync($svcU)) ([Windows.Devices.Bluetooth.GenericAttributeProfile.GattDeviceServicesResult])
      if ($svcs.Status -ne $gcs::Success -or $svcs.Services.Count -eq 0) { throw ('service not found: ' + $ServiceUuid) }
      $svc = $svcs.Services[0]
      $chrs = AwaitOp ($svc.GetCharacteristicsForUuidAsync($chrU)) ([Windows.Devices.Bluetooth.GenericAttributeProfile.GattCharacteristicsResult])
      if ($chrs.Status -ne $gcs::Success -or $chrs.Characteristics.Count -eq 0) { throw ('characteristic not found: ' + $CharUuid) }
      $chr = $chrs.Characteristics[0]
      $hex = ($HexPayload -replace '[^0-9A-Fa-f]', '')
      if ($hex.Length -eq 0 -or ($hex.Length % 2) -ne 0) { throw 'bad hex payload' }
      $n = [int]($hex.Length / 2)
      $bytes = New-Object byte[] $n
      for ($i = 0; $i -lt $n; $i++) { $bytes[$i] = [Convert]::ToByte($hex.Substring($i * 2, 2), 16) }
      $writer = New-Object Windows.Storage.Streams.DataWriter
      $writer.WriteBytes([byte[]]$bytes)
      $buf = $writer.DetachBuffer()
      $st = AwaitOp ($chr.WriteValueAsync($buf)) ([Windows.Devices.Bluetooth.GenericAttributeProfile.GattCommunicationStatus])
      @{ ok = ($st -eq $gcs::Success); status = [int]$st } | Out-Json
    }
    default { throw ('unknown mode: ' + $Mode) }
  }
} catch {
  @{ error = ($_.Exception.Message) } | Out-Json
  exit 0
}
