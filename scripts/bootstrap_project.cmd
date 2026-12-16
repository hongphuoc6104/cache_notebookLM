@echo off
setlocal
for %%I in ("%~dp0..") do set "PLUGIN_DIR=%%~fI"
if exist "%PLUGIN_DIR%\.venv\Scripts\python.exe" goto :venv
where py >nul 2>nul
if not errorlevel 1 goto :py_launcher
python "%PLUGIN_DIR%\scripts\bootstrap_project.py" %*
exit /b %ERRORLEVEL%
:py_launcher
py -3 "%PLUGIN_DIR%\scripts\bootstrap_project.py" %*
exit /b %ERRORLEVEL%
:venv
"%PLUGIN_DIR%\.venv\Scripts\python.exe" "%PLUGIN_DIR%\scripts\bootstrap_project.py" %*
exit /b %ERRORLEVEL%
