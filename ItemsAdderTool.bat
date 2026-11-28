@echo off
chcp 65001 >nul
title ItemsAdder Tool - by khang0811

python -c "import PIL, yaml" >nul 2>&1
if errorlevel 1 (
    python -m pip install -r "%~dp0app\requirements.txt"
)

where pythonw >nul 2>&1
if %errorlevel%==0 (
    if "%~1"=="" (
        start "" pythonw "%~dp0app\ia_tool_gui.py"
    ) else (
        start "" pythonw "%~dp0app\ia_tool_gui.py" --file "%~1"
    )
    exit /b 0
)

if "%~1"=="" (
    python "%~dp0app\ia_tool_gui.py"
) else (
    python "%~dp0app\ia_tool_gui.py" --file "%~1"
)
if errorlevel 1 pause
