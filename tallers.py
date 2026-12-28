"""
Agenda Fonera — llista de tallers per a la web

Agafa del calendari els tallers que han de venir i els desa a
sortida/tallers.json. Es publica amb l'agenda i la web el llegeix d'allà.

Què hi surt:
  - Activitats amb la paraula «taller», «curs» o «curset» al títol.
  - Si la descripció té l'enllaç d'un Google Form, la web hi posa el botó.
  - Si el títol diu «Complet», surt com a ple i sense botó.
"""

import html
import json
import os
import re
from datetime import datetime, timezone

import avis_setmanal as avis
import generar_agenda as agenda

FITXER = os.path.join(agenda.CARPETA_SORTIDA, "tallers.json")
ES_TALLER = re.compile(r"\b(?:tallers?|curs(?:et)?s?|cursos)\b", re.I)
ES_COMPLET = re.compile(r"[\s\-–—:·]*[(\[]?\s*\bcomplet\b\s*[)\]!]*", re.I)


def enllac(bruta):
    """L'enllaç del Google Form, encara que sigui darrere d'una paraula («Inscriu-t'hi aquí»)."""
    m = re.search(r"https://(?:forms\.gle|docs\.google\.com/forms)/[^\s\"'<>]+", html.unescape(bruta))
    return m.group(0).rstrip(".,;)") if m else ""


def llista(bruts, ara):
    tallers = {}
    for ev in bruts:
        titol = html.unescape(ev.get("summary") or "").strip()
        inici, fi = ev.get("start", {}).get("dateTime"), ev.get("end", {}).get("dateTime")
        if (not inici or ev.get("status") == "cancelled" or not ES_TALLER.search(titol)
                or agenda.MARCA_PRIVAT.lower() in titol.lower()
                or datetime.fromisoformat(inici) <= ara):
            continue
        bruta = ev.get("description") or ""
        desc = html.unescape(agenda.neteja_descripcio(bruta))
        complet = bool(ES_COMPLET.search(titol))
        titol = ES_COMPLET.sub(" ", titol).strip(" -–—:·")
        sessio = {"inici": inici, "fi": fi or inici, "complet": complet}

        clau = (inici[:10], titol.lower())               # dues sessions el mateix dia: un sol taller
        if clau in tallers:
            tallers[clau]["sessions"].append(sessio)
            tallers[clau]["enllac"] = tallers[clau]["enllac"] or enllac(bruta)
            continue
        preu = avis.preu(desc)
        tallers[clau] = {
            "titol": titol,
            "resum": avis.resum(titol, desc)[0],
            "preu": re.sub(r"(\d)€", r"\1 €", preu.removeprefix("Preu: ").rstrip(".").replace(" / ", ", ")),
            "enllac": enllac(bruta),
            "sessions": [sessio],
        }
    return sorted(tallers.values(), key=lambda t: t["sessions"][0]["inici"])


def desa(bruts, ara=None):
    ara = ara or datetime.now(timezone.utc)
    dades = {"generat": ara.isoformat(timespec="seconds"), "tallers": llista(bruts, ara)}
    os.makedirs(agenda.CARPETA_SORTIDA, exist_ok=True)
    with open(FITXER, "w", encoding="utf-8") as f:
        json.dump(dades, f, ensure_ascii=False, indent=1)
    return len(dades["tallers"])
