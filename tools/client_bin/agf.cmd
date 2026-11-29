@echo off
setlocal DisableDelayedExpansion
set "AGF_ROOT=%~dp0.."
if exist "%AGF_ROOT%\agf.py" set "AGF_ROOT=%AGF_ROOT%\.."
if exist "%AGF_ROOT%\current\tools\agf.py" set "AGF_ROOT=%AGF_ROOT%\current"
if defined AGF_PYTHON goto explicit_python
py -3 -X utf8 "%AGF_ROOT%\tools\agf.py" %*
exit /b %ERRORLEVEL%
:explicit_python
"%AGF_PYTHON%" -X utf8 "%AGF_ROOT%\tools\agf.py" %*
exit /b %ERRORLEVEL%
