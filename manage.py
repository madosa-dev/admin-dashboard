"""Verwaltungsbefehle:

    python manage.py passwd [--random]              Admin-Passwort setzen (--random: Zufallspasswort ausgeben)
    python manage.py init                           neue Installation: alle Tools aus, der Assistent fragt beim ersten Öffnen
    python manage.py proxmox HOST TOKEN-ID [PORT]   Proxmox-Zugang eintragen; das Token-Secret kommt über die Standardeingabe
"""

import getpass
import secrets
import sys

from app import auth, integrations, tools


def passwd(args: list[str]) -> None:
    if "--random" in args:
        pw = secrets.token_urlsafe(12)
        print(pw)
    else:
        pw = getpass.getpass("Neues Passwort: ")
        if len(pw) < 8:
            sys.exit("Mindestens 8 Zeichen.")
        if getpass.getpass("Wiederholen: ") != pw:
            sys.exit("Passwörter stimmen nicht überein.")
    auth.set_password(pw, initial="--random" in args)
    if "--random" not in args:
        print("Passwort gesetzt. Dienst neu starten: systemctl restart admin-dashboard")


if __name__ == "__main__":
    cmd, *rest = sys.argv[1:] or ["help"]
    if cmd == "passwd":
        passwd(rest)
    elif cmd == "init":
        print("Neue Installation: Assistent beim ersten Öffnen." if tools.init_fresh() else "Schon eingerichtet – nichts geändert.")
    elif cmd == "proxmox" and len(rest) >= 2:
        secret = sys.stdin.readline().strip()
        if not secret:
            sys.exit("Kein Token-Secret auf der Standardeingabe.")
        integrations.save_section("proxmox", {"host": rest[0], "token_id": rest[1], "secret": secret,
                                              "port": int(rest[2]) if len(rest) > 2 else 8006, "verify_ssl": False})
        print("Proxmox-Zugang eingetragen.")
    else:
        print(__doc__)
