@echo off
rem Collaterals fact-check through Google AI Mode (see factcheck_collaterals.py for details)
rem   run_factcheck.bat check                      local consistency checks only (no Google)
rem   run_factcheck.bat claims --reports F3-6      list the claims that would be checked
rem   run_factcheck.bat run --browsers 3           fact-check all reports (resumes where it stopped)
rem   run_factcheck.bat run --reports F2-203,F3-6  fact-check selected reports
rem   run_factcheck.bat review                     rebuild factcheck\findings.md
rem   run_factcheck.bat apply                      write corrected\*.csv + rebuild corrected viewer
rem Python: this repo's .venv when it exists, else the Coherent-Quadrant venv (both have patchright)
set PY=%~dp0..\.venv\Scripts\python.exe
if not exist "%PY%" set PY=C:\Users\aman.kumar\Coherent-Quadrant\.venv\Scripts\python.exe
cd /d "%~dp0"
"%PY%" factcheck_collaterals.py %*
if /i "%1"=="apply" "%PY%" build_collaterals_html.py --src corrected
