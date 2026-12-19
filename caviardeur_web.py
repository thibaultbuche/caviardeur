#!/usr/bin/env python3
"""Interface web 100 % locale de caviardeur.py.

Garanties de confidentialité :
- le serveur n'écoute que sur 127.0.0.1 (jamais sur le réseau local ni sur Internet) ;
- aucun appel sortant : la page n'utilise aucune ressource externe (Content-Security-Policy
  stricte) et ce programme n'ouvre aucune connexion vers l'extérieur ;
- les documents restent en mémoire : rien n'est écrit sur disque, tout est oublié à la fermeture ;
- accès protégé par un jeton aléatoire + contrôle de l'en-tête Host (anti « DNS rebinding ») ;
- aucun journal : ni noms de fichiers ni contenus ne sont affichés ou enregistrés.

Lancement :  python caviardeur_web.py   (ouvre le navigateur sur la page locale)
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import threading
import urllib.parse
import warnings
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

warnings.filterwarnings("ignore", category=FutureWarning)
import pymupdf  # noqa: E402

import caviardeur as cv  # noqa: E402

ICI = cv._dossier_ressources()
CATS_DEFAUT = [c for c in cv.TOUTES if c not in ("LIEU", "ORG")]
TAILLE_MAX = 200 * 1024 * 1024
ZOOM_APERCU = 2.0

MOTS_MAX = 2000
CATS_LISTE = ("nom", "adresse", "contact", "dossier", "autre")      # rangement de la liste permanente (affichage seulement)


def dossier_donnees() -> Path:
    """Dossier où la liste permanente est enregistrée (sur cet ordinateur uniquement)."""
    perso = os.environ.get("CAVIARDEUR_DONNEES")
    if perso:
        return Path(perso)
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "Caviardeur"


def fichier_mots() -> Path:
    return dossier_donnees() / "mots.json"


def lire_mots() -> list[dict]:
    """Liste permanente : [{"texte": ..., "cat": ...}] ; accepte aussi l'ancien format (simples chaînes)."""
    try:
        brut = json.loads(fichier_mots().read_text(encoding="utf-8"))
        mots = brut["mots"] if isinstance(brut, dict) else brut
        out = []
        for x in mots:
            texte, cat = (x.get("texte", ""), x.get("cat", "autre")) if isinstance(x, dict) else (x, "autre")
            texte = " ".join(str(texte).split())
            if 2 <= len(texte) <= 200:
                out.append({"texte": texte, "cat": cat if cat in CATS_LISTE else "autre"})
        return out[:MOTS_MAX]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def ecrire_mots(mots: list[dict]) -> None:
    f = fichier_mots()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({"mots": mots}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, f)       # écriture atomique : jamais de fichier à moitié écrit


CSP = ("default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Etat:
    def __init__(self, token: str, port: int):
        self.token = token
        self.port = port
        self.sessions: dict[str, dict] = {}
        self.verrou = threading.Lock()
        self.nlp = None
        self.ner_pret = threading.Event()
        self.mots: list[dict] = lire_mots()       # liste permanente (partagée par tous les documents)

    def charger_ner(self):
        try:
            self.nlp = cv.charger_ner()
        finally:
            self.ner_pret.set()


# --------------------------------------------------------------------------
def construire_items(doc, dets):
    """Regroupe les détections identiques et localise chaque occurrence (coordonnées en points PDF)."""
    groupes: dict[tuple[str, str], dict] = {}
    for d in dets:
        g = groupes.setdefault((d.categorie, d.texte), {"source": d.source, "pages": set()})
        g["pages"].add(d.page)

    cache: dict[int, dict] = {}
    items, introuvables = [], []
    for (cat, texte), g in groupes.items():
        occ = []
        for p in sorted(g["pages"]):
            page = doc[p - 1]
            for r in cv.rects_pour(page, texte, cache.setdefault(p, {})):
                occ.append({"p": p, "r": [round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1)]})
        if occ:
            items.append({"cat": cat, "texte": texte, "source": g["source"],
                          "pages": sorted({o["p"] for o in occ}), "occ": occ})
        else:
            introuvables.append(texte)

    ordre = {c: i for i, c in enumerate(["LISTE"] + cv.TOUTES + ["MANUEL"])}
    items.sort(key=lambda it: (ordre.get(it["cat"], 99), it["pages"][0], it["texte"].lower()))
    for i, it in enumerate(items):
        it["id"] = f"i{i}"
    return items, introuvables


