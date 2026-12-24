<#
.SYNOPSIS
    Phase 9 Stage 3C authenticated API smoke test & regression verification script.

.DESCRIPTION
    Safely verifies Stage 3C post-migration behavior against the running local stack
    without persisting or printing passwords, JWT tokens, cookies, or PII.
    - Verifies unauthenticated access returns HTTP 401 on admin evaluation routes.
    - Optionally verifies employee access returns HTTP 403 on admin evaluation routes.
    - Prompts securely for the existing admin password (Read-Host -AsSecureString).
    - Authenticates via POST /api/v1/auth/login (keeps JWT strictly in memory).
    - Lists registered evaluation datasets and executes one offline knowledge evaluation.
    - Verifies idempotent replay, all 10 knowledge cases, persisted results, and all 4 analytics endpoints.
    - Verifies read-only regression endpoints (users, documents, conversations, operations, approvals, research).
    - Verifies post-smoke DB table counts, zero llm_usage_events without live LLM calls, and preserved disposable DBs.
#>

[CmdletBinding()]
param(
    [string]$BaseUrl = "http://127.0.0.1:8001/api/v1",
    [string]$AdminEmail = "admin@example.com",
    [string]$EmployeeEmail = "",
    [switch]$CheckEmployeeForbidden
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$results = New-Object System.Collections.Generic.List[object]

function Add-CheckResult {
    param(
        [string]$Check,
        [bool]$Passed,
        [string]$Detail
    )
    $status = if ($Passed) { "PASS" } else { "FAIL" }
    $script:results.Add([pscustomobject]@{
        Check  = $Check
        Result = $status
        Detail = $Detail
    }) | Out-Null
    Write-Output ("[{0}] {1}: {2}" -f $status, $Check, $Detail)
}

function Convert-SecureStringToPlain {
    param([Parameter(Mandatory = $true)][System.Security.SecureString]$SecureValue)
    $bstr = [IntPtr]::Zero
    try {
        $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecureValue)
        return [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    }
    finally {
        if ($bstr -ne [IntPtr]::Zero) {
            [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        }
    }
}

function Invoke-ApiJson {
    param(
        [Parameter(Mandatory = $true)][string]$Method,
        [Parameter(Mandatory = $true)][string]$Url,
        [hashtable]$Headers = @{},
        [string]$BodyJson = "",
        [Microsoft.PowerShell.Commands.WebRequestSession]$WebSession = $null,
        [int]$TimeoutSec = 20
    )
    $params = @{
        Uri             = $Url
        Method          = $Method
        UseBasicParsing = $true
        TimeoutSec      = $TimeoutSec
    }
    if ($Headers.Count -gt 0) {
        $params["Headers"] = $Headers
    }
    if ($BodyJson -ne "") {
        $params["ContentType"] = "application/json"
        $params["Body"] = $BodyJson
    }
    if ($null -ne $WebSession) {
        $params["WebSession"] = $WebSession
    }

    try {
        $resp = Invoke-WebRequest @params
        $parsed = $null
        if ($resp.Content) {
            $parsed = $resp.Content | ConvertFrom-Json
        }
        return @{
            StatusCode = [int]$resp.StatusCode
            Data       = $parsed
            ErrorText  = ""
        }
    }
    catch [System.Net.WebException] {
        $webResp = $_.Exception.Response
        if ($null -ne $webResp) {
            $code = [int]$webResp.StatusCode
            $errDetail = ""
            try {
                $stream = $webResp.GetResponseStream()
                if ($null -ne $stream) {
                    $reader = New-Object System.IO.StreamReader($stream)
                    $raw = $reader.ReadToEnd()
                    $reader.Dispose()
                    if ($raw) {
                        $errObj = $raw | ConvertFrom-Json -ErrorAction SilentlyContinue
                        if ($null -ne $errObj -and $null -ne $errObj.detail) {
                            $errDetail = [string]$errObj.detail
                        }
                    }
                }
            }
            catch {
                $errDetail = "http_error"
            }
            return @{
                StatusCode = $code
                Data       = $null
                ErrorText  = $errDetail
            }
        }
        throw
    }
}

Write-Output "=== Phase 9 Stage 3C Verification (Sanitized Output) ==="
Write-Output ("Target API: {0}" -f $BaseUrl)

# 1. Health & Readiness sanity
$health = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/health"
$readiness = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/readiness"
Add-CheckResult -Check "GET /health" -Passed ($health.StatusCode -eq 200 -and $health.Data.status -eq "healthy") -Detail ("HTTP {0} status={1}" -f $health.StatusCode, $health.Data.status)
Add-CheckResult -Check "GET /readiness" -Passed ($readiness.StatusCode -eq 200) -Detail ("HTTP {0} status={1} primary={2} fallback={3}" -f $readiness.StatusCode, $readiness.Data.status, $readiness.Data.primary_configured, $readiness.Data.fallback_configured)

# 2. Unauthenticated 401 checks
$unauthEndpoints = @(
    @{ Method = "GET";  Path = "/evaluations/datasets"; Body = "" },
    @{ Method = "GET";  Path = "/evaluations/runs"; Body = "" },
    @{ Method = "POST"; Path = "/evaluations/runs"; Body = '{"dataset_name":"copilot_knowledge_eval"}' },
    @{ Method = "GET";  Path = "/evaluations/analytics/overview"; Body = "" },
    @{ Method = "GET";  Path = "/evaluations/analytics/llm-usage"; Body = "" },
    @{ Method = "GET";  Path = "/evaluations/analytics/rag-quality"; Body = "" },
    @{ Method = "GET";  Path = "/evaluations/analytics/agent-performance"; Body = "" }
)
foreach ($ep in $unauthEndpoints) {
    $r = Invoke-ApiJson -Method $ep.Method -Url "$BaseUrl$($ep.Path)" -BodyJson $ep.Body
    Add-CheckResult -Check ("Unauth {0} {1}" -f $ep.Method, $ep.Path) -Passed ($r.StatusCode -eq 401) -Detail ("HTTP {0}" -f $r.StatusCode)
}

# 3. Optional employee 403 RBAC check
if ($CheckEmployeeForbidden -and [string]::IsNullOrWhiteSpace($EmployeeEmail)) {
    $EmployeeEmail = Read-Host "Optional employee email for HTTP 403 check (leave blank to skip)"
}
if (-not [string]::IsNullOrWhiteSpace($EmployeeEmail)) {
    $empSecure = Read-Host ("Enter password for employee account ({0})" -f $EmployeeEmail) -AsSecureString
    $empPlain = ""
    $empLoginBody = ""
    $empHeaders = @{}
    $empSession = New-Object Microsoft.PowerShell.Commands.WebRequestSession
    try {
        $empPlain = Convert-SecureStringToPlain -SecureValue $empSecure
        $empLoginBody = (@{ email = $EmployeeEmail; password = $empPlain } | ConvertTo-Json -Compress)
        $empLogin = Invoke-ApiJson -Method "POST" -Url "$BaseUrl/auth/login" -BodyJson $empLoginBody -WebSession $empSession -TimeoutSec 30
        if ($empLogin.StatusCode -eq 200 -and $null -ne $empLogin.Data.access_token) {
            $empHeaders = @{ Authorization = ("Bearer {0}" -f $empLogin.Data.access_token) }
            $empRole = [string]$empLogin.Data.user.role
            Add-CheckResult -Check "Employee Login" -Passed ($empRole -eq "employee") -Detail ("HTTP 200 role={0}" -f $empRole)
            foreach ($ep in $unauthEndpoints[0..3]) {
                $er = Invoke-ApiJson -Method $ep.Method -Url "$BaseUrl$($ep.Path)" -Headers $empHeaders -BodyJson $ep.Body
                Add-CheckResult -Check ("Employee RBAC {0} {1}" -f $ep.Method, $ep.Path) -Passed ($er.StatusCode -eq 403) -Detail ("HTTP {0}" -f $er.StatusCode)
            }
            $empDocs = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/documents" -Headers $empHeaders
            Add-CheckResult -Check "Employee Regression GET /documents" -Passed ($empDocs.StatusCode -eq 200 -and [int]$empDocs.Data.total -eq 2) -Detail ("HTTP {0} total={1}" -f $empDocs.StatusCode, $empDocs.Data.total)
            $empConvs = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/conversations" -Headers $empHeaders
            Add-CheckResult -Check "Employee Regression GET /conversations" -Passed ($empConvs.StatusCode -eq 200 -and [int]$empConvs.Data.total -eq 3) -Detail ("HTTP {0} total={1}" -f $empConvs.StatusCode, $empConvs.Data.total)
            # Best-effort revoke employee session
            try {
                $csrfCookie = $empSession.Cookies.GetCookies([uri]$BaseUrl) | Where-Object { $_.Name -like "*csrf*" } | Select-Object -First 1
                if ($null -ne $csrfCookie) {
                    $logoutHeaders = @{ "X-CSRF-Token" = $csrfCookie.Value }
                    Invoke-ApiJson -Method "POST" -Url "$BaseUrl/auth/logout" -Headers $logoutHeaders -WebSession $empSession | Out-Null
                }
            } catch {}
        }
        else {
            Add-CheckResult -Check "Employee Login" -Passed $false -Detail ("HTTP {0} ({1})" -f $empLogin.StatusCode, $empLogin.ErrorText)
        }
    }
    finally {
        $empPlain = ""
        $empLoginBody = ""
        $empHeaders = @{}
        if ($null -ne $empSecure) { $empSecure.Dispose() }
    }
}

# 4. Secure admin authentication (memory-only)
$adminSecure = Read-Host ("Enter current password for {0}" -f $AdminEmail) -AsSecureString
$adminPlain = ""
$adminLoginBody = ""
$adminHeaders = @{}
$adminSession = New-Object Microsoft.PowerShell.Commands.WebRequestSession

try {
    $adminPlain = Convert-SecureStringToPlain -SecureValue $adminSecure
    $adminLoginBody = (@{ email = $AdminEmail; password = $adminPlain } | ConvertTo-Json -Compress)
    $loginResp = Invoke-ApiJson -Method "POST" -Url "$BaseUrl/auth/login" -BodyJson $adminLoginBody -WebSession $adminSession -TimeoutSec 30
}
finally {
    $adminPlain = ""
    $adminLoginBody = ""
    if ($null -ne $adminSecure) { $adminSecure.Dispose() }
}

if ($loginResp.StatusCode -ne 200 -or $null -eq $loginResp.Data -or -not $loginResp.Data.access_token) {
    Add-CheckResult -Check "Admin Login" -Passed $false -Detail ("HTTP {0} ({1})" -f $loginResp.StatusCode, $loginResp.ErrorText)
    Write-Output "Aborting remaining checks because admin authentication failed."
    exit 1
}

try {
    $adminHeaders = @{ Authorization = ("Bearer {0}" -f $loginResp.Data.access_token) }
    $adminRole = [string]$loginResp.Data.user.role
    Add-CheckResult -Check "Admin Login" -Passed ($adminRole -eq "admin") -Detail ("HTTP 200 role={0}" -f $adminRole)

    # 5. List datasets
    $dsResp = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/evaluations/datasets" -Headers $adminHeaders
    $dsOk = ($dsResp.StatusCode -eq 200 -and $dsResp.Data.total -eq 4 -and $dsResp.Data.data_origin -eq "synthetic_fixture")
    Add-CheckResult -Check "GET /evaluations/datasets" -Passed $dsOk -Detail ("HTTP {0} total={1} origin={2}" -f $dsResp.StatusCode, $dsResp.Data.total, $dsResp.Data.data_origin)
    if ($null -ne $dsResp.Data -and $null -ne $dsResp.Data.items) {
        $dsResp.Data.items | Select-Object name,version,category,case_count,checksum_sha256 | Format-Table -AutoSize
    }

    # 6. Start offline knowledge evaluation run + idempotency replay
    $idemKey = "stage3c-smoke-knowledge-" + (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
    $runPayload = @{
        dataset_name       = "copilot_knowledge_eval"
        category           = "knowledge"
        k_values           = @(3, 5, 10)
        min_case_pass_rate = 0.90
        idempotency_key    = $idemKey
        execute_async      = $true
    } | ConvertTo-Json -Compress

    $create1 = Invoke-ApiJson -Method "POST" -Url "$BaseUrl/evaluations/runs" -Headers $adminHeaders -BodyJson $runPayload -TimeoutSec 25
    $runId = if ($null -ne $create1.Data) { [string]$create1.Data.id } else { "" }
    $c1Status = if ($null -ne $create1.Data) { [string]$create1.Data.status } else { $create1.ErrorText }
    $create1Ok = (($create1.StatusCode -in @(201, 202)) -and -not [string]::IsNullOrWhiteSpace($runId))
    Add-CheckResult -Check "POST /evaluations/runs (knowledge)" -Passed $create1Ok -Detail ("HTTP {0} run_id={1} status={2}" -f $create1.StatusCode, $runId, $c1Status)

    $create2 = Invoke-ApiJson -Method "POST" -Url "$BaseUrl/evaluations/runs" -Headers $adminHeaders -BodyJson $runPayload -TimeoutSec 25
    $c2Id = if ($null -ne $create2.Data) { [string]$create2.Data.id } else { "" }
    $replayOk = ($create2.StatusCode -eq 200 -and $c2Id -ne "" -and $c2Id -eq $runId)
    Add-CheckResult -Check "POST /evaluations/runs (idempotent replay)" -Passed $replayOk -Detail ("HTTP {0} same_run_id={1}" -f $create2.StatusCode, ($c2Id -ne "" -and $c2Id -eq $runId))

    # Poll run completion (up to 45s)
    $finalRun = $null
    if ($runId -ne "") {
        for ($i = 0; $i -lt 45; $i++) {
            $poll = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/evaluations/runs/$runId" -Headers $adminHeaders
            $finalRun = $poll.Data
            if ($null -ne $finalRun -and $finalRun.status -in @("completed", "failed", "cancelled")) {
                break
            }
            Start-Sleep -Seconds 1
        }
    }

    $runDoneOk = (
        $null -ne $finalRun -and
        $finalRun.status -eq "completed" -and
        $finalRun.total_cases -eq 10 -and
        $finalRun.data_origin -eq "synthetic_fixture" -and
        $null -eq $finalRun.total_tokens -and
        $null -eq $finalRun.estimated_cost_usd -and
        $finalRun.langfuse_exported -eq $false
    )
    Add-CheckResult -Check "GET /evaluations/runs/{id} (offline completion)" -Passed $runDoneOk -Detail ("status={0} cases={1}/{2} pass_rate={3} mode={4} origin={5} tokens={6} cost={7} langfuse={8}" -f $finalRun.status, $finalRun.passed_cases, $finalRun.total_cases, $finalRun.case_pass_rate, $finalRun.eval_mode, $finalRun.data_origin, $(if ($null -eq $finalRun.total_tokens) { "null" } else { $finalRun.total_tokens }), $(if ($null -eq $finalRun.estimated_cost_usd) { "null" } else { $finalRun.estimated_cost_usd }), $finalRun.langfuse_exported)

    if ($null -ne $finalRun -and $null -ne $finalRun.summary_metrics) {
        Write-Output "=== Knowledge Run Summary Metrics ==="
        $finalRun.summary_metrics | Select-Object metric_name,tier,evaluated_count,mean_value,pass_rate,threshold,threshold_passed | Format-Table -AutoSize
    }

    # 7. List runs & paginate all case results
    $runsList = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/evaluations/runs?limit=20&offset=0" -Headers $adminHeaders
    $hasRunInList = ($runsList.StatusCode -eq 200 -and (@($runsList.Data.items | Where-Object { $_.id -eq $runId }).Count -eq 1))
    Add-CheckResult -Check "GET /evaluations/runs" -Passed $hasRunInList -Detail ("HTTP {0} total={1}" -f $runsList.StatusCode, $runsList.Data.total)

    $allResultItems = New-Object System.Collections.Generic.List[object]
    $resOffset = 0
    $resTotal = 0
    do {
        $resPage = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/evaluations/runs/$runId/results?limit=100&offset=$resOffset" -Headers $adminHeaders
        if ($resPage.StatusCode -ne 200) { break }
        $resTotal = [int]$resPage.Data.total
        foreach ($it in $resPage.Data.items) {
            $allResultItems.Add($it) | Out-Null
        }
        $resOffset += 100
    } while ($allResultItems.Count -lt $resTotal -and $resPage.Data.items.Count -gt 0)

    $distinctCases = @($allResultItems | Select-Object -ExpandProperty case_identifier -Unique)
    $resOk = ($allResultItems.Count -gt 0 -and $allResultItems.Count -eq $resTotal -and $distinctCases.Count -eq 10)
    Add-CheckResult -Check "GET /evaluations/runs/{id}/results" -Passed $resOk -Detail ("total_metric_rows={0} distinct_cases={1}" -f $resTotal, $distinctCases.Count)

    Write-Output "=== Persisted Result Breakdown by Case (Sanitized) ==="
    $allResultItems | Group-Object case_identifier | Sort-Object Name | ForEach-Object {
        $passedMetrics = @($_.Group | Where-Object { $_.pass_fail -eq $true }).Count
        $failedMetrics = @($_.Group | Where-Object { $_.pass_fail -eq $false }).Count
        [pscustomobject]@{
            case_identifier = $_.Name
            metrics_total   = $_.Count
            passed          = $passedMetrics
            failed          = $failedMetrics
        }
    } | Format-Table -AutoSize

    # 8. All 4 Analytics endpoints
    $ov = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/evaluations/analytics/overview" -Headers $adminHeaders
    $ovOk = ($ov.StatusCode -eq 200 -and $ov.Data.total_eval_runs -ge 1 -and $ov.Data.live_data_origin -eq "live_production_telemetry" -and $ov.Data.eval_data_origin -eq "synthetic_fixture")
    Add-CheckResult -Check "GET /evaluations/analytics/overview" -Passed $ovOk -Detail ("HTTP {0} agent_runs={1} eval_runs={2}/{3} latest_eval_pass_rate={4} physical_llm={5}" -f $ov.StatusCode, $ov.Data.total_runs, $ov.Data.completed_eval_runs, $ov.Data.total_eval_runs, $ov.Data.latest_eval_pass_rate, $ov.Data.physical_llm_attempts)

    $lu = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/evaluations/analytics/llm-usage" -Headers $adminHeaders
    $luOk = ($lu.StatusCode -eq 200 -and $lu.Data.data_origin -eq "live_production_telemetry")
    Add-CheckResult -Check "GET /evaluations/analytics/llm-usage" -Passed $luOk -Detail ("HTTP {0} origin={1} physical_attempts={2} known_tokens={3} known_cost={4}" -f $lu.StatusCode, $lu.Data.data_origin, $lu.Data.physical_attempts, $(if ($null -eq $lu.Data.known_total_tokens) { "null" } else { $lu.Data.known_total_tokens }), $(if ($null -eq $lu.Data.known_cost_usd) { "null" } else { $lu.Data.known_cost_usd }))

    $rq = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/evaluations/analytics/rag-quality" -Headers $adminHeaders
    $rqOk = ($rq.StatusCode -eq 200 -and $rq.Data.synthetic_evaluation.dataset_name -eq "copilot_knowledge_eval" -and $rq.Data.synthetic_evaluation.data_origin -eq "synthetic_fixture" -and $rq.Data.live_runtime_retrieval.data_origin -eq "live_production_telemetry")
    Add-CheckResult -Check "GET /evaluations/analytics/rag-quality" -Passed $rqOk -Detail ("HTTP {0} synth_dataset={1} synth_pass_rate={2} live_knowledge_runs={3}" -f $rq.StatusCode, $rq.Data.synthetic_evaluation.dataset_name, $rq.Data.synthetic_evaluation.case_pass_rate, $rq.Data.live_runtime_retrieval.total_knowledge_runs)

    $ap = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/evaluations/analytics/agent-performance" -Headers $adminHeaders
    $apOk = ($ap.StatusCode -eq 200 -and $ap.Data.data_origin -eq "live_production_telemetry")
    Add-CheckResult -Check "GET /evaluations/analytics/agent-performance" -Passed $apOk -Detail ("HTTP {0} intents={1} tools={2} approvals={3} research={4}" -f $ap.StatusCode, @($ap.Data.by_intent).Count, @($ap.Data.tool_metrics).Count, ($ap.Data.approval_status_counts | ConvertTo-Json -Compress), ($ap.Data.research_status_counts | ConvertTo-Json -Compress))

    # 9. Section 13 read-only regression checks (no paid LLM calls, no document reprocessing)
    $me = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/users/me" -Headers $adminHeaders
    Add-CheckResult -Check "Regression GET /users/me" -Passed ($me.StatusCode -eq 200 -and $me.Data.role -eq "admin" -and $me.Data.is_active -eq $true) -Detail ("HTTP {0} role={1} active={2}" -f $me.StatusCode, $me.Data.role, $me.Data.is_active)

    $regEndpoints = @(
        @{ Path = "/documents";           MinTotal = 0 },
        @{ Path = "/conversations";       MinTotal = 0 },
        @{ Path = "/operations/customers"; MinTotal = 10 },
        @{ Path = "/operations/orders";    MinTotal = 20 },
        @{ Path = "/operations/invoices";  MinTotal = 20 },
        @{ Path = "/operations/tickets";   MinTotal = 8 },
        @{ Path = "/approvals";           MinTotal = 0 },
        @{ Path = "/research";            MinTotal = 0 }
    )
    foreach ($ep in $regEndpoints) {
        $rr = Invoke-ApiJson -Method "GET" -Url "$BaseUrl$($ep.Path)" -Headers $adminHeaders
        $totalVal = if ($null -ne $rr.Data -and $null -ne $rr.Data.total) { [int]$rr.Data.total } else { -1 }
        $itemsCount = if ($null -ne $rr.Data -and $null -ne $rr.Data.items) { @($rr.Data.items).Count } else { -1 }
        $ok = ($rr.StatusCode -eq 200 -and $totalVal -ge $ep.MinTotal)
        Add-CheckResult -Check ("Regression GET {0}" -f $ep.Path) -Passed $ok -Detail ("HTTP {0} total={1} page_items={2}" -f $rr.StatusCode, $totalVal, $itemsCount)
    }

    # Check document statuses cleanly without printing document text/filenames
    $docsResp = Invoke-ApiJson -Method "GET" -Url "$BaseUrl/documents" -Headers $adminHeaders
    if ($docsResp.StatusCode -eq 200 -and $null -ne $docsResp.Data.items) {
        if (@($docsResp.Data.items).Count -eq 0) {
            Write-Output "Admin GET /documents returned 0 owner-scoped docs (DB has 2 completed employee-owned docs, 106 chunks)."
        } else {
            $docSummary = ($docsResp.Data.items | ForEach-Object { "{0}:status={1},chunks={2}" -f $_.id, $_.processing_status, $_.chunk_count }) -join "; "
            Write-Output ("Document statuses (sanitized): {0}" -f $docSummary)
        }
    }
}
finally {
    $adminHeaders = @{}
    $loginResp = $null
    try {
        $csrfCookie = $adminSession.Cookies.GetCookies([uri]$BaseUrl) | Where-Object { $_.Name -like "*csrf*" } | Select-Object -First 1
        if ($null -ne $csrfCookie) {
            Invoke-ApiJson -Method "POST" -Url "$BaseUrl/auth/logout" -Headers @{ "X-CSRF-Token" = $csrfCookie.Value } -WebSession $adminSession | Out-Null
        }
    } catch {}
}

# 10. Post-smoke DB & container verification (completing task-1811 state verification)
Write-Output "=== Post-Smoke Container & DB Verification ==="
docker compose ps
$py = @'
import json
from sqlalchemy import create_engine, text
from app.core.config import get_settings

engine = create_engine(get_settings().sync_database_url)
with engine.connect() as conn:
    db_name = conn.execute(text("SELECT current_database()")).scalar_one()
    rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    counts = {}
    for t in (
        "users","documents","document_chunks","conversations","agent_runs",
        "customers","orders","invoices","support_tickets","approval_requests",
        "research_reports","checkpoints","evaluation_datasets","evaluation_cases",
        "evaluation_runs","evaluation_results","llm_usage_events"
    ):
        counts[t] = conn.execute(text(f'SELECT COUNT(*) FROM "{t}"')).scalar_one()
    dbs = [r[0] for r in conn.execute(text("SELECT datname FROM pg_database WHERE datname LIKE 'copilot_restore%' ORDER BY datname")).fetchall()]
print(json.dumps({"db": db_name, "alembic_version": rev, "counts": counts, "disposable_dbs": dbs}, indent=2))
'@
$b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($py))
$dbJsonRaw = docker compose exec -T backend python -c "import base64; exec(base64.b64decode('$b64').decode())"
Write-Output $dbJsonRaw
$dbState = $dbJsonRaw | ConvertFrom-Json
$dbOk = (
    $dbState.db -eq "copilot_db" -and
    $dbState.alembic_version -eq "0009_eval_observability" -and
    $dbState.counts.users -eq 2 -and
    $dbState.counts.documents -eq 2 -and
    $dbState.counts.document_chunks -eq 106 -and
    $dbState.counts.conversations -eq 3 -and
    $dbState.counts.agent_runs -eq 10 -and
    $dbState.counts.orders -eq 20 -and
    $dbState.counts.checkpoints -eq 179 -and
    $dbState.counts.evaluation_datasets -eq 4 -and
    $dbState.counts.evaluation_cases -eq 44 -and
    $dbState.counts.evaluation_runs -ge 1 -and
    $dbState.counts.evaluation_results -ge 10 -and
    $dbState.counts.llm_usage_events -eq 0 -and
    ($dbState.disposable_dbs -contains "copilot_restore_verify_phase9_20261223t154435z") -and
    ($dbState.disposable_dbs -contains "copilot_restore_verify_phase9_20261223t154800z")
)
Add-CheckResult -Check "Post-Smoke DB Preservation & Disposable DBs" -Passed $dbOk -Detail ("rev={0} eval_runs={1} eval_results={2} llm_usage_events={3} disposable_dbs={4}" -f $dbState.alembic_version, $dbState.counts.evaluation_runs, $dbState.counts.evaluation_results, $dbState.counts.llm_usage_events, $dbState.disposable_dbs.Count)

Write-Output "=== Final Stage 3C Smoke Summary ==="
$results | Format-Table -AutoSize
$failedCount = @($results | Where-Object { $_.Result -eq "FAIL" }).Count
Write-Output ("TOTAL_CHECKS={0} FAILED_CHECKS={1}" -f $results.Count, $failedCount)
if ($failedCount -gt 0) {
    exit 1
}
exit 0
