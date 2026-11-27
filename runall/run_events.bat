@echo off
rem Event-date fact-check (see event_check.py)
rem   run_events.bat extract --reports F2-203   list the events found (no Google) + self-test + coverage audit
rem   run_events.bat run --reports F2-203       check one collateral
rem   run_events.bat run --browsers 10          check all collaterals (resumes where it stopped)
rem   run_events.bat coverage                   prove no dated event is left unchecked (events\coverage.md)
rem   run_events.bat report                     rebuild events\event_check.html
rem Every run starts with a self-test of the rules (stops before any query if it fails) and ends with
rem the coverage audit: exit code 2 = possible missed events (listed in events\coverage.md).
rem Python: this repo's .venv when it exists, else the Coherent-Quadrant venv (both have patchright)
set PY=%~dp0..\.venv\Scripts\python.exe
if not exist "%PY%" set PY=C:\Users\aman.kumar\Coherent-Quadrant\.venv\Scripts\python.exe
cd /d "%~dp0"
"%PY%" event_check.py %*
set RC=%ERRORLEVEL%
if /i "%1"=="run" "%PY%" build_collaterals_html.py --events
exit /b %RC%
