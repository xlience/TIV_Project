@echo off
chcp 65001 > nul
cd /d "%~dp0"
title AC EVO Motion Controller
python -m pip show pyserial > nul 2>&1 || python -m pip install pyserial
python acevo_motion_controller.py
pause