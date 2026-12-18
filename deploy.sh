#!/usr/bin/env bash
# Lädt den aktuellen Stand in den Container und installiert/aktualisiert ihn.
#   ./deploy.sh [root@IP]      (Standard: root@admin-dashboard bzw. $DASHBOARD_HOST)
set -euo pipefail
cd "$(dirname "$0")"
TARGET="${1:-${DASHBOARD_HOST:-root@admin-dashboard}}"

# COPYFILE_DISABLE: macOS-tar packt sonst „._datei“-Begleitdateien (erweiterte Attribute) mit ein
COPYFILE_DISABLE=1 tar --exclude=__pycache__ --exclude='*.pyc' --exclude='._*' --exclude=.DS_Store -czf - app run.py manage.py requirements.txt deploy \
  | ssh "$TARGET" 'rm -rf /tmp/admin-dashboard-src && mkdir -p /tmp/admin-dashboard-src \
      && tar -xzf - -C /tmp/admin-dashboard-src \
      && bash /tmp/admin-dashboard-src/deploy/install.sh \
      && rm -rf /tmp/admin-dashboard-src'
