[CmdletBinding()]
param(
    [Parameter(Mandatory, Position=0)][uri[]]$Uri,
    [string]$Directory,
    [string]$Out,
    [ValidatePattern('^[A-Fa-f0-9]{64}$')][string]$Sha256
)
$ErrorActionPreference = 'Stop'
if ($Sha256 -and $Uri.Count -ne 1) {throw 'SHA256 applies to one URL only'}
if ($Out -and $Uri.Count -ne 1) { throw '-Out applies to one URL only' }
if ($Out -and ($Out -ne [IO.Path]::GetFileName($Out) -or $Out -in '.', '..')) {
    throw '-Out must be a file name'
}
$config = Join-Path $PSScriptRoot '..\runtime\aria2.conf'
$auth = Get-Content -LiteralPath $config | Where-Object { $_ -match '^rpc-secret=' }
if (!$auth) { throw 'Run python start.py first' }
$token = 'token:' + $auth.Substring(11)
if (!$Directory) { $Directory = Join-Path $HOME 'Downloads' }
foreach ($url in $Uri) {
    if (!$url.IsAbsoluteUri -or $url.Scheme -notin 'http', 'https', 'ftp', 'sftp') {
        throw 'An absolute HTTP(S), FTP or SFTP URL is required'
    }
    $options = @{}
    $options.dir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Directory)
    if ($Out) { $options.out = $Out }
    $folder = $options.dir
    $env:RANGE_NAME = $Out
    $env:RANGE_SHA = $Sha256
    try {
        $ticket = & python -B -X utf8 "$PSScriptRoot\..\engine\queue_worker.py" submit $url.AbsoluteUri $folder
        if ($LASTEXITCODE -ne 0) {throw 'Range submission failed'}
    } finally {
        $env:RANGE_NAME = $null
        $env:RANGE_SHA = $null
    }
    if ($ticket -like 'range-*') {
        $ticket
        continue
    }
    if ($Sha256) { $options.checksum = 'sha-256=' + $Sha256 }
    $request = @{ jsonrpc = '2.0'; id = 'download'; method = 'aria2.addUri'; params = @($token, @($url.AbsoluteUri), $options) }
    $result = Invoke-RestMethod -Uri 'http://127.0.0.1:6800/jsonrpc' -Method Post -ContentType 'application/json; charset=utf-8' -Body ($request | ConvertTo-Json -Depth 5 -Compress)
    if ($result.error) { throw $result.error.message }
    $result.result
}
