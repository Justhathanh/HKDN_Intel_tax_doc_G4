param(
    [Parameter(Mandatory=$true)][string]$EnvFile
)
$ErrorActionPreference = "Stop"
$path = (Resolve-Path -LiteralPath $EnvFile).Path
if ([IO.Path]::GetFileName($path) -ne ".env") { throw "Use the private .env file, never .env.example." }
$id = (Read-Host "Google OAuth Client ID").Trim()
$secure = Read-Host "Google OAuth Client Secret (hidden)" -AsSecureString
$secret = [Net.NetworkCredential]::new("", $secure).Password
if ($id -notmatch '^[a-zA-Z0-9._-]+\.apps\.googleusercontent\.com$' -or $secret -notmatch '^[a-zA-Z0-9._-]+$') {
    throw "Invalid client ID or secret format."
}
$lines = [IO.File]::ReadAllLines($path)
$keyLine = $lines | Where-Object { $_ -match '^GOOGLE_OAUTH_ENCRYPTION_KEY=[A-Za-z0-9_-]{43}=$' } | Select-Object -First 1
if ($keyLine) {
    $key = $keyLine.Substring("GOOGLE_OAUTH_ENCRYPTION_KEY=".Length)
} else {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $key = [Convert]::ToBase64String($bytes).Replace("+", "-").Replace("/", "_")
}
$values = [ordered]@{
    GOOGLE_OAUTH_CLIENT_ID = $id
    GOOGLE_OAUTH_CLIENT_SECRET = $secret
    GOOGLE_OAUTH_REDIRECT_URI = "http://localhost:5173/exports"
    GOOGLE_OAUTH_ENCRYPTION_KEY = $key
    GOOGLE_SHEETS_MOCK = "0"
}
$kept = @($lines | Where-Object {
    $name = ($_ -split "=",2)[0].Trim()
    -not $values.Contains($name)
})
$newLines = @($kept) + @($values.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" })
[IO.File]::WriteAllLines($path, [string[]]$newLines, [Text.UTF8Encoding]::new($false))
$secret = $null
$secure.Dispose()
Write-Host "OAuth configuration saved privately. Restart the API to apply it."
