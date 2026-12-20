<#
.SYNOPSIS
Interactive setup script for parakeet-batch on Windows.
Safe to re-run; asks before every install or download.
Use -DryRun or -Check to inspect what is missing without modifying anything.
#>
[CmdletBinding()]
param(
    [switch]$Yes,
    [switch]$DryRun,
    [switch]$Check,
    [switch]$WithUiDev,
    [switch]$NoModel,
    [string]$Model = "parakeet-unified-en-0.6b-q8_0",
    [switch]$SkipEngine,
    [switch]$Help
)

$ErrorActionPreference = "Stop"

if ($Help) {
    Write-Host @"
Usage: .\setup.ps1 [options]

Checks for required tools and, after asking, sets up parakeet-batch.

Options:
  -Yes         Answer yes to install/download prompts
  -DryRun      Print what would be checked and run without changing anything
  -Check       Alias for -DryRun
  -WithUiDev   Also check/install Node.js (20+) and pnpm for editing web/
  -NoModel     Skip offering to download a default GGUF model
  -Model ID    Catalog model ID to offer (default: parakeet-unified-en-0.6b-q8_0)
  -SkipEngine  Skip checking/fetching the prebuilt transcribe.cpp library
  -Help        Show this help and exit
"@
    exit 0
}

$IsDryRun = $DryRun -or $Check
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RootDir

function Test-Command([string]$Name) {
    return $null -ne (Get-Command $Name -ErrorAction SilentlyContinue)
}

function Confirm-Action([string]$Prompt) {
    if ($Yes) { return $true }
    if ([Console]::IsInputRedirected) {
        Write-Host "  (non-interactive shell; skipping. Pass -Yes to approve automatically.)"
        return $false
    }
    $reply = Read-Host "  $Prompt [y/N]"
    return ($reply -match '^(?i)y(es)?$')
}

function Invoke-Step([string]$Prompt, [string]$DisplayCmd, [scriptblock]$Action) {
    if ($IsDryRun) {
        Write-Host "  [dry-run] Would run: $DisplayCmd"
        return $true
    }
    Write-Host "  Will run: $DisplayCmd"
    if (Confirm-Action $Prompt) {
        & $Action
        return $true
    }
    Write-Host "  Skipped."
    return $false
}

Write-Host "parakeet-batch setup (Windows)"
if ($IsDryRun) {
    Write-Host "Mode: check/dry-run (no installs or file changes will be made)"
}
Write-Host ""

# 1. uv
if (Test-Command "uv") {
    $uvPath = (Get-Command uv).Source
    Write-Host "[ok] uv: $uvPath"
} else {
    Write-Host "[x] uv: not found"
    if (Test-Command "winget") {
        Invoke-Step "Install uv via winget?" "winget install --id Astral.Uv -e" {
            winget install --id Astral.Uv -e
        } | Out-Null
    } else {
        Invoke-Step "Install uv via official Astral PowerShell script?" "powershell -c `"irm https://astral.sh/uv/install.ps1 | iex`"" {
            Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
        } | Out-Null
    }
}

# 2. ffmpeg
if (Test-Command "ffmpeg") {
    Write-Host "[ok] ffmpeg: $((Get-Command ffmpeg).Source)"
} else {
    Write-Host "[x] ffmpeg: not found"
    if (Test-Command "winget") {
        Invoke-Step "Install ffmpeg via winget?" "winget install --id Gyan.FFmpeg -e" {
            winget install --id Gyan.FFmpeg -e
        } | Out-Null
    } elseif (Test-Command "choco") {
        Invoke-Step "Install ffmpeg via Chocolatey?" "choco install ffmpeg -y" {
            choco install ffmpeg -y
        } | Out-Null
    } elseif (Test-Command "scoop") {
        Invoke-Step "Install ffmpeg via Scoop?" "scoop install ffmpeg" {
            scoop install ffmpeg
        } | Out-Null
    } else {
        Write-Host "  Install ffmpeg manually (winget install --id Gyan.FFmpeg -e) or set PARAKEET_FFMPEG."
    }
}

# 3. Python environment
Write-Host ""
if (Test-Command "uv") {
    Write-Host "Project environment:"
    Invoke-Step "Set up/refresh the project .venv with uv sync?" "uv sync" {
        uv sync
    } | Out-Null
} else {
    Write-Host "Skipping uv sync until uv is installed."
}

# 4. Prebuilt transcribe.cpp native library
Write-Host ""
if ($SkipEngine) {
    Write-Host "Skipping native engine check (-SkipEngine)."
} else {
    $nativeLib = Join-Path $RootDir "src\parakeet_batch\_native\transcribe.dll"
    if (Test-Path $nativeLib) {
        Write-Host "[ok] Native engine: $nativeLib"
    } else {
        Write-Host "[x] Native engine: missing ($nativeLib)"
        Write-Host "  Note: If no prebuilt archive exists for your platform, compile transcribe.cpp with CMake."
        if (Test-Command "uv") {
            Invoke-Step "Download verified prebuilt transcribe.cpp engine?" "uv run parakeet-batch fetch-engine" {
                uv run parakeet-batch fetch-engine
            } | Out-Null
        } else {
            Write-Host "  [dry-run] Would run: uv run parakeet-batch fetch-engine"
        }
    }
}

