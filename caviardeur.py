#!/usr/bin/env python3
"""caviardeur.py — caviardage automatique de PDF (100 % local).

Détecte noms, adresses et données personnelles (regex adaptées à la Belgique
+ reconnaissance d'entités spaCy), puis applique une VRAIE rédaction :
le texte sous les rectangles est supprimé du fichier, pas simplement masqué.

Exemples :
    python caviardeur.py dossier.pdf                    # -> dossier_caviarde.pdf
    python caviardeur.py dossier.pdf --dry-run          # liste ce qui serait masqué
    python caviardeur.py dossier.pdf --exclure ORG LOC  # ne pas masquer organisations/lieux
    python caviardeur.py dossier.pdf --garder "Liège" "SPRL Dupont"
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import warnings
from dataclasses import dataclass, asdict
from pathlib import Path

warnings.filterwarnings("ignore", category=FutureWarning)
import pymupdf  # noqa: E402

# --------------------------------------------------------------------------
# Détecteurs regex
# --------------------------------------------------------------------------
RUES = (
    r"rue|avenue|av\.|boulevard|bd|chauss[ée]e|chemin|route|place|impasse|allée|"
    r"quai|square|clos|cour|passage|ruelle|sentier|drève|rempart|faubourg"
)
_NL_VOIES = r"(?:straat|laan|weg|plein|steenweg|dreef|gracht|singel|kade|lei)"
_LOC = r"[A-ZÀ-Ý][\w'’\-]+(?:[ \-][A-ZÀ-Ý][\w'’\-]+)*"      # localité en casse titre

# Téléphones : séparateurs usuels (espace, espace insécable, point, tiret, barre oblique), tous optionnels sauf mention
_S = r"[ \u00a0\u202f.\-/]?"
_SR = r"[ \u00a0\u202f.\-/]"
_SN = r"(?:[ \u00a0\u202f.\-/]|\n(?=\d{2}))?"      # séparateur (y compris un retour à la ligne au milieu d'un numéro)
TEL_RX = (
    # international belge : +32 484 51 50 54, +32 4 84 51 50 54, +32 81 55 00 10, 0032 …, (0) facultatif
    rf"(?<![\d+])(?:\+|00)32{_SN}\(?0?\)?{_SN}\d(?:{_SN}\d){{7,8}}"
    # autres pays : +33 6 12 34 56 78, +41 22 555 01 44, +1 212 555 0198
    rf"|(?<![\d+])\+(?!32)[1-9]\d{{0,2}}(?:{_SN}\d){{7,11}}"
    # 5 groupes de 2 chiffres : 04.84.51.50.54 (mobile belge ou numéro français)
    rf"|(?<!\d)0\d(?:{_SR}\d{{2}}){{4}}"
    # mobile belge : 0484 51 50 54, 0484/51.50.54, 0484 515 054, 0484515054
    rf"|(?<!\d)04\d{{2}}{_S}\d{{2}}{_S}\d{{2}}{_S}\d{{2}}"
    rf"|(?<!\d)04\d{{2}}{_S}\d{{3}}{_S}\d{{3}}"
    # fixe belge : 04 224 12 34, (04) 224.12.34, 087/12.34.56
    rf"|(?<!\d)(?:\(0\d{{1,2}}\)|0\d{{1,2}}){_S}\d{{2,3}}(?:{_S}\d{{2}}){{2}}"
)
# Un numéro ne doit pas être coupé : aucun chiffre ne doit suivre (« 04.84.51.50 » + « .54 »)
TEL_RX = rf"(?:{TEL_RX})(?![\d])(?![.\-/]\d)"

PATTERNS: dict[str, re.Pattern] = {
    "EMAIL": re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    "IBAN": re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?\d{1,4})?\b"),
    # Registre national : AA.MM.JJ-XXX.CC
    "RRN": re.compile(r"\b\d{2}[. ]?\d{2}[. ]?\d{2}[- ]?\d{3}[. ]?\d{2}\b"),
    # Numéro d'entreprise / TVA belge
    "TVA_BCE": re.compile(r"\b(?:BE)?[ ]?0\d{3}[. ]?\d{3}[. ]?\d{3}\b", re.I),
    "TEL": re.compile(TEL_RX),
    # Plaque belge : 1-ABC-123 (actuelle), ABC-123 (ancienne)
    "PLAQUE": re.compile(r"\b[12]-[A-Z]{3}-\d{3}\b"),
    "DATE_NAISSANCE": re.compile(
        r"(?:n[ée]e?(?:[ \t]+à[ \t]+[A-ZÀ-Ý][\w'’\-]+(?:[ \-][A-ZÀ-Ý][\w'’\-]+)*)?\s+le|date\s+de\s+naissance\s*:?|geboren\s+op)\s*"
        r"(\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}|\d{1,2}\s+\w+\s+\d{4})",
        re.I,
    ),
    # Adresse : « Rue de la Paix 12/B, 4000 Liège » (rue + n° + CP + localité optionnels)
    "ADRESSE": re.compile(
        rf"\b(?:{RUES})\s+(?:[\w'’.\-]+\s+){{0,5}}?[\w'’.\-]+,?\s+\d{{1,4}}\s?(?:[/\-]?\s?[A-Za-z]\b|/\d+|bte\s?\d+|bus\s?\d+)?"
        rf"(?:,?\s*(?:bo[iî]te|bte|bus|apt|app|appt)\.?\s*\w{{1,4}})?"
        rf"(?:,?\s+\d{{4}}\s+[A-ZÀ-Ý][\w'’\-]+(?:[ \-][A-ZÀ-Ý][\w'’\-]+)*)?",
        re.I,
    ),
    # CP + localité sur la même ligne, localité en casse titre (évite « 7034 TVA » en fin d'IBAN)
    "CP_LOCALITE": re.compile(
        r"(?<![\d.] )(?<!\d)\b[1-9]\d{3}[ \t]+[A-ZÀ-Ý][a-zà-ÿ]+(?![A-Za-zÀ-ÿ])"
        r"(?:[\-' ’](?:[A-ZÀ-Ý][\wà-ÿ'’]*|(?:de|la|le|les|sur|en|lez|aux|du|des|d|l)(?![\wà-ÿ])))*"),
    # N° + rue en tête (« 44 chaussée des Ateliers, 1300 Wavre », « 14 rue des Mésanges, boîte 3, 5000 Namur »)
    "ADRESSE#numavant": re.compile(
        rf"(?i:\b\d{{1,4}}(?:[ \t]?[A-Za-z]\b|/\d+)?,?[ \t]+(?:{RUES})[ \t]+(?:[\w'’.\-]+[ \t]+){{0,5}}?[\w'’.\-]+"
        rf"(?:,[ \t]*(?:bo[iî]te|bte|bus|apt|app|appt)\.?[ \t]*\w{{1,4}})?,?[ \t]+)\d{{4}}[ \t]+{_LOC}"),
    # Rues néerlandaises (mot composé) : « Kerkstraat 12, 9000 Gent »
    "ADRESSE#nl": re.compile(
        rf"\b[A-ZÀ-Ý][a-zà-ÿ'’\-]{{2,}}{_NL_VOIES}[ \t]+\d{{1,4}}[ \t]?[A-Za-z]?\b(?:,?[ \t]+\d{{4}}[ \t]+{_LOC})?"),

    # --- Mises en page de rapports PEB (étiquette et valeur sur des lignes distinctes) ---
    # Les clés « CATEGORIE#suffixe » permettent plusieurs motifs par catégorie ; groupe « v » = partie à masquer.
    # Ligne d'adresse commençant par un type de voie, avec ou sans numéro (« Rue Dessus les Prés B-4530 VAUX-ET-BORSET »)
    "ADRESSE#ligne": re.compile(
        r"(?m)^(?:Rue|Avenue|Boulevard|Chaussée|Chemin|Route|Place|Impasse|Allée|Quai|Square|Clos|"
        r"Straat|Laan|Steenweg)[ \t]+[^\n]{3,70}$"),
    # Parcelle cadastrale : toute la ligne contenant « Section A / N°348A »
    "CADASTRE": re.compile(r"(?m)^[^\n]*\bSection[ \t]+[A-Z][ \t]*/[ \t]*N°[ \t]*\d+\w*[^\n]*$"),
    # Formulaires PEB : « Nom » seul sur sa ligne, valeur à la ligne suivante, puis « Prénom Mélina »
    "PERSONNE#nomligne": re.compile(
        r"(?m)^[ \t]*Nom[ \t]*\n[ \t]*(?P<v>[A-ZÀ-Ý][\wà-ÿ'’\-]+(?:[ \t]+[A-ZÀ-Ý][\wà-ÿ'’\-]+){0,2})[ \t]*\n(?=[ \t]*Pr[ée]nom)"),
    "PERSONNE#prenom": re.compile(
        r"(?m)^[ \t]*Pr[ée]noms?[ \t]*:?[ \t]+(?P<v>[A-ZÀ-Ý][\wà-ÿ'’\-]+(?:[ \t]+[A-ZÀ-Ý][\wà-ÿ'’\-]+){0,2})[ \t]*$"),
    # Références cadastrales : « GRACE-HOLLOGNE 2 DIV/A/72/T/3 » (division/section/numéro), derrière l'étiquette ou seules
    "CADASTRE#ref": re.compile(
        r"(?i:r[ée]f[ée]rences?[ \t]+cadastrales?[ \t]*:?[ \t]*\n?[ \t]*)(?P<v>[^\n]*\d[^\n]{0,60})"),
    "CADASTRE#div": re.compile(r"\b[A-ZÀ-Ý][A-ZÀ-Ý\-' ]{2,40}?[ \t]*\d{0,2}[ \t]*DIV/[A-Z0-9]{1,3}(?:/[A-Z0-9]{1,6}){1,4}\b"),
    # Capakey : 63023A0072/00T003 (INS + section + numéro), avec ou sans séparateurs
    "CADASTRE#capakey": re.compile(r"\b\d{5}[A-Z]\d{4}[/_ ]?\d{2}[A-Z_]\d{3}\b"),
    "CADASTRE#etiquette": re.compile(
        r"(?i:\b(?:capakey|parcelle(?:[ \t]+cadastrale)?|n[°o]\.?[ \t]+cadastral|matrice[ \t]+cadastrale)[ \t]*(?:n[°o]\.?)?[ \t]*:[ \t]*)"
        r"(?P<v>[^\n]*\d[^\n]{0,40})"),
    "CP_LOCALITE#cp": re.compile(r"(?i)Code[ \t]+Postal[ \t]*:?[ \t]*(?P<v>[1-9]\d{3})\b"),
    "CP_LOCALITE#loc": re.compile(r"(?im)^Localit[ée][ \t]*(?::[ \t]*|\n[ \t]*)(?!(?:Pays|T[ée]l[ée]phone|Fax|Courriel|E-?mail|Adresse|Code|Postal|Nom|Pr[ée]nom|Ville|Belgique)\b)(?P<v>[^\n]{2,50})$"),
    # Nom de projet de type « 29-CHEVIGNE_HUMBLET » (numéro + patronyme en majuscules)
    "PROJET": re.compile(r"\b\d{1,4}-[A-ZÀ-Ý]{3,}(?:[_\-][A-ZÀ-Ý]{2,})+\b"),

    # --- Identifiants professionnels, bancaires et de paiement ---
    # N° d'agrément PEB (« PEB-00000 »), puis tout numéro derrière « agrément », « ITAA », « IPCF », « matricule »…
    "AGREMENT": re.compile(r"\bPEB[\-_]\d{5,6}\b"),
    "AGREMENT#etiquette": re.compile(
        r"(?i:\b(?:agr[ée]ment|agr[ée]ation|ITAA|IPCF|n[°o]\.?[ \t]+d['’]ordre)\b[^\n\d]{0,30}?)"
        r"(?P<v>[A-Z]{1,6}[\-/ ]?\d[\d./\-]{2,12}|\d[\d./\- ]{3,14}\d)(?!\d)"),
    "AGREMENT#certificat": re.compile(r"(?i:certificat[ \t]+PEB[ \t]+n[°o]\.?[ \t]*)(?P<v>\d[\d\-]{8,30}\d)"),
    # BIC / SWIFT : code belge reconnaissable seul (GEBABEBB…), ou n'importe quel code derrière « BIC » / « SWIFT »
    "BIC": re.compile(r"\b[A-Z]{4}BE[A-Z0-9]{2}(?:[A-Z0-9]{3})?\b"),
    "BIC#etiquette": re.compile(r"(?i:\b(?:BIC|SWIFT)\b[ \t]*(?:code)?[ \t]*(?:n[°o]\.?)?[ \t]*:?[ \t]*)(?P<v>[A-Z0-9]{6,12})\b"),
    # Communication structurée belge : +++123/4567/89012+++ ou ***…***, nue, ou derrière « Communication : »
    "COMMUNICATION": re.compile(r"(?:\+{3}|\*{3})[ \t]*[\d/ .\-]{8,20}[ \t]*(?:\+{3}|\*{3})"),
    "COMMUNICATION#nue": re.compile(r"(?<![\d/])\d{3}/\d{4}/\d{5}(?![\d/])"),
    "COMMUNICATION#etiquette": re.compile(
        r"(?i:(?:communication(?:[ \t]+structur[ée]e)?|\bOGM\b|r[ée]f[ée]rence[ \t]+de[ \t]+paiement)[ \t]*(?::|n[°o]\.?)?[ \t]*)"
        r"(?P<v>\d{3}[ /.\-]?\d{4}[ /.\-]?\d{5}|\d{12})(?!\d)"),

    # --- Adresses IP et adresses MAC ---
    "IP": re.compile(r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\d]|\.\d)"),
    "IP#mac": re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b"),

    # --- Mots de passe, clés, jetons et codes d'accès ---
    "SECRET": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "SECRET#jwt": re.compile(r"\beyJ[\w\-]{8,}\.[\w\-]{8,}\.[\w\-]{8,}(?:\n[\w\-]{3,})?"),
    "SECRET#etiquette": re.compile(
        r"(?i:\b(?:mot[ \t]+de[ \t]+passe|password|passwd|mdp|secret|token|jeton|api[ _\-]?key|cl[ée][ \t]+(?:d['’]api|secr[èe]te|priv[ée]e))"
        r"(?:[ \t]+(?:temp(?:oraire)?\.?|provisoire|initial))?[ \t]*\n?[ \t]*[:=][ \t]*\n?[ \t]*)(?P<v>[^\s,;)]{5,199}[^\s,;).])"),
    "SECRET#code": re.compile(
        r"(?i:\bcode[ \t]+(?:pin|secret|confidentiel|d['’]acc[èe]s|d['’]interphone|porte|alarme|wifi)\b[^\n\d]{0,40}?)(?P<v>#?\d{3,10})\b"),

    # --- Numéros de client, contrat, police, dossier… (derrière leur intitulé) ---
    "REFERENCE": re.compile(r"(?<![\d\-])\d{3}-\n?\d{7}-\n?\d{2}(?![\d\-])"),      # n° de carte d'identité belge
    "REFERENCE#etiquette": re.compile(
        r"(?i:\b(?:client|abonn[ée]|contrat|police|sinistre|dossier(?:[ \t]+patient)?|compte|membre|licence|permis(?:[ \t]+de[ \t]+conduire)?|"
        r"facture|fiche|mandat|carte(?:[ \t]+d['’]identit[ée])?|badge|passeport|ch[âa]ssis|VIN|ONSS|INAMI|RIZIV|matricule|compteur|EAN|"
        r"commande|[ée]l[èe]ve|patient|ticket|incident|identifiant|r[ée]f(?:[ée]rence)?|nos?[ \t]+r[ée]f)\b[^\d]{0,25}?)"
        r"(?P<v>(?!\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}\b)(?!\d{4}-\d{2}-\d{2}\b)"
        r"(?:(?=[A-Z0-9\-/._]*[A-Z\-/_])(?=[A-Z0-9\-/._]*\d{2})[A-Z0-9][A-Z0-9\-/._]{3,30}[A-Z0-9]|\d{6,20}))"),
    "REFERENCE#compte": re.compile(
        r"(?i:\b(?:compte(?:[ \t]+(?:utilisateur|compromis|de[ \t]+service))?|login|utilisateur|user(?:name)?)[ \t]*:[ \t]*)"
        r"(?P<v>[a-z][\w]*[._][\w.]{1,30})\b"),
    "REFERENCE#vin": re.compile(
        r"\b(?=[A-HJ-NPR-Z0-9]*\d[A-HJ-NPR-Z0-9]*\d[A-HJ-NPR-Z0-9]*\d)"
        r"(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z][A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z][A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{17}\b"),

    # --- Profils en ligne ---
    "WEB": re.compile(r"(?i)\b(?:https?://)?(?:www\.)?(?:linkedin\.com/(?:in|pub|company)|facebook\.com|instagram\.com|twitter\.com|x\.com|github\.com|tiktok\.com/@)/[\w.\-%/@]{3,80}"),

    # --- Nom de naissance : « née MARTIN » ---
    "PERSONNE#nee": re.compile(r"(?i:\bn[ée]e[ \t]+)(?!(?i:le|à|en|au|vers|dans)\b)(?P<v>[A-ZÀ-Ý][\wà-ÿ'’\-]{2,})"),
    # Lieu de naissance : « né à Gand »
    "DATE_NAISSANCE#lieu": re.compile(r"(?i:\bn[ée]e?[ \t]+à[ \t]+)(?P<v>[A-ZÀ-Ý][\w'’\-]+(?:[ \-][A-ZÀ-Ý][\w'’\-]+)*)"),
}

# Mapping spaCy -> catégories (fr_core_news : PER, LOC, ORG, MISC)
NER_LABELS = {"PER": "PERSONNE", "LOC": "LIEU", "ORG": "ORG"}

TITRES = re.compile(r"\b(?:M\.|(?i:Mme|Mlle|Monsieur|Madame|Mademoiselle|Docteur|Professeur|Inspecteur)\.?|"
                    r"Me\.?|ME\.?|Ma[iî]tre|Dr\.?|DR\.?|Pr\.?|Prof\.?|Insp\.?|Cdt\.?)[ \t]+"
                    r"([A-ZÀ-Ý][\wà-ÿ'’\-]+(?:[ \t]+[A-ZÀ-Ý][\wà-ÿ'’\-]+){0,3})")


# Début de date (jj/mm/aa, jj.mm.aaaa…) : écarte les « faux téléphones » type 09/12/26 22:41
DATE_PREFIXE = re.compile(r"^(?:0?[1-9]|[12]\d|3[01])[/.\-](?:0?[1-9]|1[0-2])[/.\-]\d{2,4}\b")
# ... mais « 04.12.12.34.56 » (5 groupes de 2 chiffres) est un téléphone, pas une date
CINQ_GROUPES = re.compile(r"0\d(?:[ \u00a0\u202f.\-/]\d{2}){4}")

# « Étiquette : valeur » fréquent dans les rapports PEB, contrats, PV
ETIQUETTES = re.compile(
    r"(?im)^[ \t]*(?P<label>(?:nom(?:\s+et\s+pr[ée]nom)?|pr[ée]nom|propri[ée]taire|ma[iî]tre\s+d(?:e\s+l)?['’]\s?ouvrage|"
    r"demandeur|commanditaire|client|certificateur|auteur|signataire|locataire|vendeur|acqu[ée]reur|"
    r"adresse(?:\s+du\s+(?:bien|chantier|propri[ée]taire))?|rue|localisation|situation\s+du\s+bien|domicile|"
    r"si[èe]ge)[^:\n]{0,25}?)[ \t]*:[ \t]*(?P<valeur>[^\n]{3,80})$"
)


# Sigles et mots en capitales qui ne sont pas des noms de famille
MAJUSCULES_TECHNIQUES = {"peb", "tva", "htva", "tvac", "bce", "iban", "bic", "rgie", "codt", "nbn", "cstc", "wtcb", "epb",
                         "pdf", "umax", "itaa", "ipcf", "iec", "spw", "pv", "sprl", "srl", "sa", "asbl", "nv", "bv"}
_PRENOM = re.compile(r"[A-ZÀ-Ý][a-zà-ÿ'’]{2,}(?:-[A-ZÀ-Ý][a-zà-ÿ'’]{1,})*|[A-ZÀ-Ý]\.")
_PARTICULE = re.compile(r"(?:de|du|van|von|der|den|le|la)")
_NOM_MAJ = re.compile(r"[A-ZÀ-Ý]{3,}(?:-[A-ZÀ-Ý]{2,})*")


def nom_plausible(t: str, ignorer: set[str]) -> bool:
    """Filtre strict pour les « personnes » trouvées par le NER : prénom + nom.

    Accepte « Jean Dupont », « Marie-Claire Lambert » et « Thibault BUCHE » (nom de famille en capitales,
    à condition qu'un prénom en casse titre l'accompagne). Écarte les mots techniques isolés (Plafond, Umax,
    Mortier…), les sigles et les doublons (« Maçonnerie Maçonnerie »).
    """
    mots = t.split()
    if len(mots) < 2 or len(mots) > 4:
        return False
    if len({m.lower() for m in mots}) < len(mots):
        return False
    prenoms = capitales = 0
    for m in mots:
        if m.lower() in ignorer:
            return False
        if _PARTICULE.fullmatch(m):
            continue
        if _PRENOM.fullmatch(m):
            prenoms += 1
        elif _NOM_MAJ.fullmatch(m) and m.lower() not in MAJUSCULES_TECHNIQUES:
            capitales += 1
        else:
            return False
    return prenoms >= 1 and capitales <= 2


TOUTES = ["EMAIL", "IBAN", "BIC", "COMMUNICATION", "RRN", "TVA_BCE", "TEL", "PLAQUE", "DATE_NAISSANCE",
          "ADRESSE", "CP_LOCALITE", "CADASTRE", "PROJET", "AGREMENT", "REFERENCE", "SECRET", "IP", "WEB",
          "PERSONNE", "LIEU", "ORG"]


@dataclass
class Detection:
    page: int
    categorie: str
    texte: str
    source: str  # regex | ner


# --------------------------------------------------------------------------
def _dossier_ressources() -> Path:
    """Dossier des fichiers embarqués : celui du script, ou celui de l'application empaquetée (PyInstaller)."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def charger_ner():
    try:
        import spacy
    except ImportError:
        return None
    # Application empaquetée : le modèle français est livré dans le dossier « modele_fr »
    embarque = _dossier_ressources() / "modele_fr"
    if embarque.exists():
        try:
            return spacy.load(embarque, disable=["lemmatizer"])
        except Exception:
            pass
    for modele in ("fr_core_news_lg", "fr_core_news_md", "fr_core_news_sm"):
        try:
            return spacy.load(modele, disable=["lemmatizer"])
        except OSError:
            continue
    return None


