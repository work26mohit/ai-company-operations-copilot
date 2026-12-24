<#
.SYNOPSIS
Standardized fail-closed test runner for AI Company Operations Copilot.
Loads ONLY .env.test, enforces PostgreSQL/Redis/storage isolation, avoids paid external API calls,
and executes suites sequentially for constrained host resources.
#>
param(
    [ValidateSet("all", "lint", "unit", "integration", "security", "isolation", "typecheck", "frontend")]
    [string]$Suite = "all",
    [switch]$SkipMigrate
)

$ErrorActionPreference = "Stop"

$envTestPath = Join-Path (Get-Location) ".env.test"
if (-not (Test-Path $envTestPath)) {
    throw "Missing .env.test. Run 'powershell -ExecutionPolicy Bypass -File scripts/setup-test-isolation.ps1' first (never uses .env)."
}

$testVars = @{}
foreach ($line in Get-Content $envTestPath) {
    $trimmed = $line.Trim()
    if (-not $trimmed -or $trimmed.StartsWith("#")) { continue }
    $idx = $trimmed.IndexOf("=")
    if ($idx -lt 1) { continue }
    $k = $trimmed.Substring(0, $idx).Trim()
    $v = $trimmed.Substring($idx + 1).Trim()
    $testVars[$k] = $v
}

foreach ($required in @("TEST_DATABASE_URL", "TEST_REDIS_URL", "TEST_REDIS_NAMESPACE", "TEST_DATA_DIR")) {
    if (-not $testVars.ContainsKey($required) -or [string]::IsNullOrWhiteSpace($testVars[$required])) {
        throw "Required isolation variable '$required' is missing from .env.test."
    }
}

if ($testVars["TEST_DATABASE_URL"] -match '/copilot_db([/?]|$)' -or $testVars["TEST_DATABASE_URL"] -match '://copilot:') {
    throw "SAFETY ABORT: TEST_DATABASE_URL points at development DB or role."
}
if ($testVars["TEST_DATABASE_URL"] -notmatch 'copilot_test_runner:.*@.*/copilot_test([/?]|$)') {
    throw "SAFETY ABORT: TEST_DATABASE_URL must target copilot_test as copilot_test_runner."
}
if ($testVars["TEST_REDIS_URL"] -notmatch '^redis(s)?://[^/]+/[1-9]\d*$') {
    throw "SAFETY ABORT: TEST_REDIS_URL must specify an explicit non-zero Redis DB index (e.g. '/1')."
}
if ($testVars["TEST_DATA_DIR"] -match '^(/app/data|\.?/data)$') {
    throw "SAFETY ABORT: TEST_DATA_DIR cannot point at development storage."
}

$expectedDb = if ($testVars.ContainsKey("TEST_EXPECTED_DATABASE") -and $testVars["TEST_EXPECTED_DATABASE"]) { $testVars["TEST_EXPECTED_DATABASE"] } else { "copilot_test" }
$expectedRole = if ($testVars.ContainsKey("TEST_EXPECTED_DB_ROLE") -and $testVars["TEST_EXPECTED_DB_ROLE"]) { $testVars["TEST_EXPECTED_DB_ROLE"] } else { "copilot_test_runner" }

$execArgs = @(
    "-e", "APP_ENV=test",
    "-e", ("TEST_DATABASE_URL=" + $testVars["TEST_DATABASE_URL"]),
    "-e", ("TEST_REDIS_URL=" + $testVars["TEST_REDIS_URL"]),
    "-e", ("TEST_REDIS_NAMESPACE=" + $testVars["TEST_REDIS_NAMESPACE"]),
    "-e", ("TEST_DATA_DIR=" + $testVars["TEST_DATA_DIR"]),
    "-e", ("TEST_EXPECTED_DATABASE=" + $expectedDb),
    "-e", ("TEST_EXPECTED_DB_ROLE=" + $expectedRole),
    "-e", "GEMINI_API_KEY=",
    "-e", "GROQ_API_KEY=",
    "-e", "TAVILY_API_KEY=",
    "-e", "LLM_PREWARM_ON_STARTUP=false"
)

function Invoke-IsolatedBackend {
    param([string[]]$Command)
    $full = @("compose", "exec", "-T") + $execArgs + @("backend") + $Command
    & docker @full
    if ($LASTEXITCODE -ne 0) {
        throw "Backend command failed: $($Command -join ' ')"
    }
}

if ($Suite -in @("all", "lint")) {
    Write-Host "==> Running Ruff lint..."
    Invoke-IsolatedBackend @("ruff", "check", "app", "tests")
}

if ($Suite -in @("all", "unit")) {
    Write-Host "==> Running backend unit tests..."
    Invoke-IsolatedBackend @("pytest", "tests/unit", "-v")
}

if (-not $SkipMigrate -and $Suite -in @("all", "integration", "security", "isolation")) {
    Write-Host "==> Applying Alembic migrations to isolated copilot_test..."
    Invoke-IsolatedBackend @("alembic", "-x", "test=1", "upgrade", "head")
}

if ($Suite -in @("all", "isolation")) {
    Write-Host "==> Running test isolation regression suite..."
    Invoke-IsolatedBackend @("pytest", "tests/security/test_database_isolation.py", "-v")
}

if ($Suite -in @("all", "integration")) {
    Write-Host "==> Running backend integration tests..."
    Invoke-IsolatedBackend @("pytest", "tests/integration", "-v")
}

if ($Suite -in @("all", "security")) {
    Write-Host "==> Running backend security tests..."
    Invoke-IsolatedBackend @("pytest", "tests/security", "-v")
}

if ($Suite -in @("all", "typecheck")) {
    Write-Host "==> Running strict Mypy in isolated 1536m container..."
    docker run --rm --memory 1536m --cpus 2.0 -w /app ai-company-operations-copilot-backend:latest mypy app tests
    if ($LASTEXITCODE -ne 0) {
        throw "Mypy failed!"
    }
}

if ($Suite -in @("all", "frontend")) {
    Write-Host "==> Running frontend typecheck, Vitest, and production build..."
    Push-Location frontend
    try {
        npm run typecheck
        if ($LASTEXITCODE -ne 0) { throw "Frontend typecheck failed!" }
        npm test -- --run
        if ($LASTEXITCODE -ne 0) { throw "Frontend Vitest failed!" }
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "Frontend build failed!" }
    } finally {
        Pop-Location
    }
}

Write-Host "ALL SELECTED TEST SUITES PASSED UNDER ISOLATED CONFIGURATION."
