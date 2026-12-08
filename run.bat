@echo off
pip install -q -r requirements.txt
if errorlevel 1 (echo Install failed & pause & exit /b 1)
python app.py
pause