# 5. The `parakeet-batch` command, usable from any folder.
# Installed after the engine step because uv tool copies src\parakeet_batch\_native\ at install time;
# reinstalling on every run keeps the command in sync with this checkout.
Write-Host ""
$newShellNote = ""
if (Test-Command "uv") {
    Write-Host "Command:"
    if (Test-Command "parakeet-batch") {
        Write-Host "  Current: $((Get-Command parakeet-batch).Source)"
    }
    $installed = Invoke-Step "Install/refresh the 'parakeet-batch' command for your user (runs from any folder)?" "uv tool install --force --reinstall ." {
        uv tool install --force --reinstall .
    }
    if ($installed -and -not $IsDryRun) {
        uv tool update-shell 2>$null | Out-Null
        if (Test-Command "parakeet-batch") {
            Write-Host "[ok] parakeet-batch command: $((Get-Command parakeet-batch).Source)"
        } else {
            $newShellNote = (uv tool dir --bin 2>$null)
            if (-not $newShellNote) { $newShellNote = Join-Path $HOME ".local\bin" }
            Write-Host "[ok] parakeet-batch installed in $newShellNote (open a new terminal so it is on your PATH)"
        }
    }
} else {
    Write-Host "Skipping the parakeet-batch command until uv is installed."
}

# 6. Optional Node.js + pnpm (only needed to edit/rebuild web/)
if ($WithUiDev) {
    Write-Host ""
    Write-Host "Optional UI development tools (only needed to modify web/):"
    $nodeOk = $false
    if (Test-Command "node") {
        $ver = (node --version).Trim()
        if ($ver -match '^v(\d+)' -and [int]$Matches[1] -ge 20) {
            Write-Host "[ok] node: $((Get-Command node).Source) ($ver)"
            $nodeOk = $true
        } else {
            Write-Host "[x] node: $ver (Node 20+ recommended for web/)"
        }
    } else {
        Write-Host "[x] node: not found"
    }

    if (-not $nodeOk) {
        if (Test-Command "winget") {
            Invoke-Step "Install Node.js LTS via winget?" "winget install --id OpenJS.NodeJS.LTS -e" {
                winget install --id OpenJS.NodeJS.LTS -e
            } | Out-Null
        } else {
            Write-Host "  Install Node.js 20+ from https://nodejs.org"
        }
    }

    if (Test-Command "pnpm") {
        Write-Host "[ok] pnpm: $((Get-Command pnpm).Source)"
    } else {
        Write-Host "[x] pnpm: not found"
        if (Test-Command "corepack") {
            Invoke-Step "Enable pnpm via corepack?" "corepack enable pnpm" {
                corepack enable pnpm
            } | Out-Null
        } else {
            Write-Host "  Install pnpm from https://pnpm.io/installation"
        }
    }

    if ((Test-Command "pnpm") -or $IsDryRun) {
        $webDir = Join-Path $RootDir "web"
        Invoke-Step "Install web/ front-end dependencies?" "pnpm --dir `"$webDir`" install" {
            pnpm --dir $webDir install
        } | Out-Null
    }
}

# 7. Default GGUF model
Write-Host ""
if ($NoModel) {
    Write-Host "Skipping default model check (-NoModel)."
} else {
    $cfgPath = if ($env:PARAKEET_BATCH_CONFIG) { $env:PARAKEET_BATCH_CONFIG } else { Join-Path $HOME ".config\parakeet-batch\config.json" }
    $hasModel = $false
    $modelDetail = ""
    if (Test-Path $cfgPath) {
        try {
            $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
            if ($cfg.model_path -and (Test-Path $cfg.model_path)) {
                $hasModel = $true
                $modelDetail = $cfg.model_path
            }
        } catch {
            # Ignore unreadable config; offer to download below.
        }
    }

    if ($hasModel) {
        Write-Host "[ok] Default model: $modelDetail"
    } else {
        Write-Host "[x] Default model: not configured (or missing on disk)"
        Write-Host "  Default download: $Model (~697 MB, English recommended)"
        if (Test-Command "uv") {
            Invoke-Step "Download $Model and set it as default?" "uv run parakeet-batch download-model $Model --set-default" {
                uv run parakeet-batch download-model $Model --set-default
            } | Out-Null
        } else {
            Write-Host "  [dry-run] Would run: uv run parakeet-batch download-model $Model --set-default"
        }
    }
}

Write-Host @"

How to launch (from any folder):
  parakeet-batch                # drag-and-drop UI (opens in your browser; Ctrl+C stops it)
  parakeet-batch cli            # guided interactive mode in the terminal
  parakeet-batch FILE...        # transcribe files directly
  parakeet-batch doctor         # verify environment readiness
"@
if ($newShellNote) {
    Write-Host "  (Open a new terminal first so $newShellNote is on your PATH.)"
}
Write-Host @"

Running from source without installing: uv run parakeet-batch (in this folder).
End users do not need Node.js — the built Svelte UI ships inside the Python package.
To edit the UI in web/, run: .\setup.ps1 -WithUiDev
"@
