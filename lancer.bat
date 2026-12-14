@echo off
rem Lance l'interface du caviardeur (double-clic). Tout reste sur cet ordinateur.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Environnement .venv introuvable dans ce dossier. Voir les instructions d'installation.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" caviardeur_web.py
if errorlevel 1 pause
