@echo off
REM ===========================================================================
REM  update.bat - pull the latest code from GitHub.
REM
REM  Double-click it, or schedule it in Task Scheduler a few minutes before
REM  the daily report task so every store picks up changes on its own.
REM
REM  Safe by design:
REM    * store_config.ini, reports and logs are ignored by git, so an update
REM      never touches them.
REM    * --ff-only means it only ever fast-forwards. If this PC's copy of the
REM      code was edited by hand, it refuses rather than merging, and says so.
REM ===========================================================================

setlocal
set "STORE_DIR=%~dp0"
set "LOG=%STORE_DIR%update_log.txt"
cd /d "%STORE_DIR%.."

REM --- find git: Task Scheduler often runs without the user's PATH -----------
set "GIT=git"
where git >nul 2>&1
if errorlevel 1 (
    if exist "%ProgramFiles%\Git\cmd\git.exe" (
        set "GIT=%ProgramFiles%\Git\cmd\git.exe"
    ) else if exist "%LOCALAPPDATA%\Programs\Git\cmd\git.exe" (
        set "GIT=%LOCALAPPDATA%\Programs\Git\cmd\git.exe"
    ) else (
        call :log "FAILED: git not found. Install Git for Windows from git-scm.com."
        exit /b 1
    )
)

call :log "---- update started ----"

REM "call" in front of every git command: if git is a batch-file wrapper
REM rather than git.exe, running it without call would end this script.

REM --- refuse to pull over hand-edited code files ----------------------------
call "%GIT%" diff --quiet 2>nul
if errorlevel 1 (
    call :log "FAILED: code files in this folder were edited by hand, which blocks updates."
    call :log "Settings belong in store\store_config.ini, not in the .py files."
    call :log "To discard the edits and update:  git checkout -- .   then run this again."
    call "%GIT%" status --short >> "%LOG%" 2>&1
    exit /b 1
)

call "%GIT%" pull --ff-only >> "%LOG%" 2>&1
if errorlevel 1 call :take_github
if errorlevel 1 (
    call :log "FAILED: git pull did not complete - see the lines above."
    findstr /C:"dubious ownership" "%LOG%" >nul 2>&1 && (
        call :log "Fix for 'dubious ownership': run this once, then try again:"
        call :log "  git config --global --add safe.directory *"
    )
    exit /b 1
)

REM Never change anything ABOVE the pull line: this file is still running while
REM git replaces it, and Windows carries on reading the new copy from the same
REM byte position. Lines below the pull are safe to change.
REM Record which version is now in place. git is called directly, like the pull
REM above: running it inside for /f made cmd strip the quotes off its path.
REM --oneline has no % signs, which "call" would expand a second time.
<nul set /p "=[%DATE% %TIME:~0,8%] Now at: " >> "%LOG%"
call "%GIT%" log -1 --oneline --no-decorate >> "%LOG%" 2>&1
call :log "---- update finished ----"
exit /b 0

:log
echo [%DATE% %TIME:~0,8%] %~1
echo [%DATE% %TIME:~0,8%] %~1>> "%LOG%"
exit /b 0

REM If GitHub's history was rewritten, a fast-forward pull can't work. Nothing
REM here was edited by hand (checked above), so take GitHub's version as it is.
REM Settings, reports and logs aren't tracked by git, so they're untouched.
:take_github
call :log "The normal update didn't fit, GitHub's history changed - taking GitHub's version."
call "%GIT%" fetch origin >> "%LOG%" 2>&1
if errorlevel 1 exit /b 1
call "%GIT%" reset --hard origin/main >> "%LOG%" 2>&1
if errorlevel 1 exit /b 1
exit /b 0
