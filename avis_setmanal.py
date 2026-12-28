"""
Agenda Fonera — avís setmanal

Llegeix el mateix calendari que l'agenda, redacta el resum de la setmana i
l'envia a Telegram amb els cartells. No fa servir cap servei de pagament.

Ús:
    python avis_setmanal.py                      -> només ho mostra, no envia res
    python avis_setmanal.py --mode previ         -> a qui l'ha de revisar (un xat o un grup)
    python avis_setmanal.py --mode publica       -> al canal públic
    ... --des-de 2026-12-22 --dies 10            -> un altre període (festes, etc.)

Al calendari, si la descripció d'una activitat té una línia que comença per
"Resum:", l'avís fa servir aquesta frase tal com està escrita.
"""

import argparse
import hashlib
import html
import json
import os
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests

import generar_agenda as agenda

try:
    ZONA = ZoneInfo("Europe/Madrid")
except Exception:            # Windows sense el paquet tzdata: es fa servir l'hora de l'ordinador
    ZONA = None
WEB = "https://agenda.ateneulafonera.cat/"
DIES = ["Dilluns", "Dimarts", "Dimecres", "Dijous", "Divendres", "Dissabte", "Diumenge"]
MAX_RESUM = 170          # lletres de la frase treta de la descripció
MAX_PEU = 1024           # límit de Telegram per al text que acompanya les fotos
MAX_TEXT = 4096          # límit de Telegram per a un missatge


# ---------------------------------------------------------------------------
# Dates i hores
# ---------------------------------------------------------------------------

def dia_mes(d):
    mes = agenda.MESOS[d.month - 1]
    return f"{d.day} {'d’' if mes[0] in 'ao' else 'de '}{mes}"


def hora(text):
    """'19:00' -> '19'   ·   '18:30' -> '18:30'"""
    h, m = text.split(":")
    return str(int(h)) if m == "00" else f"{int(h)}:{m}"


def horari(etiqueta, amb_final):
    """'16:00 – 20:00' -> 'de 16 a 20h' o '16h'. Buit si és de tot el dia."""
    hores = re.findall(r"\d{2}:\d{2}", etiqueta)
    if not hores:
        return ""
    if amb_final and len(hores) == 2:
        return f"de {hora(hores[0])} a {hora(hores[1])}h"
    return f"{hora(hores[0])}h"


def ajunta(parts):
    parts = list(parts)
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " i " + parts[-1]


# ---------------------------------------------------------------------------
# Text de cada activitat
# ---------------------------------------------------------------------------

def arrels(text):
    """Començaments de les paraules llargues, per veure si dos textos parlen del mateix."""
    net = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return {p[:5] for p in re.findall(r"[a-z]{4,}", net)}


def frases(desc):
    # Els emojis i els salts de línia separen frases
    text = re.sub(r"[\U0001F000-\U0001FFFF\u2190-\u2BFF\uFE0F\u200D]+", "\n", desc)
    trossos = re.findall(r"[^\n.!?]+(?:[.!?]+(?=\s|$)|\.(?=\S)[^\n.!?]*)*", text)
    return [re.sub(r"\s+", " ", t).strip(" *·-–") for t in trossos if t.strip()]


def resum(titol, desc):
    """Retorna (frase, escrita_a_ma)."""
    m = re.search(r"^\s*resum\s*:\s*(.+)$", desc, flags=re.I | re.M)
    if m:
        return m.group(1).strip(), True

    del_titol = arrels(titol)
    for f in frases(desc)[:6]:
        paraules = f.split()
        seves = arrels(f)
        if (len(paraules) < 5 or len(f) > MAX_RESUM or f.endswith("?") or f.isupper()
                or re.search(r"https?:|€|\d+/\d+|\d+ (de |d['’])|inscri|formulari", f, flags=re.I)):
            continue
        if "*" in f:                                    # hi ha una nota («vegans*») que es perdria
            continue
        if not seves & del_titol:                       # no parla de l'activitat
            continue
        if len(paraules) < 7 and len(seves & del_titol) / len(seves) > 0.6:  # repeteix el títol
            continue
        f = f[0].upper() + f[1:]
        return (f if f[-1] in ".!" else f + "."), False
    return "", False


