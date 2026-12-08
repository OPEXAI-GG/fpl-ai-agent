@echo off
rem ===========================================================================================
rem  FPL Plan: this week's plan for your team, worked out on your own PC. Double-click it.
rem
rem  Each run it: updates the program, updates the football database on this PC (the first run
rem  downloads the history, about 200 MB), forecasts every player, plans transfers, chips, XI
rem  and captain for your team, and opens the plan. No website and no Node.js needed.
rem  It shares the program and database with Matchplan.cmd. Plans are kept in
rem  %LOCALAPPDATA%\Matchplan\fpl-ai-agent\data_cache\plans
rem
rem  It only reads public data. It never signs in to FPL and never changes your team.
rem  Settings (edit with Notepad if you need to):
rem ===========================================================================================
set "ENTRY="
set "BRANCH=master"
set "REPO=https://github.com/OPEXAI-GG/fpl-ai-agent"
set "HOME_DIR=%LOCALAPPDATA%\Matchplan"
set "APP=%HOME_DIR%\fpl-ai-agent"
rem ===========================================================================================

setlocal EnableExtensions
if "%ENTRY%"=="" set /p "ENTRY=  Your FPL team ID (the number in your Points page URL): "
if "%ENTRY%"=="" (echo  No team ID given. & pause & exit /b 1)
set "PYTHONUTF8=1"
title FPL Plan
if not exist "%HOME_DIR%" mkdir "%HOME_DIR%"
set "PATH=%USERPROFILE%\.local\bin;%ProgramFiles%\nodejs;%ProgramFiles%\Git\cmd;%PATH%"

echo.
echo  FPL Plan - starting. This window shows progress; the plan opens when it is ready.
echo.

rem ---- tools: git, uv (Python) ----------------------------------------------------
where git >nul 2>nul || call :install "Git" "Git.Git" || goto :fail
where uv >nul 2>nul || call :install_uv || goto :fail

rem ---- program: clone once, then follow the branch ------------------------------------------
if not exist "%APP%\.git" (
  echo  Downloading Matchplan for the first time...
  git clone --branch "%BRANCH%" "%REPO%.git" "%APP%" || git clone "%REPO%.git" "%APP%" || goto :fail
) else (
  echo  Checking for program updates...
  pushd "%APP%"
  git fetch --quiet origin "%BRANCH%" 2>nul && git reset --quiet --hard FETCH_HEAD
  if errorlevel 1 (
    rem the branch is gone once it is merged: follow master instead
    git fetch --quiet origin master 2>nul && git reset --quiet --hard FETCH_HEAD
    if errorlevel 1 echo  Could not check for updates ^(offline?^). Using the version you have.
  )
  popd
)

rem ---- transfers already saved this gameweek (FPL shows them only after the deadline) -------
echo.
echo  Transfers you have already saved for this gameweek? FPL only shows them after the deadline.
echo  Type ALL of this week's moves like:  Konsa ^> Hill, Palmer ^> Wirtz
echo  or just press Enter if you made none (or already entered them earlier this week).
set "FPL_MOVES="
set "FPL_FREE_TRANSFERS="
set "FPL_BANK="
set /p "FPL_MOVES=  Moves: "
if defined FPL_MOVES set /p "FPL_FREE_TRANSFERS=  Free transfers left now (Enter to estimate): "
if defined FPL_MOVES set /p "FPL_BANK=  Money in the bank now, e.g. 2.7 (Enter to work it out): "
echo.

rem ---- run -----------------------------------------------------------------------------------
cd /d "%APP%"
uv run --frozen fpl-agent web local --entry %ENTRY% --plan-only
if errorlevel 1 goto :fail
echo.
pause
goto :eof

:install_uv
echo  uv (it runs the planner) is not installed.
choice /M "  Install uv now from astral.sh"
if errorlevel 2 exit /b 1
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex" || exit /b 1
where uv >nul 2>nul || (echo  uv was installed but is not on PATH yet. Close this window and double-click again. & exit /b 1)
exit /b 0

:install
echo  %~1 is not installed (or too old).
where winget >nul 2>nul || (echo  Install %~1 yourself, then double-click this again. & exit /b 1)
choice /M "  Install %~1 now with winget"
if errorlevel 2 exit /b 1
winget install --id %~2 -e --accept-source-agreements --accept-package-agreements || exit /b 1
echo  %~1 installed. Close this window and double-click FPL Plan again.
pause
exit 1

:fail
echo.
echo  FPL Plan stopped. The messages above say why.
pause
exit /b 1
