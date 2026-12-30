# Donezo installer for Windows (PowerShell 5.1 or newer):
#
#   irm https://raw.githubusercontent.com/getAINow/donezo/master/install.ps1 | iex
#
# It downloads Donezo into your user folder, keeps the Python packages it needs inside that folder, and
# adds Donezo to the Start menu. It does not need administrator rights. Run it again to update.
#
#   $env:DONEZO_DIR = 'D:\donezo'     install there instead
#   $env:DONEZO_NO_DESKTOP = '1'      server only: no app window, no Start menu entry
#   $env:DONEZO_REPO = '...'          get the code from another git address or folder
#   $env:DONEZO_PROGRAMFILES = '...'  look there, not in Program Files, for a git or Python not on the PATH
#
# Everything is in one function, called at the end, so half a download runs nothing. This file stays
# plain ASCII: Windows PowerShell reads other characters wrongly.

function Install-Donezo {
    # Not Stop: Windows PowerShell 5.1 would turn any warning git or pip prints into a failure.
    $ErrorActionPreference = 'Continue'
    $repo = if ($env:DONEZO_REPO) { $env:DONEZO_REPO } else { 'https://github.com/getAINow/donezo.git' }
    $dir = if ($env:DONEZO_DIR) { $env:DONEZO_DIR } else { Join-Path $HOME 'donezo' }
    $dir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($dir)
    $venv = Join-Path $dir '.venv\Scripts\python.exe'
    $desktop = $env:DONEZO_NO_DESKTOP -ne '1'
    # Windows sets ProgramFiles itself in every new process, so the check needs its own name to move it.
    $programs = if ($env:DONEZO_PROGRAMFILES) { $env:DONEZO_PROGRAMFILES } else { $env:ProgramFiles }
    # Single quotes only: PowerShell 5.1 drops double quotes on the way to a program.
    $probe = 'import os, sys; b = getattr(sys, ''base_prefix'', sys.prefix); ' +
             'print(''conda'' if os.path.isdir(os.path.join(b, ''conda-meta'')) else ' +
             '''old'' if sys.version_info < (3, 10) else ''ok'')'

    function Test-Python($exe) {
        # -E: ignore PYTHONPATH, whose packages would be missing when Donezo starts from the Start menu.
        if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { return '' }
        try { return [string](& $exe -E -c $probe 2>$null | Select-Object -Last 1) } catch { return '' }
    }

    function Test-Donezo {
        (Test-Path -LiteralPath (Join-Path $dir '.git')) -and
        (Test-Path -LiteralPath (Join-Path $dir 'session_orchestrator.py'))
    }

    function Get-PythonPaths {
        # The launcher's list, then where the installers put Python (a window opened before the install
        # does not have it on its PATH yet), then the PATH.
        if (Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue) {
            foreach ($line in (& py.exe -0p 2>$null)) {
                if ($line -match '([A-Za-z]:\\.*\.exe)\s*$') { $Matches[1] }
            }
        }
        foreach ($root in "$env:LOCALAPPDATA\Programs\Python", $programs) {
            if ($root) {
                Get-ChildItem -Path (Join-Path $root 'Python3*\python.exe') -ErrorAction SilentlyContinue |
                    ForEach-Object { $_.FullName }
            }
        }
        Get-Command python3.exe, python.exe -All -CommandType Application -ErrorAction SilentlyContinue |
            ForEach-Object { $_.Path }
    }

    $step = 'looking for Python and git'
    try {
        Write-Host 'Looking for Python and git'
        $git = Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue |
            Select-Object -First 1 | ForEach-Object { $_.Path }
        if (-not $git -and $programs) {
            $installed = Join-Path $programs 'Git\cmd\git.exe'
            if (Test-Path -LiteralPath $installed) { $git = $installed }
        }
        $python = $null
        $conda = $false
        $noVenv = $false
        $keepVenv = $false
        if ((Test-Donezo) -and (Test-Python $venv) -eq 'ok') {
            & $venv -E -m pip --version 2>$null | Out-Null
            $keepVenv = $LASTEXITCODE -eq 0
        }
        if (-not $keepVenv) {
            $try = Join-Path ([IO.Path]::GetTempPath()) ('donezo-' + [guid]::NewGuid().ToString('N'))
            foreach ($exe in (Get-PythonPaths | Select-Object -Unique)) {
                $kind = Test-Python $exe
                if ($kind -eq 'conda') { $conda = $true }
                if ($kind -ne 'ok') { continue }
                & $exe -E -m venv $try 2>$null | Out-Null
                $works = $LASTEXITCODE -eq 0
                Remove-Item -LiteralPath $try -Recurse -Force -ErrorAction SilentlyContinue
                if ($works) { $python = $exe; break }
                $noVenv = $true
            }
        }
        $need = @()
        if (-not $keepVenv -and -not $python) {
            $need += '    winget install Python.Python.3.12      (or get it from https://www.python.org/downloads/)'
        }
        if (-not $git) { $need += '    winget install Git.Git                 (or get it from https://git-scm.com/downloads)' }
        if ($need) {
            $text = @('Donezo needs a program that is missing here. To get it:', '') + $need +
                    @('', 'then run this installer again.')
            if ($noVenv -and -not $python) { $text += '(A Python was found, but it could not make an environment.)' }
            if ($conda -and -not $python) { $text += '(The Python from Anaconda was skipped: Donezo needs a regular one.)' }
            throw ($text -join "`n")
        }

        $step = 'getting the code'
        if (Test-Donezo) {
            Write-Host "Updating Donezo in $dir"
            # Only ever moves forward: your own changes are never stashed, reset or merged.
            & $git -C $dir -c merge.autoStash=false pull -q --ff-only --no-rebase
            if ($LASTEXITCODE -ne 0) {
                Write-Host 'It could not be updated: there are changes of your own in it, or no network.'
                Write-Host 'Going on with the code that is already there.'
            }
        } elseif ((Test-Path -LiteralPath $dir) -and
                  (-not (Test-Path -LiteralPath $dir -PathType Container) -or
                   (Get-ChildItem -LiteralPath $dir -Force | Select-Object -First 1))) {
            throw ("$dir already exists and is not Donezo, so it was left alone.`n" +
                   "Move it away, or choose another folder first, like this:`n`n" +
                   "    `$env:DONEZO_DIR = `"`$HOME\donezo-app`"`n`nthen run this installer again.")
        } else {
            Write-Host "Downloading Donezo into $dir"
            & $git clone -q $repo $dir
            if ($LASTEXITCODE -ne 0) { throw 'The download did not work, see the lines above.' }
        }

        $step = 'installing the Python packages'
        if (-not $keepVenv) {
            & $python -E -m venv --clear (Join-Path $dir '.venv')
            if ($LASTEXITCODE -ne 0) { throw 'Python could not make its environment, see the lines above.' }
        }
        Write-Host 'Installing the Python packages Donezo needs (inside its own folder)'
        & $venv -E -m pip install --disable-pip-version-check -q -r (Join-Path $dir 'requirements.txt')
        if ($LASTEXITCODE -ne 0) { throw 'The packages could not be installed, see the lines above.' }
        if ($desktop) {
            Write-Host 'Installing the app window'
            & $venv -E -m pip install --disable-pip-version-check -q -r (Join-Path $dir 'requirements-desktop.txt')
            if ($LASTEXITCODE -ne 0) {
                Write-Host 'The app window could not be installed, so Donezo will open in your browser instead.'
            }
        }

        $app = Join-Path $dir 'donezo_app.py'
        $menu = $false
        if ($desktop) {
            $step = 'adding Donezo to the Start menu'
            Write-Host 'Adding Donezo to the Start menu'
            & $venv -E $app --install-shortcut
            $menu = $LASTEXITCODE -eq 0
        }

        if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
            Write-Host ''
            Write-Host 'Donezo needs Claude Code, which was not found. Install it and sign in: https://code.claude.com/docs'
        }

        Write-Host ''
        Write-Host "Donezo is installed in $dir"
        if ($menu) {
            Write-Host '  Open it:    search for Donezo in the Start menu, or type: donezo'
        } elseif ($desktop) {
            Write-Host '  The Start menu entry is not complete, see the lines above.'
            Write-Host "  Open it:    & `"$venv`" `"$app`""
        } else {
            Write-Host "  Start it:   & `"$venv`" `"$(Join-Path $dir 'session_orchestrator.py')`" serve"
            Write-Host '              then open http://localhost:8992 in your browser'
        }
        Write-Host '  Update it:  quit Donezo, run this installer again, then open Donezo'
        if ($desktop) {
            Write-Host "  Remove it:  & `"$venv`" `"$app`" --remove-shortcut"
            Write-Host "              then delete the folder $dir"
        } else {
            Write-Host "  Remove it:  delete the folder $dir"
        }
        $global:LASTEXITCODE = 0
    } catch {
        Write-Host ''
        Write-Host $_.Exception.Message
        Write-Host ''
        Write-Host "Donezo was not installed. It stopped while $step."
        $global:LASTEXITCODE = 1
    }
}

Install-Donezo
# Only as a file: after "irm | iex" an exit would close the user's window.
if ($PSCommandPath) { exit $LASTEXITCODE }