def detecter(texte: str, page: int, nlp, categories: set[str], garder: set[str],
             ignorer: set[str] = frozenset()) -> list[Detection]:
    trouves: dict[tuple[str, str], Detection] = {}

    def ajouter(cat: str, t: str, src: str):
        t = re.sub(r"\s+", " ", t).strip(" ,;:")
        if len(t) < 3 or cat not in categories:
            return
        if t.lower() in garder:
            return
        trouves.setdefault((cat, t), Detection(page, cat, t, src))

    for cle, rx in PATTERNS.items():
        cat = cle.split("#")[0]
        for m in rx.finditer(texte):
            if "v" in rx.groupindex:
                val = m.group("v")
            else:
                val = m.group(1) if cat == "DATE_NAISSANCE" else m.group(0)
            # Une date (+ heure) d'impression n'est pas un numéro de téléphone
            if cat == "TEL" and DATE_PREFIXE.match(val.strip()) and not CINQ_GROUPES.fullmatch(val.strip()):
                continue
            ajouter(cat, val, "regex")

    for m in TITRES.finditer(texte):
        ajouter("PERSONNE", m.group(1), "regex")

    # Valeurs derrière une étiquette de formulaire (« Propriétaire : Jean Dupont »)
    for m in ETIQUETTES.finditer(texte):
        cat = "ADRESSE" if re.match(r"(?i)adresse|rue|localisation|situation|domicile|siège",
                                    m.group("label")) else "PERSONNE"
        ajouter(cat, m.group("valeur"), "etiquette")

    if nlp is not None:
        # spaCy supporte mal les très longs textes d'un coup : on découpe par paragraphe
        for bloc in re.split(r"\n\s*\n", texte):
            if not bloc.strip():
                continue
            for ent in nlp(bloc).ents:
                cat = NER_LABELS.get(ent.label_)
                if cat is None:
                    continue
                t = ent.text.strip()
                # Filtre le bruit fréquent : mots isolés en minuscules, 1 seul mot court pour PER
                if re.search(r"[\d\n@:]", t):
                    continue
                if cat == "PERSONNE" and not nom_plausible(t, ignorer):
                    continue
                ajouter(cat, t, "ner")
    dets = sorted(trouves.values(), key=lambda d: -len(d.texte))
    gardes: list[Detection] = []
    for d in dets:
        bas = d.texte.lower()
        englobants = [g for g in gardes if bas in g.texte.lower()]
        if englobants:
            # On ne l'écarte que si toutes ses occurrences sont déjà couvertes par une détection plus longue
            # (sinon « 4530 » isolé resterait visible alors que « B-4530 VAUX… » est masqué).
            low = texte.lower()
            couvertes = sum(low.count(g.texte.lower()) * g.texte.lower().count(bas) for g in englobants)
            if low.count(bas) <= couvertes:
                continue
        gardes.append(d)
    return gardes


