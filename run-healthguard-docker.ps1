$ErrorActionPreference = 'Stop'

$docker = (Get-Command docker.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
if (-not $docker) {
    $installPaths = @(
        (Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe')
        (Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\resources\bin\docker.exe')
    )
    $docker = $installPaths | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (-not $docker) {
    throw 'Docker CLI was not found. Install Docker Desktop and open a new PowerShell window.'
}

$engine = & $docker info --format '{{.OSType}}'
if ($LASTEXITCODE -ne 0 -or $engine -ne 'linux') {
    throw 'Open Docker Desktop and make sure the Linux engine is running.'
}

$envFile = Join-Path $PSScriptRoot '.env'
if (-not (Test-Path -LiteralPath $envFile)) {
    $template = Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot '.env.example')
    $random = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $template = [regex]::Replace(
            $template,
            '(?m)^(HEALTHGUARD_(?:POSTGRES_PASSWORD|DB_PASSWORD|JWT_SECRET|AI_KEY|CAMERA_CODE))=\r?$',
            {
                param($match)
                $bytes = New-Object byte[] 24
                $random.GetBytes($bytes)
                $hex = [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
                return "$($match.Groups[1].Value)=$hex"
            }
        )
    }
    finally {
        $random.Dispose()
    }
    [IO.File]::WriteAllText($envFile, $template, [Text.UTF8Encoding]::new($false))
}

Push-Location $PSScriptRoot
try {
    & $docker compose up --build --detach --wait
    if ($LASTEXITCODE -ne 0) {
        throw 'HealthGuard did not start. Check the output above or run docker compose logs --tail 100.'
    }
    & $docker compose ps
}
finally {
    Pop-Location
}
