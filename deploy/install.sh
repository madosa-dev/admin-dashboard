#!/usr/bin/env bash
# Installiert bzw. aktualisiert das Admin-Dashboard im Container (Debian, als root).
# Erwartet den Quellcode neben diesem Skript. Aufgerufen von deploy/proxmox-install.sh (neue Installation),
# von „admin-dashboard-ctl update“ (Stand von GitHub) und von deploy.sh (Stand vom eigenen Rechner).
set -euo pipefail

APP_DIR=/opt/admin-dashboard
DATA_DIR=/var/lib/admin-dashboard
SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"

echo "==> Pakete"
if ! command -v python3 >/dev/null || ! python3 -c 'import venv, ensurepip' 2>/dev/null || ! command -v curl >/dev/null; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 python3-venv curl >/dev/null
fi

echo "==> Benutzer & Verzeichnisse"
id dashboard >/dev/null 2>&1 || useradd --system --home "$DATA_DIR" --shell /usr/sbin/nologin dashboard
install -d -o dashboard -g dashboard -m 700 "$DATA_DIR"
install -d -m 755 "$APP_DIR"

echo "==> Code"
rm -rf "$APP_DIR/app"          # alten Stand ganz ersetzen – gelöschte oder umbenannte Dateien bleiben sonst liegen
cp -r "$SRC_DIR"/app "$SRC_DIR"/run.py "$SRC_DIR"/manage.py "$SRC_DIR"/requirements.txt "$APP_DIR"/
find "$APP_DIR" -path "$APP_DIR/venv" -prune -o -name __pycache__ -type d -prune -exec rm -rf {} +   # venv behält seinen Bytecode
find "$APP_DIR" -path "$APP_DIR/venv" -prune -o \( -name '._*' -o -name .DS_Store \) -type f -exec rm -f {} +

echo "==> Python-Umgebung"
[ -d "$APP_DIR/venv" ] || python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install -q --upgrade pip
"$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"
# Bytecode als root erzeugen – der Dienstbenutzer darf hier nicht schreiben und müsste sonst bei jedem Start neu übersetzen
"$APP_DIR/venv/bin/python" -m compileall -q "$APP_DIR/venv/lib" "$APP_DIR/app" >/dev/null 2>&1 || true

echo "==> Dienst"
install -m 644 "$SRC_DIR/deploy/admin-dashboard.service" /etc/systemd/system/admin-dashboard.service
install -m 755 "$SRC_DIR/deploy/admin-dashboard-ctl" /usr/local/bin/admin-dashboard-ctl
# „pct exec <Nummer> -- admin-dashboard-ctl …“ vom Proxmox-Host sucht nicht in /usr/local/bin
ln -sf /usr/local/bin/admin-dashboard-ctl /usr/bin/admin-dashboard-ctl
systemctl daemon-reload

# Beim ersten Mal ein Zufallspasswort setzen und ablegen
if [ ! -f "$DATA_DIR/settings.json" ] || ! grep -q password_hash "$DATA_DIR/settings.json"; then
  PW=$(runuser -u dashboard -- env DASHBOARD_DATA_DIR="$DATA_DIR" "$APP_DIR/venv/bin/python" "$APP_DIR/manage.py" passwd --random)
  umask 077
  printf 'Admin-Dashboard\nURL:      http://%s:8080/\nPasswort: %s\n' "$(hostname -I | awk '{print $1}')" "$PW" > /root/admin-dashboard.creds
  echo "    Zugangsdaten: /root/admin-dashboard.creds"
  # Neue Installation: alle Tools aus – beim ersten Öffnen fragt der Assistent, was gewünscht ist.
  # (Eine Installation von vor dem Assistenten kommt hier nicht vorbei und behält alles eingeschaltet.)
  if ! ls "$DATA_DIR"/*.json 2>/dev/null | grep -qv '/settings\.json$'; then
    runuser -u dashboard -- env DASHBOARD_DATA_DIR="$DATA_DIR" "$APP_DIR/venv/bin/python" "$APP_DIR/manage.py" init >/dev/null
  fi
fi

systemctl enable -q admin-dashboard
systemctl restart admin-dashboard
# der Dienst braucht einen Moment – mehrfach versuchen statt beim ersten „Verbindung abgelehnt“ abzubrechen
if curl -fs --retry 15 --retry-delay 1 --retry-connrefused http://127.0.0.1:8080/health; then
  echo
  echo "==> Fertig"
else
  echo "Der Dienst antwortet nicht. Log: admin-dashboard-ctl logs" >&2
  exit 1
fi