def _blocs_caracteres(page):
    """Pour chaque bloc de texte : liste de lignes, chaque ligne = [(caractère, rectangle)]."""
    blocs = []
    for b in page.get_text("rawdict")["blocks"]:
        if b.get("type") != 0:
            continue
        lignes = [[(c["c"], pymupdf.Rect(c["bbox"])) for sp in l["spans"] for c in sp["chars"]]
                  for l in b["lines"]]
        blocs.append(lignes)
    return blocs


def _rects_caracteres(page, texte: str, cache: dict | None = None) -> list["pymupdf.Rect"]:
    """Localise un texte via les positions réelles des caractères (insensible à la casse et aux espaces).

    Plus fiable que page.search_for, qui renvoie parfois des zones fausses quand l'ordre du flux de
    contenu du PDF diffère de l'ordre de lecture. Gère un texte coupé sur plusieurs lignes.
    """
    cle = page.number
    if cache is not None and cle in cache:
        blocs = cache[cle]
    else:
        blocs = _blocs_caracteres(page)
        if cache is not None:
            cache[cle] = blocs

    def mini(c: str) -> str:
        m = c.lower()
        return m if len(m) == 1 else c

    aiguille = re.sub(r"\s+", " ", texte.strip()).lower()
    if not aiguille:
        return []
    rects: list[pymupdf.Rect] = []
    for lignes in blocs:
        seq: list[tuple[str, "pymupdf.Rect | None", int]] = []   # (caractère, rect, n° de ligne)
        for i, ligne in enumerate(lignes):
            if i:
                seq.append((" ", None, i))
            for c, r in ligne:
                seq.append((mini(c) if not c.isspace() else " ", r, i))
        # normalisation des espaces multiples
        norm = [x for j, x in enumerate(seq) if not (x[0] == " " and j and seq[j - 1][0] == " ")]
        hay = "".join(x[0] for x in norm)
        debut = hay.find(aiguille)
        while debut != -1:
            par_ligne: dict[int, pymupdf.Rect] = {}
            for c, r, i in norm[debut:debut + len(aiguille)]:
                if r is not None and not r.is_empty:
                    par_ligne[i] = par_ligne[i] | r if i in par_ligne else pymupdf.Rect(r)
            rects.extend(par_ligne.values())
            debut = hay.find(aiguille, debut + len(aiguille))
    return rects


