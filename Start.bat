@echo off
setlocal
call "%~dp0start_sentiment.bat"
exit /b %errorlevel%
