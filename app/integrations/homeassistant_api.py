"""Home Assistant – Zustände lesen, einzelne Dienste auslösen und To-do-Listen (todo.*) lesen und ändern
(REST-API mit langlebigem Zugriffstoken).

To-do-Listen: Bring!, Cookidoo, Alexa & Co. stellt Home Assistant einheitlich als todo-Entitäten bereit.
Gelesen wird über den Dienst todo.get_items mit ``?return_response``, geschrieben über todo.update_item/add_item."""

from __future__ import annotations

import re
import time
import urllib.parse
from datetime import datetime, timezone

from . import IntegrationError
from .http import request

ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")


class HomeAssistantError(IntegrationError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status            # HTTP-Status, wenn Home Assistant geantwortet hat (400 = Aufruf abgelehnt)


# Fähigkeiten einer To-do-Liste (Attribut supported_features). Ohne TODO_DESCRIBE lehnt Home Assistant das Feld
# „description“ (Menge) mit 400 ab – so bei Cookidoo und Alexa; Bring! kann es.
TODO_CREATE, TODO_DELETE, TODO_UPDATE, TODO_DESCRIBE = 1, 2, 4, 64
TODO_STATUS = ("needs_action", "completed")


class HomeAssistant:
    def __init__(self, url: str, token: str, verify_ssl: bool = True):
        self.base = url.rstrip("/") + "/api"
        self.headers = {"Authorization": f"Bearer {token}"}
        self.verify_ssl = verify_ssl

    def _call(self, method: str, path: str, body=None, timeout: int = 8, missing_ok: bool = False):
        status, data = request(method, self.base + path, headers=self.headers, body=body, timeout=timeout,
                               verify_ssl=self.verify_ssl)
        if status == 401:
            raise HomeAssistantError("Home Assistant: Zugriffstoken ungültig.", status)
        if status == 404 and missing_ok:
            return None
        if status >= 400:
            why = data.get("message") if isinstance(data, dict) else ""
            raise HomeAssistantError(f"Home Assistant: HTTP {status}" + (f" ({str(why)[:120]})" if why else ""), status)
        return data

    def info(self) -> dict:
        """{version, location_name} – dient auch als Verbindungstest."""
        d = self._call("GET", "/config")
        if not isinstance(d, dict):
            raise HomeAssistantError("Home Assistant: unerwartete Antwort – stimmt die Adresse?")
        return d

    def states(self) -> list[dict]:
        """Alle Zustände (groß – nur für die Suche beim Einrichten)."""
        d = self._call("GET", "/states", timeout=20)
        return d if isinstance(d, list) else []

    def state(self, entity_id: str) -> dict | None:
        """Zustand eines Geräts oder None, wenn es das Gerät nicht (mehr) gibt."""
        if not ENTITY_ID.match(entity_id):
            return None
        d = self._call("GET", "/states/" + urllib.parse.quote(entity_id), timeout=4, missing_ok=True)
        return d if isinstance(d, dict) else None

    def states_of(self, entity_ids: list[str], budget: float = 8.0) -> dict[str, dict]:
        """Mehrere Zustände auf einmal (parallel, je Gerät eine kleine Anfrage statt der ganzen Liste).
        Fehlende Geräte fehlen im Ergebnis. Bricht eine einzelne Anfrage ab, wird sie einmal wiederholt;
        nur wenn gar nichts durchkommt (oder das Token nicht passt), kommt der Fehler.

        Alles zusammen dauert höchstens etwa ``budget`` Sekunden (plus eine laufende Anfrage): Antwortet Home
        Assistant gar nicht mehr (hängt, statt abzulehnen), wird nicht Gerät für Gerät auf die Zeitüberschreitung
        gewartet – bei 40 Geräten wären das sonst Minuten, in denen ein Arbeiter des Dashboards blockiert ist."""
        from concurrent.futures import ThreadPoolExecutor
        ids = [e for e in dict.fromkeys(entity_ids) if ENTITY_ID.match(e)]
        if not ids:
            return {}
        deadline = time.monotonic() + budget
        late = HomeAssistantError("Home Assistant antwortet zu langsam.")

        def one(eid):
            if time.monotonic() > deadline:
                return None, late
            try:
                return self.state(eid), None
            except IntegrationError as e:          # auch Verbindungsfehler (kommen aus http.request)
                return None, e

        def fetch(todo: list[str]) -> dict:
            with ThreadPoolExecutor(max_workers=min(6, len(todo))) as ex:
                return dict(zip(todo, ex.map(one, todo)))

        got = fetch(ids)
        failed = [eid for eid, (_, err) in got.items() if err is not None]
        for eid in failed:
            if getattr(got[eid][1], "status", None) == 401:
                raise got[eid][1]
        if failed:
            got.update(fetch(failed))              # einmal wiederholen – gemeinsam, nicht eine nach der anderen
        errors = [err for _, err in got.values() if err is not None]
        if errors and len(errors) == len(ids):
            raise next((e for e in errors if e is not late), late)
        return {e: st for e, (st, _) in got.items() if st}

    def image(self, entity_id: str, timeout: int = 10) -> tuple[bytes, str]:
        """Aktuelles Bild einer Kamera (camera.*) oder eines Bild-Geräts (image.*): (Bytes, Content-Type)."""
        domain = entity_id.split(".", 1)[0]
        if domain not in ("camera", "image") or not ENTITY_ID.match(entity_id):
            raise HomeAssistantError("Home Assistant: ungültiges Bild.")
        hdrs: dict = {}
        status, data = request("GET", f"{self.base}/{domain}_proxy/{entity_id}", headers={**self.headers, "Accept": "image/*"},
                               timeout=timeout, verify_ssl=self.verify_ssl, raw=True, resp_headers=hdrs)
        if status == 401:
            raise HomeAssistantError("Home Assistant: Zugriffstoken ungültig.", status)
        if status >= 400 or not data:
            raise HomeAssistantError(f"Home Assistant: kein Bild ({'HTTP ' + str(status) if status >= 400 else 'leer'}).", status)
        ctype = hdrs.get("content-type", "image/jpeg").split(";")[0].strip()
        return data, ctype if ctype.startswith("image/") else "image/jpeg"

    def render(self, template: str, timeout: int = 15):
        """Lässt Home Assistant eine Vorlage ausrechnen (POST /api/template) und liefert das Ergebnis – JSON, wenn die
        Vorlage welches ausgibt, sonst Text. So kommt man an Geräte einer Integration samt Modell und Namen, die in
        /api/states nicht stehen. Braucht ein Token mit Admin-Rechten."""
        return self._call("POST", "/template", {"template": template}, timeout=timeout)

    def history(self, entity_ids: list[str], start: float, end: float, timeout: int = 30) -> dict[str, list[tuple[float, str]]]:
        """Zustandswechsel aus dem Verlauf (GET /api/history/period): je Gerät [(Zeit, Zustand)] in zeitlicher Folge,
        Zeiten als Unix-Sekunden zwischen ``start`` und ``end``. Gab es vor ``start`` schon einen Zustand, stellt Home
        Assistant ihn voran (mit der Zeit ``start``) – so weiß man, womit der Zeitraum beginnt. Ohne Attribute: Es zählt
        nur, wann sich der Zustand geändert hat. Geräte ohne Verlauf fehlen im Ergebnis."""
        ids = [e for e in dict.fromkeys(entity_ids) if ENTITY_ID.match(e)]
        start, end = int(start), int(end)
        if not ids or end <= start:
            return {}

        def iso(t: int) -> str:
            return urllib.parse.quote(datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds"), safe="")
        data = self._call("GET", f"/history/period/{iso(start)}?end_time={iso(end)}&filter_entity_id={','.join(ids)}"
                                 "&minimal_response&no_attributes", timeout=timeout)
        if not isinstance(data, list):
            raise HomeAssistantError("Home Assistant: unerwartete Antwort auf die Verlaufs-Abfrage.")
        out: dict[str, list[tuple[float, str]]] = {}
        for rows in data:
            if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict) or rows[0].get("entity_id") not in ids:
                continue
            seq = []
            for r in rows:
                try:
                    t = datetime.fromisoformat(str(r["last_changed"]).replace("Z", "+00:00")).timestamp()
                except (AttributeError, KeyError, TypeError, ValueError):
                    continue
                seq.append((float(min(max(t, start), end)), str(r.get("state") or "")))
            seq.sort(key=lambda x: x[0])
            out[rows[0]["entity_id"]] = seq
        return out

    def call(self, domain: str, service: str, entity_id: str) -> None:
        if not (ENTITY_ID.match(entity_id) and re.fullmatch(r"[a-z0-9_]+", domain) and re.fullmatch(r"[a-z0-9_]+", service)):
            raise HomeAssistantError("Home Assistant: ungültiger Aufruf.")
        self._call("POST", f"/services/{domain}/{service}", {"entity_id": entity_id}, timeout=10)

    # --- To-do-Listen -------------------------------------------------------------

    def todo_lists(self) -> list[dict]:
        """Alle To-do-Listen: [{id, name, open, features}] (für die Auswahl beim Einrichten)."""
        out = []
        for st in self.states():
            eid = st.get("entity_id", "")
            if eid.startswith("todo.") and ENTITY_ID.match(eid):
                attrs = st.get("attributes") or {}
                try:
                    features = int(attrs.get("supported_features") or 0)
                except (TypeError, ValueError):
                    features = 0
                out.append({"id": eid, "name": str(attrs.get("friendly_name") or eid)[:80],
                            "open": st.get("state") if str(st.get("state", "")).isdigit() else "", "features": features})
        return sorted(out, key=lambda x: x["name"].lower())

    def todo_items(self, entity_id: str) -> list[dict]:
        """Einträge einer Liste: [{uid, summary, status, description}] – offene und erledigte."""
        self._todo_check(entity_id)
        d = self._call("POST", "/services/todo/get_items?return_response", {"entity_id": entity_id}, timeout=15)
        try:
            items = d["service_response"][entity_id]["items"]
        except (KeyError, TypeError):
            raise HomeAssistantError("Home Assistant: unerwartete Antwort von todo.get_items.") from None
        out = []
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict) or not it.get("uid") or not str(it.get("summary") or "").strip():
                continue
            out.append({"uid": str(it["uid"])[:100], "summary": str(it["summary"]).strip()[:200],
                        "status": it.get("status") if it.get("status") in TODO_STATUS else "needs_action",
                        "description": str(it.get("description") or "").strip()[:200]})
        return out

    def todo_set_status(self, entity_id: str, uid: str, status: str, description: str | None = None) -> None:
        """Eintrag abhaken (completed) oder wieder öffnen (needs_action), auf Wunsch mit neuer Menge (description).
        Gibt es ihn nicht mehr, antwortet Home Assistant mit 400 (HomeAssistantError.status)."""
        self._todo_check(entity_id)
        if status not in TODO_STATUS or not uid:
            raise HomeAssistantError("Home Assistant: ungültiger Aufruf.")
        body = {"entity_id": entity_id, "item": uid, "status": status}
        if description and description.strip():
            try:
                self._call("POST", "/services/todo/update_item", {**body, "description": description.strip()[:200]}, timeout=15)
                return
            except HomeAssistantError as e:
                if e.status != 400:
                    raise                # 400: Liste kann keine Menge – ohne noch einmal (gibt es den Eintrag nicht, kommt wieder 400)
        self._call("POST", "/services/todo/update_item", body, timeout=15)

    def todo_add(self, entity_id: str, summary: str, description: str = "", describe: bool = True) -> None:
        """Neuer Eintrag. Kann die Liste keine Menge (describe=False oder 400), steht sie in Klammern im Namen."""
        self._todo_check(entity_id)
        summary, description = summary.strip()[:200], (description or "").strip()[:200]
        if description and describe:
            try:
                self._call("POST", "/services/todo/add_item", {"entity_id": entity_id, "item": summary, "description": description}, timeout=15)
                return
            except HomeAssistantError as e:
                if e.status != 400:
                    raise
        item = f"{summary} ({description})" if description else summary
        self._call("POST", "/services/todo/add_item", {"entity_id": entity_id, "item": item[:200]}, timeout=15)

    # --- KI-Aufgaben (ai_task, z. B. Claude) ---------------------------------------

    def ai_tasks(self) -> list[dict]:
        """Alle KI-Aufgaben-Entitäten (ai_task.*): [{id, name}] – für die Auswahl beim Einrichten."""
        return sorted(({"id": st["entity_id"], "name": str((st.get("attributes") or {}).get("friendly_name") or st["entity_id"])[:80]}
                       for st in self.states() if str(st.get("entity_id", "")).startswith("ai_task.") and ENTITY_ID.match(st["entity_id"])),
                      key=lambda x: x["name"].lower())

    def ai_generate(self, entity_id: str, task_name: str, instructions: str, timeout: int = 90):
        """ai_task.generate_data mit Antwort: der erzeugte Inhalt (meist Text)."""
        if not (entity_id.startswith("ai_task.") and ENTITY_ID.match(entity_id)):
            raise HomeAssistantError("Home Assistant: ungültige KI-Aufgabe.")
        d = self._call("POST", "/services/ai_task/generate_data?return_response",
                       {"entity_id": entity_id, "task_name": task_name[:60], "instructions": instructions}, timeout=timeout)
        try:
            return d["service_response"]["data"]
        except (KeyError, TypeError):
            raise HomeAssistantError("Home Assistant: unerwartete Antwort von ai_task.generate_data.") from None

    @staticmethod
    def _todo_check(entity_id: str) -> None:
        if not (entity_id.startswith("todo.") and ENTITY_ID.match(entity_id)):
            raise HomeAssistantError("Home Assistant: ungültige To-do-Liste.")