def rects_pour(page: "pymupdf.Page", texte: str, cache: dict | None = None) -> list["pymupdf.Rect"]:
    """Retrouve les rectangles d'un texte, y compris s'il est coupé sur plusieurs lignes."""
    rects = _rects_caracteres(page, texte, cache)
    if rects:
        return rects
    rects = page.search_for(texte)
    if rects:
        return rects
    # Repli : on cherche par segments de ≥ 3 caractères
    out = []
    for morceau in re.split(r"[\n,]+", texte):
        morceau = morceau.strip()
        if len(morceau) >= 3:
            out.extend(_rects_caracteres(page, morceau, cache) or page.search_for(morceau))
    return out


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", t).lower()


def ouvrir(entree) -> "pymupdf.Document":
    """Ouvre un PDF depuis un chemin ou des octets (dans ce cas, rien n'est écrit sur disque)."""
    if isinstance(entree, (bytes, bytearray)):
        doc = pymupdf.open(stream=bytes(entree), filetype="pdf")
    else:
        doc = pymupdf.open(entree)
    if doc.needs_pass:
        doc.close()
        raise ValueError("PDF protégé par mot de passe.")
    return doc


def analyser(doc, categories: set[str], garder=frozenset(), ignorer=frozenset(), nlp=None):
    """Détecte les données personnelles, page par page. Retourne (détections, pages sans texte)."""
    toutes: list[Detection] = []
    sans_texte: list[int] = []
    for page in doc:
        texte = page.get_text("text")
        if not texte.strip():
            sans_texte.append(page.number + 1)
            continue
        toutes.extend(detecter(texte, page.number + 1, nlp, categories, garder, ignorer))
    return toutes, sans_texte


