@echo off
rem Loads the 3 collateral exports into PostgreSQL database "collaterals".
setlocal
set PSQL="C:\Program Files\PostgreSQL\18\bin\psql.exe"
set PGCLIENTENCODING=UTF8
set PGHOST=localhost
set PGUSER=postgres
cd /d "%~dp0"

python prepare_sql.py || goto fail

set /p PGPASSWORD=Type your PostgreSQL password and press Enter:

%PSQL% -d postgres -tAc "select 1 from pg_database where datname='collaterals'" | findstr /x 1 >nul
if errorlevel 1 (
  echo Creating database collaterals...
  %PSQL% -d postgres -c "create database collaterals" || goto fail
)

for %%t in (format1 format2 format3) do (
  echo Loading %%t_reports ...
  %PSQL% -d collaterals -q -v ON_ERROR_STOP=1 -f "%%t_reports.sql" >nul || goto fail
)

echo.
%PSQL% -d collaterals -c "select 'format1_reports' as table_name, count(*) as rows from format1_reports union all select 'format2_reports', count(*) from format2_reports union all select 'format3_reports', count(*) from format3_reports"
echo DONE. In pgAdmin: right-click Databases ^> Refresh, then open collaterals ^> Schemas ^> public ^> Tables.
pause
exit /b 0

:fail
echo.
echo FAILED - send a screenshot of this window to Claude.
pause
exit /b 1
