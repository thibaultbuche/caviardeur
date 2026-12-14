# -*- mode: python ; coding: utf-8 -*-
# Configuration PyInstaller (Windows, macOS, Linux) :  pyinstaller caviardeur.spec --noconfirm
import sys
from pathlib import Path

import fr_core_news_md
from PyInstaller.utils.hooks import collect_all

# Modèle français de spaCy, livré tel quel dans le dossier « modele_fr » (voir caviardeur.charger_ner)
modele = next(Path(fr_core_news_md.__file__).parent.glob("fr_core_news_md-*"))

datas = [("interface.html", "."), (str(modele), "modele_fr")]
binaries = []
hiddenimports = ["caviardeur", "caviardeur_web"]

# Paquets dont PyInstaller doit embarquer fichiers de données et extensions compilées
for paquet in ("pymupdf", "spacy", "thinc", "srsly", "cymem", "preshed", "murmurhash", "blis",
               "wasabi", "catalogue", "confection", "weasel", "spacy_legacy", "spacy_loggers", "langcodes"):
    try:
        d, b, h = collect_all(paquet)
    except Exception:
        continue
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    ["app.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    # Bibliothèques inutiles ici (analyse de mise en page de PyMuPDF, apprentissage profond…) : allègent le paquet
    excludes=["tkinter", "matplotlib", "IPython", "pytest", "scipy", "pandas", "torch", "tensorflow",
              "notebook", "jupyter", "cv2", "onnxruntime", "opencv_contrib_python", "opencv_python",
              "sympy", "numba", "llvmlite"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Caviardeur", console=False)
coll = COLLECT(exe, a.binaries, a.datas, name="Caviardeur")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="Caviardeur.app",
        bundle_identifier="local.caviardeur",
        info_plist={"NSHighResolutionCapable": True, "CFBundleShortVersionString": "1.0",
                    "LSMinimumSystemVersion": "11.0"},
    )