def chercher_texte(doc, texte: str, categorie: str = "MANUEL") -> list[Detection]:
    """Détections « manuelles » : une par page où le texte apparaît."""
    return [Detection(p.number + 1, categorie, texte, "manuel")
            for p in doc if _rects_caracteres(p, texte) or p.search_for(texte)]


def etendre(doc, dets: list[Detection]) -> list[Detection]:
    """Propage chaque texte détecté aux autres pages où il apparaît (un nom vu p.1 est masqué partout).

    Les valeurs courtes (< 5 caractères) ou purement numériques ne sont pas propagées : « 4530 »
    pourrait masquer par erreur un nombre d'un tableau de calcul.
    """
    vus = {(d.page, d.categorie, d.texte) for d in dets}
    out = list(dets)
    cibles = {(d.categorie, d.texte) for d in dets}
    # Un nom apparaît souvent sous une autre forme : « DUPONT Jean-Luc », « H. Vandermeulen »
    for cat, texte in list(cibles):
        mots = texte.split()
        if cat == "PERSONNE" and 2 <= len(mots) <= 3 and all(m[:1].isalpha() for m in mots):
            for v in (" ".join(mots[-1:] + mots[:-1]), f"{mots[0][0]}. {mots[-1]}"):
                if len(mots[-1]) >= 4:
                    cibles.add((cat, v))
    for cat, texte in cibles:
        if len(texte) < 5 or re.fullmatch(r"[\d\s.,/\-]+", texte):
            continue
        for page in doc:
            cle = (page.number + 1, cat, texte)
            if cle not in vus and (_rects_caracteres(page, texte) or page.search_for(texte)):
                out.append(Detection(page.number + 1, cat, texte, "propage"))
                vus.add(cle)
    return out


