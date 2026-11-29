[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$BackupDirectory,
    [string]$RestoredMediaDirectory,
    [switch]$Record
)

$ErrorActionPreference = 'Stop'
$wavName = '^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.wav$'

function Get-OrdinaryEntry {
    param([string]$Path, [bool]$Directory)
    $entry = Get-Item -LiteralPath $Path -Force
    if (($entry -is [System.IO.DirectoryInfo]) -ne $Directory -or
        $entry.Attributes.HasFlag([System.IO.FileAttributes]::ReparsePoint)) {
        throw '备份目录及归档文件必须使用普通路径。'
    }
    return $entry
}

function Get-FileRecord {
    param([System.IO.FileInfo]$File)
    $algorithm = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($File.FullName)
        try {
            $hash = [System.BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-', '')
        } finally {
            $stream.Dispose()
        }
    } finally {
        $algorithm.Dispose()
    }
    return [ordered]@{
        name = $File.Name
        bytes = $File.Length
        sha256 = $hash
    }
}

if ($Record -and $RestoredMediaDirectory) {
    throw '请在备份记录生成后校验恢复目录。'
}
$backup = Get-OrdinaryEntry -Path $BackupDirectory -Directory $true
$archive = Get-OrdinaryEntry -Path (Join-Path $backup.FullName 'database.dump') -Directory $false
if ($archive.Length -eq 0) {
    throw 'PostgreSQL 归档为空。'
}
$mediaPath = if ($RestoredMediaDirectory) { $RestoredMediaDirectory } else { Join-Path $backup.FullName 'media' }
$media = Get-OrdinaryEntry -Path $mediaPath -Directory $true
$files = @(Get-ChildItem -LiteralPath $media.FullName -Force | Sort-Object Name | ForEach-Object {
    if ($_.Name -cnotmatch $wavName -or $_ -isnot [System.IO.FileInfo] -or
        $_.Attributes.HasFlag([System.IO.FileAttributes]::ReparsePoint)) {
        throw '媒体快照目录须只包含常规的任务 WAV 文件。'
    }
    Get-FileRecord -File $_
})
$snapshot = [ordered]@{
    version = 1
    database = Get-FileRecord -File $archive
    media = $files
}
$json = $snapshot | ConvertTo-Json -Depth 5 -Compress
$manifest = Join-Path $backup.FullName 'manifest.json'
if ($Record) {
    $stream = [System.IO.File]::Open($manifest, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write)
    try {
        $data = [System.Text.Encoding]::UTF8.GetBytes($json)
        $stream.Write($data, 0, $data.Length)
    } finally {
        $stream.Dispose()
    }
    $mode = 'recorded'
} else {
    $saved = Get-OrdinaryEntry -Path $manifest -Directory $false
    if ([System.IO.File]::ReadAllText($saved.FullName) -cne $json) {
        throw '归档或 WAV 文件与备份清单不一致。'
    }
    $mode = 'verified'
}
[ordered]@{status = $mode; wav_files = $files.Count} | ConvertTo-Json -Compress
