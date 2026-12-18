#!/usr/bin/env bash
# Admin-Dashboard auf Proxmox installieren. Auf der Shell des Proxmox-Hosts (als root) ausführen:
#
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/madosa-dev/admin-dashboard/main/deploy/proxmox-install.sh)"
#
# Legt einen kleinen Debian-Container an, installiert das Dashboard darin und richtet auf Wunsch den Zugang zu
# Proxmox ein (eigener API-Token mit wenigen Rechten). Fragt alles ab; Enter übernimmt den Vorschlag in [Klammern].
# Welche Tools du haben möchtest, fragt danach das Dashboard selbst im Browser – eine Seite je Tool.
#
# Zum Übersteuern (selten nötig):
#   DASHBOARD_REPO=name/repo  DASHBOARD_REF=main     woher der Code kommt
#   DASHBOARD_TARBALL=/pfad/zum/code.tar.gz           Code aus einer Datei statt von GitHub (zum Testen)
#   DASHBOARD_DISK=6  DASHBOARD_RAM=1024  DASHBOARD_SWAP=512  DASHBOARD_CORES=1
set -euo pipefail
export LANG=C.UTF-8 LC_ALL=C.UTF-8     # frische Container kennen die Sprache des Hosts nicht – sonst hagelt es Warnungen

REPO="${DASHBOARD_REPO:-madosa-dev/admin-dashboard}"
REF="${DASHBOARD_REF:-main}"
DISK="${DASHBOARD_DISK:-6}"
RAM="${DASHBOARD_RAM:-1024}"
SWAP="${DASHBOARD_SWAP:-512}"
CORES="${DASHBOARD_CORES:-1}"

bold() { printf '\n\033[1m%s\033[0m\n' "$*"; }
say()  { printf '%s\n' "$*"; }
die()  { printf '\033[31mFehler:\033[0m %s\n' "$*" >&2; exit 1; }

# ask VAR "Frage" "Vorschlag"
ask() {
  local reply
  read -r -p "$2 [$3]: " reply </dev/tty || true
  printf -v "$1" '%s' "${reply:-$3}"
}

# confirm "Frage" j|n  → 0 = ja
confirm() {
  local reply hint="J/n"
  [ "$2" = "n" ] && hint="j/N"
  read -r -p "$1 [$hint]: " reply </dev/tty || true
  reply="${reply:-$2}"
  case "$reply" in j|J|y|Y|ja|Ja) return 0 ;; *) return 1 ;; esac
}

[ "$(id -u)" = "0" ] || die "Bitte als root auf dem Proxmox-Host ausführen."
for cmd in pct pvesh pveam pvesm pveum; do
  command -v "$cmd" >/dev/null || die "„$cmd“ fehlt – das Skript gehört auf die Shell des Proxmox-Hosts, nicht in einen Container."
done

bold "Admin-Dashboard installieren"
say "Es entsteht ein eigener Container (Debian, ${DISK} GB Platte, ${RAM} MB RAM, ${CORES} Kern). An bestehenden Containern ändert sich nichts."

# --- Fragen ------------------------------------------------------------------------------------------
bold "1. Container"
ask CTID "Nummer des neuen Containers" "$(pvesh get /cluster/nextid)"
[[ "$CTID" =~ ^[0-9]+$ ]] || die "Die Nummer muss eine Zahl sein."
if pct status "$CTID" >/dev/null 2>&1 || qm status "$CTID" >/dev/null 2>&1; then
  die "Nummer $CTID ist schon vergeben."
