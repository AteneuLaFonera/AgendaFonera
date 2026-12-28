"""
Agenda Fonera — l'avís setmanal, a l'hora que toca

GitHub engega les tasques programades amb hores de retard (unes 7 de mitjana, i
no sempre les mateixes). Per això el workflow l'engega diverses vegades, i
aquest programa decideix:

  - si encara falta molt, ho deixa per a la pròxima vegada;
  - si falta poc, espera fins a l'hora exacta;
  - si ja ha passat l'hora, ho envia de seguida;
  - si ja s'havia enviat, no fa res.

Els enviaments queden apuntats a .github/avisos-enviats.txt, perquè no es
repeteixin. S'apunta ABANS d'enviar: si res falla, val més que surti en vermell
i es repeteixi a mà que publicar-ho dues vegades al canal.
"""

import os
import subprocess
import sys
import time
from datetime import datetime, timedelta

import avis_setmanal as avis

HORA_PREVI = "18:30"        # diumenge: esborrany al grup de l'equip
HORA_PUBLICA = "09:30"      # dilluns: avís al canal
ESPERA_MAX = timedelta(hours=3, minutes=40)
REGISTRE = os.path.join(".github", "avisos-enviats.txt")


def ara():
    return datetime.now(avis.ZONA)


def dorm(segons):
    time.sleep(segons)


def git(*ordre):
    subprocess.run(["git", *ordre], check=True)


def ja_enviat(clau):
    if not os.path.exists(REGISTRE):
        return False
    with open(REGISTRE, encoding="utf-8") as f:
        return clau in f.read().splitlines()


def apunta(clau):
    os.makedirs(os.path.dirname(REGISTRE), exist_ok=True)
    with open(REGISTRE, "a", encoding="utf-8") as f:
        f.write(clau + "\n")
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    git("add", REGISTRE)
    git("commit", "-q", "-m", f"Avis setmanal: {clau}")
    git("pull", "-q", "--rebase")
    git("push", "-q")


def prova_calendari():
    """Si Google no respon, s'atura abans d'apuntar res, i la pròxima execució ho torna a provar."""
    for intent in range(3):
        try:
            return avis.agenda.descarrega_esdeveniments()
        except (Exception, SystemExit) as e:
            print(f"El calendari no respon ({type(e).__name__}).", flush=True)
            if intent == 2:
                sys.exit("No s'ha enviat ni apuntat res.")
            dorm(60)


def tasques(t):
    """(mode, dilluns de la setmana, hora d'enviar-ho, darrera hora) que poden tocar en aquest moment."""
    dilluns = t.date() + timedelta(days=(7 - t.weekday()) if t.weekday() == 6 else -t.weekday())

    def moment(dia, hora):
        h, m = map(int, hora.split(":"))
        return datetime(dia.year, dia.month, dia.day, h, m, tzinfo=t.tzinfo)

    publica = moment(dilluns, HORA_PUBLICA)
    return [("previ", dilluns, moment(dilluns - timedelta(days=1), HORA_PREVI), publica - timedelta(hours=1)),
            ("publica", dilluns, publica, moment(dilluns + timedelta(days=2), "00:00"))]


def main():
    inici = ara()
    for mode, dilluns, quan, limit in tasques(inici):
        clau, t = f"{mode} {dilluns}", ara()
        if ja_enviat(clau):
            print(f"{clau}: ja s'havia enviat.")
            continue
        if mode == "previ" and ja_enviat(f"publica {dilluns}"):
            print(f"{clau}: no cal, l'avís ja és al canal.")
            continue
        if t >= limit:
            print(f"{clau}: ja ha passat el moment.")
            continue
        if quan - inici > ESPERA_MAX:
            print(f"{clau}: encara falta massa per a les {quan:%H:%M} de dia {quan:%d/%m}. Ho farà una altra execució.")
            continue
        if quan > t:
            print(f"{clau}: esper fins a les {quan:%H:%M}.", flush=True)
            dorm((quan - t).total_seconds())
            git("pull", "-q", "--rebase")          # per si mentrestant s'ha enviat a mà
            if ja_enviat(clau):
                print(f"{clau}: ja s'ha enviat a mà.")
                continue
        prova_calendari()
        apunta(clau)
        sys.argv = ["avis_setmanal.py", "--mode", mode, "--des-de", str(dilluns)]
        avis.main()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fet"]:                 # després d'un enviament a mà de la setmana que toca
        clau = f"{sys.argv[2]} {tasques(ara())[0][1]}"
        if not ja_enviat(clau):
            apunta(clau)
    else:
        main()