def audit_brut(doc, textes: list[str]) -> list[str]:
    """Cherche les textes masqués dans tous les objets du PDF (annotations, signets, métadonnées, flux…).

    Retourne la liste des textes retrouvés (donc à traiter). Ignore valeurs courtes ou numériques,
    comme la propagation, pour éviter les fausses alertes.
    """
    cibles = {_norm(t) for t in textes if len(t) >= 5 and not re.fullmatch(r"[\d\s.,/\-]+", t)}
    if not cibles:
        return []
    rx = re.compile("|".join(re.escape(c) for c in sorted(cibles, key=len, reverse=True)))
    trouves: set[str] = set()
    for x in range(1, doc.xref_length()):
        try:
            obj = doc.xref_object(x, compressed=False) or ""
            morceaux = [obj]
            if doc.xref_is_stream(x) and not re.search(r"/Subtype\s*/(Image|Type1C|CIDFontType0C|OpenType)|/Length1", obj):
                flux = doc.xref_stream(x) or b""
                if len(flux) < 8_000_000:
                    morceaux.append(flux.decode("latin-1", "ignore"))
        except Exception:
            continue
        for m in morceaux:
            trouves.update(rx.findall(_norm(m)))
    return sorted(trouves)


def pages_avec_images(doc, aire_min: float = 4000.0) -> list[int]:
    """Pages contenant une image assez grande pour porter du texte (non lu, donc non masqué automatiquement)."""
    out = []
    for page in doc:
        for im in page.get_image_info():
            x0, y0, x1, y1 = im["bbox"]
            if (x1 - x0) * (y1 - y0) >= aire_min:
                out.append(page.number + 1)
                break
    return out