def preu(desc):
    n = r"(\d+(?:[.,]\d{1,2})?)\s*(?:€|euros?)"
    s = r"(no\s+)?s[oò]ci(?:s|es|a)?\b"
    trobats = {}
    for m in re.finditer(n + r"\s*(?:per a |les |els |a )*" + s, desc, flags=re.I):
        trobats.setdefault("no" if m.group(2) else "si", m.group(1))
    if len(trobats) < 2:
        altres = {}
        for m in re.finditer(s + r"\s*:?\s*" + n, desc, flags=re.I):
            altres.setdefault("no" if m.group(1) else "si", m.group(2))
        if len(altres) > len(trobats):
            trobats = altres
    if len(trobats) == 2:
        return f"Preu: {trobats['si']}€ sòcies / {trobats['no']}€ no sòcies."
    m = re.search(r"preu[^\n€]{0,20}?" + n, desc, flags=re.I)
    if m and not trobats:
        return f"Preu: {m.group(1)}€."
    if re.search(r"gratu[iï]t|entrada lliure", desc, flags=re.I):
        return "Entrada lliure."
    return ""


def ple(titol):
    """Amb «Complet» al títol, no s'hi posa l'enllaç d'inscripció."""
    return bool(re.search(r"\bcomplet\b", titol, flags=re.I))


def inscripcio(desc):
    enllacos = [u.rstrip(".,;)") for u in re.findall(r"https?://\S+", desc)]
    for u in enllacos:
        if "forms.gle" in u or "docs.google.com/forms" in u:
            return f"Inscripcions: {u}"
    if re.search(r"inscripci[oó](?:ns)? pr[eè]via", desc, flags=re.I):
        return "Amb inscripció prèvia."
    return ""


# ---------------------------------------------------------------------------
# Lectura de la setmana
# ---------------------------------------------------------------------------

def dies_de(ev):
    """Tots els dies que ocupa un esdeveniment (els de tot el dia en poden ocupar més d'un)."""
    ini = ev.get("start", {})
    if "date" in ini:
        a = date.fromisoformat(ini["date"])
        b = date.fromisoformat(ev.get("end", {}).get("date", ini["date"]))
        return [a + timedelta(days=i) for i in range(max(1, (b - a).days))]
    return [date.fromisoformat(ini["dateTime"][:10])] if ini.get("dateTime") else []


def llegeix(bruts, des_de, fins):
    """Retorna (activitats, dies tancats) del període, sense els actes interns."""
    tancats, propis = set(), []
    for ev in bruts:
        titol = (ev.get("summary") or "").strip()
        dies = [d for d in dies_de(ev) if des_de <= d <= fins]
        if not dies or agenda.MARCA_PRIVAT.lower() in titol.lower():
            continue
        if titol.lower().startswith("tancat"):
            tancats.update(dies)
        else:
            propis.append(ev)

    # generar_agenda baixa els cartells i neteja els textos, igual que per al web
    items, _ = agenda.prepara(propis)
    activitats = {}
    for it in items:
        it["desc"] = html.unescape(it["desc"])
        it["title"] = html.unescape(it["title"])
        clau = (it["date"], it["title"].lower())        # dues sessions el mateix dia: una sola línia
        if clau in activitats:
            activitats[clau]["hores"].append(it["time"])
        else:
            activitats[clau] = {**it, "hores": [it["time"]]}
    return sorted(activitats.values(), key=lambda a: (a["date"], a["hores"][0])), sorted(tancats)


def cartells(activitats):
    """Camins dels cartells, sense repetir la mateixa imatge."""
    vists, llista = set(), []
    for a in activitats:
        if not a.get("poster"):
            continue
        cami = os.path.join(agenda.CARPETA_SORTIDA, a["poster"])
        with open(cami, "rb") as f:
            h = hashlib.md5(f.read()).hexdigest()
        if h not in vists:
            vists.add(h)
            llista.append(cami)
    return llista


# ---------------------------------------------------------------------------
# Redacció
# ---------------------------------------------------------------------------

def text_tancats(dies):
    mesos = {}
    for d in dies:
        mesos.setdefault((d.year, d.month), []).append(d)
    trams = []
    for ds in mesos.values():
        mes = dia_mes(ds[-1]).split(" ", 1)[1]
        trams.append(f"{'els dies' if len(ds) > 1 else 'el dia'} {ajunta(str(d.day) for d in ds)} {mes}")
    return f"L’Ateneu romandrà tancat {ajunta(trams)}."


