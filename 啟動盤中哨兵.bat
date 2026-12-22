@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Meridian Intraday Sentinel
python sentinel_dashboard.py
if errorlevel 1 pause
