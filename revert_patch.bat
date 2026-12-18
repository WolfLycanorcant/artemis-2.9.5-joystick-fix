@echo off
setlocal
python "%~dp0patch_artemis_fighter.py" --revert "%~dp0..\Artemis.exe"
echo.
pause
