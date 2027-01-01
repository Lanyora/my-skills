@echo off
set "PYTHONPATH=%~dp0src"
set "PYTHONUTF8=1"
"%~dp0.venv\Scripts\python.exe" -m tieba_cli.cli %*
