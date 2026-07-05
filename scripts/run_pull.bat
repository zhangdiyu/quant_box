@echo off
cd /d "%~dp0.."
if not defined AD_USERNAME (
  echo Missing AD_USERNAME. Set AD_USERNAME, AD_PASSWORD, AD_HOST and AD_PORT first.
  exit /b 1
)
python scripts/pull_full_market_data.py