fi
ask NAME "Name" "admin-dashboard"
[[ "$NAME" =~ ^[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?$ ]] || die "Der Name darf nur Buchstaben, Ziffern und Bindestriche enthalten."

mapfile -t STORES < <(pvesm status -content rootdir 2>/dev/null | awk 'NR > 1 && $3 == "active" {print $1}')
[ "${#STORES[@]}" -gt 0 ] || die "Kein Speicher für Container gefunden (pvesm status -content rootdir)."
if [ "${#STORES[@]}" -eq 1 ]; then
  STORE="${STORES[0]}"
  say "Speicher: $STORE"
else
  say "Speicher für die Platte des Containers: ${STORES[*]}"
  ask STORE "Welcher" "${STORES[0]}"
  printf '%s\n' "${STORES[@]}" | grep -qx "$STORE" || die "Speicher „$STORE“ gibt es nicht."
fi

bold "2. Netzwerk"
mapfile -t BRIDGES < <(ip -o link show type bridge 2>/dev/null | awk -F': ' '{print $2}' | grep '^vmbr' || true)
BRIDGE="${BRIDGES[0]:-vmbr0}"
if [ "${#BRIDGES[@]}" -gt 1 ]; then
  say "Netzwerk-Brücken: ${BRIDGES[*]}"
  ask BRIDGE "Welche" "$BRIDGE"
fi
say "Adresse: „dhcp“ lässt den Router eine vergeben (dann dort am besten „immer dieselbe Adresse“ anhaken)."
say "Oder eine feste Adresse mit Netzmaske eintragen, z. B. 192.168.178.50/24."
ask IP "Adresse" "dhcp"
NET="name=eth0,bridge=$BRIDGE,ip=$IP"
if [ "$IP" != "dhcp" ]; then
  [[ "$IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+/[0-9]+$ ]] || die "Feste Adresse bitte mit Netzmaske angeben, z. B. 192.168.178.50/24."
  ask GW "Adresse des Routers (Gateway)" "$(ip -4 route show default | awk '{print $3; exit}')"
  NET="$NET,gw=$GW"
fi

bold "3. Zugang zu Proxmox"
say "Damit das Dashboard deine Container und Backups zeigen und Container starten/stoppen kann, braucht es einen"
say "API-Token. Den kann ich gleich anlegen: nur lesen, dazu Start/Stopp und Backups – keine Konsole, kein Löschen,"
say "keine Einstellungen."
PVE_TOKEN=0
confirm "Zugang jetzt einrichten?" j && PVE_TOKEN=1

bold "Zusammenfassung"
say "  Container   $CTID ($NAME) auf $STORE, ${DISK} GB, ${RAM} MB RAM"
say "  Netzwerk    $BRIDGE, Adresse $IP"
say "  Proxmox     $([ "$PVE_TOKEN" = 1 ] && echo "Zugang wird eingerichtet (Token dashboard-$CTID)" || echo "kein Zugang – später im Dashboard eintragen")"
confirm "So installieren?" j || die "Abgebrochen. Es wurde nichts verändert."

# --- Vorlage -----------------------------------------------------------------------------------------
bold "Debian-Vorlage"
ARCH="$(dpkg --print-architecture)"
TSTORE="$(pvesm status -content vztmpl 2>/dev/null | awk 'NR > 1 && $3 == "active" {print $1; exit}')"
[ -n "$TSTORE" ] || die "Kein Speicher für Container-Vorlagen gefunden (pvesm status -content vztmpl)."
TEMPLATE="$(pveam list "$TSTORE" 2>/dev/null | awk '{print $1}' | grep -E "debian-13-standard_.*_${ARCH}\.tar\.(zst|gz|xz)$" | sort -V | tail -1 || true)"
if [ -z "$TEMPLATE" ]; then
  pveam update >/dev/null
  FILE="$(pveam available --section system | awk '{print $2}' | grep -E "^debian-13-standard_.*_${ARCH}\.tar\.(zst|gz|xz)$" | sort -V | tail -1 || true)"
  [ -n "$FILE" ] || die "Keine Debian-13-Vorlage für $ARCH gefunden (pveam available --section system)."
  say "Lade $FILE …"
  pveam download "$TSTORE" "$FILE" >/dev/null
  TEMPLATE="$TSTORE:vztmpl/$FILE"
fi
say "Vorlage: $TEMPLATE"

# --- Container ---------------------------------------------------------------------------------------
bold "Container anlegen"
pct create "$CTID" "$TEMPLATE" --hostname "$NAME" --cores "$CORES" --memory "$RAM" --swap "$SWAP" \
  --rootfs "$STORE:$DISK" --net0 "$NET" --unprivileged 1 --features nesting=1 --onboot 1 --timezone host \
  --tags dashboard --description "Admin-Dashboard (https://github.com/$REPO). Befehle im Container: admin-dashboard-ctl" >/dev/null
pct start "$CTID"

say "Warte auf das Netzwerk …"
CTIP=""
for _ in $(seq 1 40); do
  CTIP="$(pct exec "$CTID" -- hostname -I 2>/dev/null | awk '{print $1}')" || true
  [ -n "$CTIP" ] && pct exec "$CTID" -- getent hosts github.com >/dev/null 2>&1 && break
  sleep 2
done
[ -n "$CTIP" ] || die "Der Container hat keine Adresse bekommen. Netzwerk prüfen (pct config $CTID), dann: pct destroy $CTID und noch einmal."

# --- Dashboard ---------------------------------------------------------------------------------------
bold "Dashboard installieren"
pct exec "$CTID" -- bash -c 'export DEBIAN_FRONTEND=noninteractive; apt-get update -qq && apt-get install -y -qq curl ca-certificates >/dev/null'
pct exec "$CTID" -- bash -c 'rm -rf /tmp/admin-dashboard-src && mkdir -p /tmp/admin-dashboard-src'
if [ -n "${DASHBOARD_TARBALL:-}" ]; then
  pct push "$CTID" "$DASHBOARD_TARBALL" /tmp/admin-dashboard-src.tar.gz
  pct exec "$CTID" -- tar -xzf /tmp/admin-dashboard-src.tar.gz -C /tmp/admin-dashboard-src
else
  pct exec "$CTID" -- bash -c "curl -fsSL 'https://github.com/$REPO/archive/$REF.tar.gz' | tar -xz -C /tmp/admin-dashboard-src --strip-components=1"
fi
pct exec "$CTID" -- bash /tmp/admin-dashboard-src/deploy/install.sh
pct exec "$CTID" -- rm -rf /tmp/admin-dashboard-src /tmp/admin-dashboard-src.tar.gz

# --- Zugang zu Proxmox -------------------------------------------------------------------------------
if [ "$PVE_TOKEN" = 1 ]; then
  bold "Zugang zu Proxmox"
  TOKEN_ID="dashboard-$CTID"
  HOST_IP="$(ip -4 -o addr show "$BRIDGE" 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -1)"
  [ -n "$HOST_IP" ] || HOST_IP="$(hostname -I | awk '{print $1}')"
  # Start/Stopp ohne Konsole und ohne Schreibrechte im Gast (die mitgelieferte Rolle PVEVMUser könnte beides).
  # VM.Backup: Proxmox zeigt die Backup-Dateien eines Containers nur, wer ihn auch sichern darf.
  PRIVS="VM.Audit VM.PowerMgmt VM.Backup"
  pveum role add DashboardVM --privs "$PRIVS" 2>/dev/null || pveum role modify DashboardVM --privs "$PRIVS"
  SECRET="$(pveum user token add root@pam "$TOKEN_ID" --privsep 1 --comment "Admin-Dashboard (Container $CTID)" --output-format json \
            | grep -oE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' | tail -1)"
  [ -n "$SECRET" ] || die "Der Token ließ sich nicht anlegen. Das Dashboard läuft trotzdem; den Zugang später dort eintragen."
  pveum acl modify /        --tokens "root@pam!$TOKEN_ID" --roles PVEAuditor         # alles ansehen
  pveum acl modify /vms     --tokens "root@pam!$TOKEN_ID" --roles DashboardVM        # starten, herunterfahren, neu starten, Backups
  pveum acl modify /storage --tokens "root@pam!$TOKEN_ID" --roles PVEDatastoreUser   # Backup-Dateien sehen
  printf '%s\n' "$SECRET" | pct exec "$CTID" -- runuser -u dashboard -- env DASHBOARD_DATA_DIR=/var/lib/admin-dashboard \
    /opt/admin-dashboard/venv/bin/python /opt/admin-dashboard/manage.py proxmox "$HOST_IP" "root@pam!$TOKEN_ID"
  say "Token root@pam!$TOKEN_ID angelegt."
fi

# --- Fertig ------------------------------------------------------------------------------------------
PASSWORD="$(pct exec "$CTID" -- awk '/^Passwort:/ {print $2}' /root/admin-dashboard.creds 2>/dev/null || true)"
bold "Fertig"
say "  Adresse    http://$CTIP:8080/"
say "  Passwort   ${PASSWORD:-steht im Container in /root/admin-dashboard.creds}"
say ""
say "Im Browser öffnen und anmelden. Das Dashboard stellt dann jedes Tool auf einer eigenen Seite vor;"
say "du entscheidest, was du haben möchtest. Alles lässt sich später unter Einstellungen → Tools ändern."
say ""
say "Aktualisieren:  pct exec $CTID -- admin-dashboard-ctl update"
say "Entfernen:      pct stop $CTID && pct destroy $CTID$([ "$PVE_TOKEN" = 1 ] && echo " && pveum user token remove root@pam dashboard-$CTID")"