def appliquer(doc, dets: list[Detection], sortie: Path | None = None, propager: bool = True, zones=()):
    """Applique la rédaction (le texte est supprimé du fichier), nettoie les métadonnées, puis VÉRIFIE.

    zones : zones dessinées à la main, [(n° de page à partir de 1, (x0, y0, x1, y1) en points PDF)] ;
    le texte et les images sous chaque zone sont supprimés, comme pour une détection.

    Retourne (octets du PDF si sortie est None, liste des détections encore lisibles dans le résultat).
    """
    if propager:
        dets = etendre(doc, dets)
    par_page: dict[int, list[Detection]] = {}
    for d in dets:
        par_page.setdefault(d.page, []).append(d)

    par_zone: dict[int, list["pymupdf.Rect"]] = {}
    for num, r in zones:
        rect = pymupdf.Rect(r) & doc[num - 1].rect          # borne la zone à la page
        if not rect.is_empty:
            par_zone.setdefault(num, []).append(rect)

    cache: dict[int, dict] = {}
    for num in sorted(set(par_page) | set(par_zone)):
        page = doc[num - 1]
        cache_page = cache.setdefault(num, {})
        for d in par_page.get(num, []):
            for r in rects_pour(page, d.texte, cache_page):
                page.add_redact_annot(r + (-1, -1, 1, 1), fill=(0, 0, 0))
        for r in par_zone.get(num, []):
            page.add_redact_annot(r, fill=(0, 0, 0))
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)

    # Commentaires/notes et signets peuvent contenir des noms : on les supprime
    for page in doc:
        for a in list(page.annots() or []):
            page.delete_annot(a)
    doc.set_toc([])

    # Métadonnées (auteur, titre, XMP...) + contenus cachés
    doc.set_metadata({})
    doc.del_xml_metadata()
    doc.scrub(metadata=True, attached_files=True, embedded_files=True,
              javascript=True, thumbnails=True, hidden_text=True, redact_images=0)

    if sortie is None:
        octets = doc.tobytes(garbage=4, deflate=True, clean=True)
        res = ouvrir(octets)
    else:
        doc.save(sortie, garbage=4, deflate=True, clean=True)
        octets, res = None, ouvrir(sortie)

    # Vérification : relit le fichier produit et cherche ce qui devait disparaître
    restes: list[Detection] = []
    for num, liste in par_page.items():
        contenu = _norm(res[num - 1].get_text())
        restes.extend(d for d in liste if _norm(d.texte) in contenu)
    for num, rects in par_zone.items():
        for r in rects:
            mots = [m[4] for m in res[num - 1].get_text("words", clip=r)]
            if mots:
                restes.append(Detection(num, "ZONE", " ".join(mots), "zone"))
    # Audit brut : les textes masqués ne doivent plus figurer dans AUCUN objet du fichier
    for t in audit_brut(res, [d.texte for d in dets]):
        restes.append(Detection(0, "OBJET", t, "audit"))
    res.close()
    return octets, restes


