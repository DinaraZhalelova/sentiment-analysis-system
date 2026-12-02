@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo The virtual environment was not found.
  echo Open CMD here and run: py -3.12 -m venv .venv
  echo Then run: .venv\Scripts\python.exe -m pip install -r requirements.txt
  pause
  exit /b 1
)
echo.
echo Sentiment local server is starting...
echo When you see Running on http://127.0.0.1:5000, open this URL in your browser.
echo Press Ctrl+C here to stop.
echo.
".venv\Scripts\python.exe" app.py
pause
