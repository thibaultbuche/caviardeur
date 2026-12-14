#!/usr/bin/env bash
# Construit Caviardeur.app et un .dmg sur CE Mac (Python 3.11-3.13 requis ; Internet nécessaire pour la construction).
# Usage :  chmod +x construire_mac.sh && ./construire_mac.sh
set -euo pipefail
cd "$(dirname "$0")"
python3 -m venv .venv-build
source .venv-build/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-build.txt
python -m spacy download fr_core_news_md
pyinstaller caviardeur.spec --noconfirm
# Signature « ad hoc » (obligatoire pour lancer une app sur Mac Apple Silicon ; ne remplace pas une signature Apple)
codesign --force --deep --sign - dist/Caviardeur.app
ARCH=$(uname -m)
hdiutil create -volname "Caviardeur" -srcfolder dist/Caviardeur.app -ov -format UDZO "Caviardeur-mac-${ARCH}.dmg"
echo
echo "Terminé : Caviardeur-mac-${ARCH}.dmg"
