@echo off
rem Construit l'application et l'installateur Windows sur CE PC (nécessite Python 3.11-3.13 et, pour
rem l'installateur, Inno Setup 6 : https://jrsoftware.org/isdl.php). Internet est nécessaire pour la construction.
cd /d "%~dp0"
python -m venv .venv-build || goto erreur
call .venv-build\Scripts\activate.bat
python -m pip install --upgrade pip || goto erreur
pip install -r requirements-build.txt || goto erreur
python -m spacy download fr_core_news_md || goto erreur
pyinstaller caviardeur.spec --noconfirm || goto erreur
set ISCC="%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist %ISCC% (
  %ISCC% installateur.iss || goto erreur
  echo.
  echo Termine : installateur\Installer-Caviardeur.exe
) else (
  echo.
  echo Application construite dans dist\Caviardeur\ ^(Caviardeur.exe^).
  echo Pour creer l'installateur, installez Inno Setup 6 puis relancez ce script.
)
pause
exit /b 0
:erreur
echo.
echo La construction a echoue : voir le message ci-dessus.
pause
exit /b 1