def redacta(activitats, tancats, des_de, fins, negreta):
    """negreta: funció que marca el text en negreta. Els textos ja hi han d'anar protegits."""
    net = negreta.net
    if not activitats:
        if not tancats:
            return ""
        return "\n\n".join([net(text_tancats(tancats)), f"Tota la informació a {WEB}"])

    if des_de <= date(des_de.year, 12, 31) <= fins:
        cap = "Aquests darrers dies de l’any a la Fonera:"
    elif (fins - des_de).days <= 7:
        cap = "Aquesta setmana a la Fonera:"
    else:
        cap = f"Del {dia_mes(des_de)} al {dia_mes(fins)}, a la Fonera:"

    linies = [negreta(cap)]
    for a in activitats:
        d = date.fromisoformat(a["date"])
        taller = "taller" in a["title"].lower() or len(a["hores"]) > 1
        hores = [h for h in (horari(x, taller) for x in a["hores"]) if h]
        quan = f"{DIES[d.weekday()]} {dia_mes(d)}" + (f", {ajunta(hores)}" if hores else "")
        cos = " ".join(x for x in (
            a["title"] + ("" if a["title"][-1] in ".!?" else "."),
            resum(a["title"], a["desc"])[0], preu(a["desc"]),
            "" if ple(a["title"]) else inscripcio(a["desc"])) if x)
        linies.append(f"- {negreta(quan + ':')} {net(cos)}")
    if tancats:
        linies.append(net(text_tancats(tancats)))
    linies.append(f"Tota la informació a {WEB}")
    return "\n\n".join(linies)


class Telegram:
    net = staticmethod(lambda t: html.escape(t, quote=False))

    def __call__(self, t):
        return f"<b>{self.net(t)}</b>"


class WhatsApp:
    net = staticmethod(lambda t: t)

    def __call__(self, t):
        return f"*{t}*"


def avisos(activitats):
    """Coses que convé mirar abans de publicar."""
    llista = []
    for a in activitats:
        d = date.fromisoformat(a["date"])
        nom = f"{a['title']} ({d.day}/{d.month})"
        if not a.get("poster"):
            llista.append(f"{nom}: sense cartell")
        if not resum(a["title"], a["desc"])[0]:
            llista.append(f"{nom}: sense frase de resum")
        if "taller" in a["title"].lower() and not ple(a["title"]):
            if not preu(a["desc"]):
                llista.append(f"{nom}: és un taller i no hi trob el preu")
            if not inscripcio(a["desc"]):
                llista.append(f"{nom}: és un taller i no hi trob l’enllaç d’inscripció")
        anys = {x for x in re.findall(r"\b20\d\d\b", a["desc"])} - {str(d.year)}
        if anys:
            llista.append(f"{nom}: la descripció parla del {ajunta(sorted(anys))}")
    return llista


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------

def crida(metode, dades, fitxers=None):
    token = os.environ["TELEGRAM_TOKEN"]
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/{metode}",
                          data=dades, files=fitxers, timeout=120)
        resposta = r.json()
    except (requests.RequestException, ValueError) as e:
        # No es mostra l'error sencer perquè l'adreça porta la clau del bot
        raise SystemExit(f"No s'ha pogut parlar amb Telegram ({type(e).__name__}).")
    if not resposta.get("ok"):
        raise SystemExit(f"Telegram ha rebutjat «{metode}»: {resposta.get('description')}")


def envia_text(xat, text, format_html=True, per_copiar=False):
    """Envia un text; si passa del límit, el parteix entre activitats. Amb per_copiar surt dins un requadre que es copia amb un toc."""
    tros = ""
    for par in text.split("\n\n") + [None]:
        if par is not None and len(tros) + len(par) + 2 <= MAX_TEXT:
            tros = f"{tros}\n\n{par}" if tros else par
            continue
        if tros:
            cos = f"<pre>{html.escape(tros, quote=False)}</pre>" if per_copiar else tros
            dades = {"chat_id": xat, "text": cos, "link_preview_options": json.dumps({"is_disabled": True})}
            if format_html or per_copiar:
                dades["parse_mode"] = "HTML"
            crida("sendMessage", dades)
        tros = par or ""


