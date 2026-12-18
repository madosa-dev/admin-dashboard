"""Bambu-Lab-Drucker im LAN: Dateien von der SD-Karte lesen (FTPS mit implizitem TLS, Port 990,
Benutzer „bblp“, Passwort = LAN-Zugangscode). Das Dashboard liest nur – es lädt nichts hoch und steuert nichts.

Eigenheiten des Druckers:
- selbst signiertes Zertifikat (wird nicht geprüft, es ist ein Gerät im Heimnetz),
- die Datenverbindung muss die TLS-Sitzung der Steuerverbindung wiederverwenden (sonst „522“),
- TLS 1.2 (mit TLS 1.3 klappt die Wiederverwendung nicht zuverlässig).
"""

from __future__ import annotations

import ftplib
import os
import posixpath
import socket
import ssl

from . import IntegrationError

PORT = int(os.environ.get("BAMBU_FTP_PORT", "990"))      # Tests: eigener Port statt 990
USER = "bblp"
MAX_BYTES = 300 * 1024 * 1024                              # größere Druckdateien gibt es praktisch nicht


class _ImplicitFTPS(ftplib.FTP_TLS):
    """FTP_TLS kann nur „AUTH TLS“ (explizit). Hier wird jede Verbindung schon beim Aufbau verschlüsselt."""

    def __init__(self, context: ssl.SSLContext, timeout: int):
        super().__init__(context=context, timeout=timeout)
        self._sock = None

    @property
    def sock(self):
        return self._sock

    @sock.setter
    def sock(self, value):
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value)
        self._sock = value

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, session=self.sock.session)
        return conn, size


def _context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    try:
        ctx.set_ciphers("DEFAULT:@SECLEVEL=1")             # ältere Geräte-Firmware
    except ssl.SSLError:
        pass
    return ctx


class BambuFTP:
    """Mit ``with BambuFTP(host, code) as ftp:`` verbinden; danach ``find()``, ``listdir()``, ``download()``."""

    def __init__(self, host: str, access_code: str, timeout: int = 20):
        self.host = host.strip()
        self.code = access_code.strip()
        self.timeout = timeout
        self._ftp: _ImplicitFTPS | None = None

    def __enter__(self) -> "BambuFTP":
        if not self.host:
            raise IntegrationError("Drucker: Adresse unbekannt – in den Einstellungen eintragen.")
        ftp = _ImplicitFTPS(_context(), self.timeout)
        try:
            ftp.connect(self.host, PORT, timeout=self.timeout)
            ftp.login(USER, self.code)
            ftp.prot_p()
        except ftplib.error_perm as e:
            ftp.close()
            if str(e).startswith("530"):
                raise IntegrationError("Drucker: Zugangscode falsch (Anmeldung abgelehnt).") from None
            raise IntegrationError(f"Drucker: {str(e)[:120]}") from None
        except (socket.timeout, TimeoutError):
            ftp.close()
            raise IntegrationError(f"Drucker {self.host} antwortet nicht (Zeitüberschreitung).") from None
        except ssl.SSLError as e:
            ftp.close()
            raise IntegrationError(f"Drucker {self.host}: verschlüsselte Verbindung klappt nicht ({e.reason or e}).") from None
        except (OSError, EOFError, ftplib.Error) as e:
            ftp.close()
            raise IntegrationError(f"Drucker {self.host} nicht erreichbar: {e}") from None
        self._ftp = ftp
        return self

    def __exit__(self, *exc) -> None:
        if self._ftp:
            try:
                self._ftp.quit()
            except (OSError, EOFError, ftplib.Error):
                self._ftp.close()
            self._ftp = None

    def listdir(self, path: str) -> list[str]:
        """Dateinamen in einem Ordner (ohne Pfad). Leerer oder fehlender Ordner = []."""
        ftp = self._need()
        try:
            names = ftp.nlst(path)
        except ftplib.error_perm:
            names = []
        except (OSError, EOFError, ftplib.Error) as e:
            raise IntegrationError(f"Drucker: Ordner {path} nicht lesbar ({e}).") from None
        if not names:                       # manche Server können kein NLST – dann LIST und den Namen am Ende nehmen
            lines: list[str] = []
            try:
                ftp.retrlines(f"LIST {path}", lines.append)
            except ftplib.error_perm:
                return []
            except (OSError, EOFError, ftplib.Error) as e:
                raise IntegrationError(f"Drucker: Ordner {path} nicht lesbar ({e}).") from None
            names = [ln.split(None, 8)[-1] for ln in lines if ln.strip() and len(ln.split(None, 8)) == 9]
        return [posixpath.basename(n.rstrip("/")) for n in names if n.strip()]

    def find(self, names: list[str], contains: str = "", dirs: tuple[str, ...] = ("/cache", "/", "/model")) -> str | None:
        """Pfad der ersten Datei, deren Name (ohne Groß/klein) passt – Druckaufträge liegen meist in /cache.
        Sonst eine .3mf, deren Name ``contains`` enthält (der Drucker kürzt oder ergänzt Namen manchmal)."""
        wanted = [n.lower() for n in names if n]
        listing = {d: self.listdir(d) for d in dirs}
        for d, files in listing.items():
            have = {n.lower(): n for n in files}
            for w in wanted:
                if w in have:
                    return posixpath.join(d, have[w])
        part = contains.strip().lower()
        if len(part) >= 4:
            for d, files in listing.items():
                hits = sorted(n for n in files if part in n.lower() and n.lower().endswith(".3mf"))
                if hits:
                    return posixpath.join(d, hits[0])
        return None

    def download(self, path: str, dest: str, max_bytes: int = MAX_BYTES) -> int:
        """Datei in ``dest`` speichern, gibt die Größe zurück."""
        ftp = self._need()
        got = 0

        class _TooBig(Exception):
            pass

        def write(chunk: bytes) -> None:
            nonlocal got
            got += len(chunk)
            if got > max_bytes:
                raise _TooBig
            f.write(chunk)

        try:
            with open(dest, "wb") as f:
                ftp.retrbinary(f"RETR {path}", write, blocksize=65536)
        except _TooBig:
            raise IntegrationError(f"Drucker: {posixpath.basename(path)} ist größer als {max_bytes // 1048576} MB.") from None
        except ftplib.error_perm as e:
            raise IntegrationError(f"Drucker: {posixpath.basename(path)} nicht lesbar ({str(e)[:80]}).") from None
        except (OSError, EOFError, ftplib.Error) as e:
            raise IntegrationError(f"Drucker: Download von {posixpath.basename(path)} abgebrochen ({e}).") from None
        return got

    def _need(self) -> _ImplicitFTPS:
        if not self._ftp:
            raise IntegrationError("Drucker: nicht verbunden.")
        return self._ftp
