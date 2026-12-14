#!/usr/bin/env python3
"""Application Caviardeur : fenêtre native (sans navigateur), 100 % locale.

Réutilise le moteur (caviardeur.py) et l'interface (interface.html) via le serveur local
(127.0.0.1 uniquement). Les documents restent en mémoire ; aucune donnée ne quitte l'ordinateur.

    python app.py                 # fenêtre native (pywebview)
    python app.py --sans-fenetre  # démarre seulement le serveur local et affiche l'adresse (tests)
"""
from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path


def erreur_fatale(message: str) -> None:
    """Affiche une erreur même sans console (application empaquetée)."""
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, message, "Caviardeur", 0x10)
        elif sys.platform == "darwin":
            import subprocess
            subprocess.run(["osascript", "-e",
                            f'display alert "Caviardeur" message {message!r} as critical'], check=False)
        else:
            print(message, file=sys.stderr)
    except Exception:
        pass


class Api:
    """Fonctions appelables depuis la page (window.pywebview.api.*).

    Les attributs privés (_xxx) ne sont pas exposés à la page.
    """

    def __init__(self, etat):
        self._etat = etat
        self._fenetre = None

    def enregistrer(self, sid: str, nom: str) -> dict:
        """Boîte de dialogue native « Enregistrer sous » puis écriture du PDF caviardé."""
        import webview
        s = self._etat.sessions.get(sid)
        if not s or not s.get("resultat"):
            return {"ok": False, "erreur": "Aucun résultat à enregistrer."}
        defaut = Path(nom or "document.pdf").stem + "_caviarde.pdf"
        try:
            mode = webview.FileDialog.SAVE
        except AttributeError:          # anciennes versions de pywebview
            mode = webview.SAVE_DIALOG
        choix = self._fenetre.create_file_dialog(mode, save_filename=defaut,
                                                 file_types=("Fichiers PDF (*.pdf)",))
        if not choix:
            return {"ok": False, "annule": True}
        chemin = Path(choix if isinstance(choix, str) else choix[0])
        if chemin.suffix.lower() != ".pdf":
            chemin = chemin.with_suffix(".pdf")
        try:
            chemin.write_bytes(s["resultat"])
        except OSError as e:
            return {"ok": False, "erreur": f"Écriture impossible : {e.strerror or type(e).__name__}"}
        return {"ok": True, "chemin": str(chemin)}


def main() -> None:
    ap = argparse.ArgumentParser(description="Caviardeur — application de bureau.")
    ap.add_argument("--sans-fenetre", action="store_true", help="serveur local seul (tests)")
    args = ap.parse_args()

    import caviardeur_web as web
    srv, etat, url = web.demarrer_serveur()
    serveur = threading.Thread(target=srv.serve_forever, daemon=True)
    serveur.start()

    if args.sans_fenetre:
        if sys.stdout:
            print(f"Adresse : {url}", flush=True)
        serveur.join()
        return

    try:
        import webview
    except Exception:       # pywebview indisponible : repli sur le navigateur par défaut
        webbrowser.open(url)
        serveur.join()
        return

    api = Api(etat)
    fenetre = webview.create_window("Caviardeur", url, width=1320, height=880,
                                    min_size=(900, 600), js_api=api)
    api._fenetre = fenetre
    # « Quitter » dans la page arrête le serveur : on ferme alors la fenêtre
    threading.Thread(target=lambda: (serveur.join(), fenetre.destroy()), daemon=True).start()
    webview.start(private_mode=True)      # private_mode : aucune donnée de navigation conservée
    srv.shutdown()
    etat.sessions.clear()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:      # noqa: BLE001
        erreur_fatale(f"Le programme n'a pas pu démarrer ({type(e).__name__}: {e}).")
        raise