def caviarder(entree: Path, sortie: Path, args) -> list[Detection]:
    categories = set(args.categories) - set(args.exclure)
    garder = {g.lower() for g in args.garder}
    ignorer = {l.strip().lower() for l in args.ignorer.read_text(encoding='utf-8').splitlines() if l.strip()} \
        if args.ignorer else set()
    nlp = None if args.sans_ner else charger_ner()
    if nlp is None and not args.sans_ner:
        print("⚠ spaCy / modèle français absent : noms propres non détectés "
              "(pip install spacy && python -m spacy download fr_core_news_md)", file=sys.stderr)

    try:
        doc = ouvrir(entree)
    except ValueError as e:
        sys.exit(str(e))

    toutes, sans_texte = analyser(doc, categories, garder, ignorer, nlp)
    for t in getattr(args, "masquer", []):
        toutes.extend(chercher_texte(doc, t))
    if sans_texte:
        print(f"⚠ Pages sans texte extractible (scan ? non pris en charge) : {sans_texte}", file=sys.stderr)
    avec_images = pages_avec_images(doc)
    if avec_images:
        print(f"⚠ Images sur les pages {avec_images} : le texte contenu dans une image n'est ni lu ni masqué "
              "automatiquement (utilisez une zone dessinée dans l'interface).", file=sys.stderr)

    if not args.dry_run:
        _, restes = appliquer(doc, toutes, sortie)
        if restes:
            print("⚠ Encore présent dans le fichier produit : "
                  + ", ".join(sorted({d.texte for d in restes})), file=sys.stderr)
    doc.close()
    return toutes


# --------------------------------------------------------------------------
def main():
    toutes = TOUTES
    ap = argparse.ArgumentParser(description="Caviardage automatique de PDF (local).")
    ap.add_argument("pdf", type=Path)
    ap.add_argument("-o", "--sortie", type=Path)
    ap.add_argument("--dry-run", action="store_true", help="liste les détections sans écrire de PDF")
    ap.add_argument("--categories", nargs="+", default=[c for c in toutes if c not in ("LIEU", "ORG")],
                    choices=toutes, help="catégories à masquer (défaut : tout sauf LIEU et ORG)")
    ap.add_argument("--inclure", nargs="+", default=[], choices=toutes,
                    help="catégories supplémentaires (ex. --inclure ORG LIEU)")
    ap.add_argument("--exclure", nargs="+", default=[], choices=toutes)
    ap.add_argument("--garder", nargs="+", default=[], metavar="TEXTE",
                    help="chaînes à ne jamais masquer (liste blanche)")
    ap.add_argument("--masquer", nargs="+", default=[], metavar="TEXTE",
                    help="chaînes supplémentaires à masquer partout (ex. un identifiant de dossier)")
    ap.add_argument("--ignorer", type=Path, metavar="FICHIER.txt",
                    help="fichier de mots (un par ligne) jamais pris pour des noms, ex. vocabulaire technique")
    ap.add_argument("--sans-ner", action="store_true", help="regex uniquement (pas de spaCy)")
    ap.add_argument("--rapport", type=Path, help="écrit un rapport JSON des détections")
    args = ap.parse_args()
    args.categories = list(dict.fromkeys(args.categories + args.inclure))

    sortie = args.sortie or args.pdf.with_name(args.pdf.stem + "_caviarde.pdf")
    dets = caviarder(args.pdf, sortie, args)

    par_cat: dict[str, int] = {}
    for d in dets:
        par_cat[d.categorie] = par_cat.get(d.categorie, 0) + 1
        if args.dry_run:
            print(f"p.{d.page:<3} {d.categorie:<15} {d.texte}   [{d.source}]")
    print(f"\n{len(dets)} éléments détectés : " + ", ".join(f"{k}={v}" for k, v in sorted(par_cat.items())))
    if not args.dry_run:
        print(f"→ {sortie}")
    if args.rapport:
        args.rapport.write_text(json.dumps([asdict(d) for d in dets], ensure_ascii=False, indent=2),
                                encoding="utf-8")
        print(f"Rapport : {args.rapport}  (contient les données détectées : à protéger)")


if __name__ == "__main__":
    main()
