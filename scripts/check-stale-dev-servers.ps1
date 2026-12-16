# Finds leftover processes holding the dev ports before `npm run dev` starts
# fresh servers, and offers to kill them (Enter = yes).
#
# This repo's dev servers (`vite --host 0.0.0.0`, `uvicorn --reload --host
# 0.0.0.0`) are easy to orphan on Windows: closing a terminal, a crashed
# reload cycle, or a previous Claude Code chat's own tooling can all leave
# one running in the background. An orphan keeps answering requests with
# its own (possibly outdated) code -- or makes every request hang -- while a
# freshly started server on the same port silently fails to bind; see
# docs/development.md's "stale uvicorn --reload worker" note for the full
# failure mode.
#
# Non-interactive runs (stdin redirected, e.g. CI or an AI tool's shell)
# only warn and never kill.

$portChecks = @(
    [pscustomobject]@{ Port = 5173; Label = "frontend (vite)" }
    [pscustomobject]@{ Port = 8010; Label = "backend (uvicorn)" }
)

function Get-ProcessInfo([int]$ProcessId) {
    Get-CimInstance Win32_Process -Filter "ProcessId=$ProcessId" -ErrorAction SilentlyContinue
}

# PIDs of this script and its ancestors (powershell <- cmd <- npm <- terminal):
# never offered for killing.
function Get-OwnChainPids {
    $chain = @{}
    $current = $PID
    while ($current -and -not $chain.ContainsKey($current)) {
        $chain[$current] = $true
        $info = Get-ProcessInfo $current
        $current = if ($info) { [int]$info.ParentProcessId } else { 0 }
    }
    $chain
}

# Every process that holds a socket on the port in ANY state: an orphan with
# only Established/CloseWait sockets still makes requests hang. When the
# owning PID is already dead (a dead `uvicorn --reload` supervisor), its
# `multiprocessing.spawn` child is the real holder -- found through the
# `parent_pid=<dead pid>` in its command line.
function Get-PortHolders([int]$Port, $OwnChain) {
    $holders = @{}
    $conns = Get-NetTCPConnection -LocalPort $Port -ErrorAction SilentlyContinue
    foreach ($ownerPid in ($conns | Select-Object -ExpandProperty OwningProcess -Unique)) {
        if ($ownerPid -le 4 -or $OwnChain.ContainsKey([int]$ownerPid)) { continue }
        $proc = Get-ProcessInfo $ownerPid
        if ($proc) {
            $holders[[int]$ownerPid] = $proc
            continue
        }
        $children = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -match "parent_pid=$ownerPid\b" }
        foreach ($child in $children) {
            $holders[[int]$child.ProcessId] = $child
        }
    }
    $holders.Values
}

$ownChain = Get-OwnChainPids
$stale = @()   # @{ Check; Proc }
foreach ($check in $portChecks) {
    foreach ($proc in (Get-PortHolders $check.Port $ownChain)) {
        $stale += [pscustomobject]@{ Check = $check; Proc = $proc }
    }
}

if (-not $stale) {
    $portList = ($portChecks | ForEach-Object { $_.Port }) -join ', '
    Write-Host "No stale dev server found on ports $portList." -ForegroundColor Green
    exit 0
}

foreach ($item in $stale) {
    Write-Host ""
    Write-Host "Port $($item.Check.Port) ($($item.Check.Label)) is already in use:" -ForegroundColor Yellow
    Write-Host "  PID $($item.Proc.ProcessId), started $($item.Proc.CreationDate)" -ForegroundColor Yellow
    Write-Host "  $($item.Proc.CommandLine)" -ForegroundColor Yellow
}
Write-Host ""
Write-Host "It will keep answering requests with its own (possibly outdated) code, or hang them, instead of the fresh server." -ForegroundColor Yellow

if ([Console]::IsInputRedirected) {
    Write-Host "Non-interactive run: not killing anything. Close it first ('Stop-Process -Id <pid> -Force') for a clean run." -ForegroundColor Yellow
    exit 0
}

$answer = Read-Host "Kill the process(es) above and continue? [Enter = yes, n = no]"
if ($answer -match '^\s*(n|no|н|нет)\s*$') {
    Write-Host "Left running. Starting anyway -- expect port conflicts." -ForegroundColor Yellow
    exit 0
}

foreach ($item in $stale) {
    # /T: take the process tree too -- killing only a uvicorn reloader leaves
    # its spawned worker (and the socket) behind.
    & taskkill.exe /PID $item.Proc.ProcessId /T /F *> $null
}

# The OS can take a moment to release the sockets.
$stillHeld = $false
for ($i = 0; $i -lt 10; $i++) {
    $stillHeld = $false
    foreach ($check in $portChecks) {
        if (Get-PortHolders $check.Port $ownChain) { $stillHeld = $true }
    }
    if (-not $stillHeld) { break }
    Start-Sleep -Milliseconds 500
}

if ($stillHeld) {
    Write-Host "Some ports are still held after the kill (see docs/development.md's stale-uvicorn-worker note). Starting anyway." -ForegroundColor Red
} else {
    Write-Host "Ports are free." -ForegroundColor Green
}

exit 0