def analyser_session(etat: Etat, s: dict) -> dict:
    etat.ner_pret.wait(timeout=120)
    cats = set(CATS_DEFAUT) | set(s["inclure"])
    doc = cv.ouvrir(s["octets"])
    try:
        dets, sans_texte = cv.analyser(doc, cats, nlp=etat.nlp)
        for m in etat.mots:                                   # liste permanente
            dets.extend(cv.chercher_texte(doc, m["texte"], "LISTE"))
        deja = {m["texte"].casefold() for m in etat.mots}
        for t in s["manuels"]:                                # ajouts propres à ce document
            if t.casefold() not in deja:
                dets.extend(cv.chercher_texte(doc, t))
        dets = cv.etendre(doc, dets)
        items, introuvables = construire_items(doc, dets)
        pages = [{"w": round(p.rect.width, 1), "h": round(p.rect.height, 1)} for p in doc]
        avec_images = cv.pages_avec_images(doc)
    finally:
        doc.close()
    s["items"] = items
    s["resultat"] = None
    return {"sid": s["sid"], "nom": s["nom"], "pages": pages, "items": items,
            "inclure": s["inclure"], "manuels": s["manuels"],
            "avertissements": {"sans_texte": sans_texte, "introuvables": introuvables, "images": avec_images,
                               "ner": etat.nlp is not None}}


def zones_valides(brutes, nb_pages: int):
    """Valide les zones dessinées {p, r:[x0,y0,x1,y1], toutes} et les étend aux pages voulues."""
    out = []
    for z in brutes[:500]:
        try:
            x0, y0, x1, y1 = (float(v) for v in z["r"])
            p = int(z.get("p", 1))
        except (KeyError, TypeError, ValueError):
            continue
        r = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        pages = range(1, nb_pages + 1) if z.get("toutes") else [p]
        out.extend((n, r) for n in pages if 1 <= n <= nb_pages)
    return out


# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    etat: Etat
    protocol_version = "HTTP/1.1"
    server_version = "Caviardeur"
    sys_version = ""

    def log_message(self, *args):  # aucun journal : pas de noms de fichiers ni de contenu
        pass

    # --- utilitaires -------------------------------------------------------
    def _entetes(self, code, type_, taille, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", type_)
        self.send_header("Content-Length", str(taille))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _json(self, obj, code=200):
        corps = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._entetes(code, "application/json; charset=utf-8", len(corps))
        self.wfile.write(corps)

    def _refus(self, code=403, msg="Accès refusé"):
        self._json({"erreur": msg}, code)

    def _autorise(self, q) -> bool:
        host = self.headers.get("Host", "")
        if host not in (f"127.0.0.1:{self.etat.port}", f"localhost:{self.etat.port}"):
            return False
        jeton = (q.get("t") or [self.headers.get("X-Token", "")])[0]
        return secrets.compare_digest(jeton, self.etat.token)

    def _corps(self) -> bytes | None:
        n = int(self.headers.get("Content-Length") or 0)
        if n > TAILLE_MAX:
            self.close_connection = True  # le corps n'est pas lu : on ferme la connexion
            self._refus(413, "Fichier trop volumineux (max 200 Mo).")
            return None
        return self.rfile.read(n)

    def _session(self, sid):
        s = self.etat.sessions.get(sid)
        if s is None:
            self._refus(404, "Document inconnu (session expirée ?).")
        return s

    # --- GET ---------------------------------------------------------------
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(url.query)
        if not self._autorise(q):
            return self._refus()

        if url.path == "/":
            html = (ICI / "interface.html").read_bytes()
            self._entetes(200, "text/html; charset=utf-8", len(html))
            return self.wfile.write(html)

        if url.path == "/api/page":
            s = self._session((q.get("sid") or [""])[0])
            if s is None:
                return
            n = int((q.get("n") or ["1"])[0])
            try:
                z = min(max(float((q.get("z") or [ZOOM_APERCU])[0]), 0.5), 4.0)     # netteté demandée par l'aperçu
            except ValueError:
                z = ZOOM_APERCU
            doc = cv.ouvrir(s["octets"])
            try:
                if not 1 <= n <= len(doc):
                    return self._refus(404, "Page inexistante.")
                png = doc[n - 1].get_pixmap(matrix=pymupdf.Matrix(z, z)).tobytes("png")
            finally:
                doc.close()
            self._entetes(200, "image/png", len(png))
            return self.wfile.write(png)

        if url.path == "/api/telecharger":
            s = self._session((q.get("sid") or [""])[0])
            if s is None:
                return
            if not s.get("resultat"):
                return self._refus(409, "Aucun résultat à télécharger.")
            nom = Path(s["nom"]).stem + "_caviarde.pdf"
            self._entetes(200, "application/pdf", len(s["resultat"]), {
                "Content-Disposition": "attachment; filename*=UTF-8''" + urllib.parse.quote(nom)})
            return self.wfile.write(s["resultat"])

        self._refus(404, "Introuvable")

    # --- POST --------------------------------------------------------------
    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(url.query)
        if not self._autorise(q):
            return self._refus()
        corps = self._corps()
        if corps is None:
            return
        etat = self.etat

        try:
            if url.path == "/api/analyser":
                nom = urllib.parse.unquote(self.headers.get("X-Nom", "document.pdf")) or "document.pdf"
                try:
                    doc = cv.ouvrir(corps)
                    doc.close()
                except ValueError as e:
                    return self._refus(400, str(e))
                except Exception:
                    return self._refus(400, "Ce fichier n'est pas un PDF lisible.")
                sid = secrets.token_urlsafe(9)
                s = {"sid": sid, "octets": corps, "nom": nom, "inclure": [], "manuels": [],
                     "items": [], "resultat": None}
                etat.sessions[sid] = s
                return self._json(analyser_session(etat, s))

            donnees = json.loads(corps or b"{}")

            if url.path == "/api/quitter":
                self._json({"ok": True})
                etat.sessions.clear()
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            if url.path == "/api/liste":
                action = donnees.get("action", "lire")
                cat = donnees.get("cat", "autre") if donnees.get("cat") in CATS_LISTE else "autre"
                nouveaux = [m for m in (" ".join(p.split()) for p in str(donnees.get("texte", "")).splitlines())
                            if 2 <= len(m) <= 200]
                with etat.verrou:
                    mots = list(etat.mots)
                    if action == "ajouter":
                        vus = {m["texte"].casefold() for m in mots}
                        for t in nouveaux:
                            if t.casefold() not in vus and len(mots) < MOTS_MAX:
                                mots.append({"texte": t, "cat": cat}); vus.add(t.casefold())
                    elif action == "retirer":
                        sup = {t.casefold() for t in nouveaux}
                        mots = [m for m in mots if m["texte"].casefold() not in sup]
                    elif action != "lire":
                        return self._refus(400, "Action inconnue.")
                    if mots != etat.mots:
                        try:
                            ecrire_mots(mots)
                        except OSError:
                            return self._refus(500, "Impossible d'enregistrer la liste (dossier non accessible).")
                        etat.mots = mots
                return self._json({"mots": etat.mots, "fichier": str(fichier_mots())})

            s = self._session(donnees.get("sid", ""))
            if s is None:
                return

            if url.path == "/api/reanalyser":
                s["inclure"] = [c for c in donnees.get("inclure", []) if c in ("ORG", "LIEU")]
                return self._json(analyser_session(etat, s))

            if url.path == "/api/manuel":
                t = " ".join(str(donnees.get("texte", "")).split())
                if len(t) >= 2 and t not in s["manuels"]:
                    s["manuels"].append(t)
                return self._json(analyser_session(etat, s))

            if url.path == "/api/appliquer":
                ids = set(donnees.get("ids", []))
                dets = [cv.Detection(p, it["cat"], it["texte"], "web")
                        for it in s["items"] if it["id"] in ids for p in it["pages"]]
                doc = cv.ouvrir(s["octets"])
                try:
                    zones = zones_valides(donnees.get("zones", []), len(doc))
                    if not dets and not zones:
                        return self._refus(400, "Aucun élément sélectionné.")
                    octets, restes = cv.appliquer(doc, dets, zones=zones)
                finally:
                    doc.close()
                s["resultat"] = octets
                nb = len({(d.categorie, d.texte) for d in dets}) + len(donnees.get("zones", []))
                return self._json({"ok": True, "nb": nb, "taille": len(octets),
                                   "restes": sorted({(f"p. {d.page} (zone dessinée) : " if d.categorie == "ZONE"
                                                      else "dans la structure du PDF (note, signet…) : " if d.categorie == "OBJET"
                                                      else "") + d.texte for d in restes})})

            if url.path == "/api/oublier":
                etat.sessions.pop(s["sid"], None)
                return self._json({"ok": True})

        except Exception as e:  # message générique : jamais de contenu du document dans l'erreur
            return self._refus(500, f"Erreur interne ({type(e).__name__}).")
        self._refus(404, "Introuvable")


# --------------------------------------------------------------------------
def demarrer_serveur(port: int = 0):
    """Crée le serveur local (127.0.0.1 uniquement) et charge le modèle de langue en arrière-plan.

    Retourne (serveur, état, url) ; l'appelant lance serve_forever().
    """
    token = secrets.token_urlsafe(18)
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    etat = Etat(token, srv.server_address[1])
    Handler.etat = etat
    threading.Thread(target=etat.charger_ner, daemon=True).start()
    return srv, etat, f"http://127.0.0.1:{etat.port}/?t={token}"


def main():
    ap = argparse.ArgumentParser(description="Interface web locale du caviardeur PDF.")
    ap.add_argument("--port", type=int, default=0, help="port local (défaut : choisi automatiquement)")
    ap.add_argument("--sans-navigateur", action="store_true", help="n'ouvre pas le navigateur")
    args = ap.parse_args()

    srv, etat, url = demarrer_serveur(args.port)
    print("Caviardeur — interface locale (aucune donnée n'est envoyée sur Internet)")
    print(f"Adresse : {url}")
    print("Fermez avec le bouton « Quitter » de la page, ou Ctrl+C ici.")
    if not args.sans_navigateur:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        etat.sessions.clear()


if __name__ == "__main__":
    main()
