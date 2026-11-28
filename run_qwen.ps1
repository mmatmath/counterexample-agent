# Contest run where every test comes from Qwen-written tools (no manual/ generators).
# Usage (PowerShell, in this folder):
#   $env:QWEN_API_KEY = "<team key>"     # stays in this terminal only
#   .\run_qwen.ps1                       # all tasks
#   .\run_qwen.ps1 -Tasks "4,1"          # selected tasks
# Results go to work-qwen\ (separate from the manual baseline in work\),
# the ZIP to submissions\qwen-<time>.zip. Nothing is sent to the platform.
param(
    [string]$Tasks = "",
    [int]$Budget = 90,
    [int]$MaxInput = 300000,
    [switch]$TargetedOnly
)
$ErrorActionPreference = "Stop"
$env:AGENT_WORK = "work-qwen"
$env:LLM_MAX_INPUT = "$MaxInput"
New-Item -ItemType Directory -Force work-qwen | Out-Null

python -m agent ping
if ($LASTEXITCODE -ne 0) { Write-Host "Qwen is not reachable, stopping."; exit 1 }

$argsList = @("-m", "agent", "run", "--tools", "llm", "--budget", "$Budget")
if ($Tasks) { $argsList += @("--tasks", $Tasks) }
if ($TargetedOnly) { $argsList += @("--targeted-only") }
python @argsList 2>&1 | Tee-Object -FilePath "work-qwen\run-$(Get-Date -Format 'yyyyMMdd-HHmmss').log" -Append

python -m agent pack --out "submissions\qwen-$(Get-Date -Format 'yyyyMMdd-HHmmss').zip"
Write-Host "Token usage log: work-qwen\llm_log.jsonl"