def grups(llista):
    """Grups de 10 com a màxim (límit de Telegram), sense deixar-ne mai un de tot sol al final."""
    while llista:
        n = 9 if len(llista) == 11 else 10
        yield llista[:n]
        llista = llista[n:]


def envia_fotos(xat, camins, peu=""):
    for grup in grups(camins):
        oberts = [open(c, "rb") for c in grup]
        try:
            if len(grup) == 1:
                crida("sendPhoto", {"chat_id": xat, "caption": peu, "parse_mode": "HTML"}, {"photo": oberts[0]})
            else:
                media = [{"type": "photo", "media": f"attach://f{i}"} for i in range(len(grup))]
                if peu:
                    media[0].update(caption=peu, parse_mode="HTML")
                crida("sendMediaGroup", {"chat_id": xat, "media": json.dumps(media)},
                      {f"f{i}": f for i, f in enumerate(oberts)})
        finally:
            for f in oberts:
                f.close()
        peu = ""


def envia_avis(xat, text, camins):
    visible = html.unescape(re.sub(r"</?b>", "", text))
    if camins and len(visible.encode("utf-16-le")) // 2 <= MAX_PEU:
        envia_fotos(xat, camins, text)       # un sol missatge: cartells a dalt i el text davall
    else:                                    # el text no hi cap: primer els cartells i després el text
        envia_fotos(xat, camins)
        envia_text(xat, text)


# ---------------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser(description="Avís setmanal de l'agenda de la Fonera")
    p.add_argument("--mode", choices=["mostra", "previ", "publica"], default="mostra")
    p.add_argument("--des-de", default="", help="primer dia, AAAA-MM-DD (per defecte, el dilluns que toca)")
    p.add_argument("--dies", type=int, default=7)
    args = p.parse_args()
    if not 1 <= args.dies <= 60:
        p.error("--dies ha de ser entre 1 i 60")

    if args.des_de:
        des_de = date.fromisoformat(args.des_de)
    else:
        avui = datetime.now(ZONA).date()
        # El diumenge ja es prepara la setmana següent
        des_de = avui + timedelta(days=1) if avui.weekday() == 6 else avui - timedelta(days=avui.weekday())
    fins = des_de + timedelta(days=args.dies - 1)

    variable = {"previ": "TELEGRAM_EQUIP", "publica": "TELEGRAM_CANAL"}.get(args.mode)
    if variable:
        falten = [v for v in ("TELEGRAM_TOKEN", variable) if not os.environ.get(v)]
        if falten:
            sys.exit(f"Falten aquests secrets a GitHub: {', '.join(falten)}")

    activitats, tancats = llegeix(agenda.descarrega_esdeveniments(), des_de, fins)
    tg = redacta(activitats, tancats, des_de, fins, Telegram())
    wa = redacta(activitats, tancats, des_de, fins, WhatsApp())
    fotos = cartells(activitats)
    revisa = avisos(activitats)

    print(f"\nDel {des_de} al {fins}: {len(activitats)} activitats, {len(fotos)} cartells\n")
    print(wa or "(No hi ha res per avisar.)")
    if revisa:
        print("\nPer revisar:\n" + "\n".join(f"  · {x}" for x in revisa))

    if args.mode == "publica":
        if not tg:
            print("\nNo s'envia res: no hi ha activitats ni dies tancats.")
            return
        envia_avis(os.environ["TELEGRAM_CANAL"], tg, fotos)
        print("\nPublicat al canal.")
    elif args.mode == "previ":
        xat = os.environ["TELEGRAM_EQUIP"]
        if not tg:
            envia_text(xat, "La setmana que ve no hi ha res a l'agenda, i no s'enviarà cap avís al canal.", False)
            return
        nota = ("Esborrany de l'avís. El missatge següent és tal com sortirà al canal. Si hi ha res malament, "
                "corregeix-ho al calendari abans de l'hora de publicar. Al final hi ha el text per copiar a WhatsApp: "
                "allà, el que va entre asteriscs surt en negreta.")
        if revisa:
            nota += "\n\nPer revisar:\n" + "\n".join(f"- {x}" for x in revisa)
        envia_text(xat, nota, False)
        envia_avis(xat, tg, fotos)
        envia_text(xat, wa, per_copiar=True)
        print("\nEsborrany enviat.")


if __name__ == "__main__":
    main()
