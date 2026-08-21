"""Serves the reporting dashboard to a browser on this machine.

The tkinter dashboard works and is what the tray opens when this is off. It
cannot, however, be made to look like a piece of modern software: Tk draws
square corners, one font, and no shadow, and no amount of care changes that. A
radiologist looking at a screen all day is entitled to a window that does not
look like 1998, so the same data is served as a page instead.

Nothing about the pipeline moves. This is a view: it reads the worklist, the
detected format and the current draft, and it calls the same `toggle` the
hotkey calls. Every guard, every template and every model stays exactly where
it was, and turning the page off leaves a working tool.

**No new dependency.** `http.server` is in the standard library, and a
single-user dashboard on the loopback interface is precisely the case it
handles well. FastAPI would bring uvicorn, starlette, pydantic and anyio to
serve one page to one person on one machine.

**Bound to 127.0.0.1.** Not because localhost is a security boundary worth
leaning on, but because this serves patient names and a clinical draft, and the
difference between binding the loopback and binding every interface is the
difference between a window and a website.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

log = logging.getLogger("desktop.webui")

STATIC = Path(__file__).resolve().parent / "webui"
HOST = "127.0.0.1"
DEFAULT_PORT = 8756

# How many level samples the waveform keeps. The page asks for the state ten
# times a second and draws the whole run, so this is about two seconds of
# history -- enough to look alive, short enough to stay honest about *now*.
WAVE_SAMPLES = 64


class _Handler(BaseHTTPRequestHandler):
    server_version = "VGVox"

    # Silences the one-line-per-request logging that would otherwise bury the
    # dictation log under ten polls a second.
    def log_message(self, *args) -> None:
        pass

    # -- plumbing ----------------------------------------------------------

    @property
    def api(self):
        return self.server.api

    def _send(self, payload, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def _file(self, name: str) -> None:
        path = (STATIC / name).resolve()
        # A dashboard that will serve any path it is asked for is a file server
        # for the whole disk, and this one holds patient data.
        if not str(path).startswith(str(STATIC.resolve())) or not path.is_file():
            self.send_error(404)
            return
        data = path.read_bytes()
        kind = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    # -- routes ------------------------------------------------------------

    def do_GET(self) -> None:
        route = self.path.split("?")[0]
        try:
            if route in ("/", "/index.html"):
                self._file("index.html")
            elif route.startswith("/api/"):
                self._send(self.api.get(route[5:]))
            else:
                self._file(route.lstrip("/"))
        except BrokenPipeError:
            pass                     # the page navigated away mid-poll
        except Exception as exc:
            log.exception("GET %s failed", route)
            self._send({"error": str(exc)}, 500)

    def do_POST(self) -> None:
        route = self.path.split("?")[0]
        try:
            if not route.startswith("/api/"):
                self.send_error(404)
                return
            self._send(self.api.post(route[5:], self._body()))
        except BrokenPipeError:
            pass
        except Exception as exc:
            log.exception("POST %s failed", route)
            self._send({"error": str(exc)}, 500)


class Api:
    """Everything the page can ask for, and everything it can do.

    Deliberately thin. Each method either reads state the app already holds or
    puts a request on the app's queue -- there is no reporting logic here, and a
    second implementation of any of it would be a second thing to keep right.
    """

    def __init__(self, app):
        self.app = app
        self._levels = [0.0] * WAVE_SAMPLES

    # --- reads -------------------------------------------------------------

    def get(self, name: str) -> dict:
        if name == "state":
            return self.state()
        if name == "cases":
            return {"cases": self.cases()}
        if name == "context":
            return self.context()
        if name == "draft":
            return {"draft": self.draft()}
        if name == "history":
            return {"history": self.app.history()}
        return {"error": f"unknown route {name!r}"}

    def state(self) -> dict:
        state = getattr(self.app, "state", "idle")
        level = 0.0
        if state == "recording":
            try:
                level = float(self.app._recorder.level)
            except Exception:
                level = 0.0
        self._levels = self._levels[1:] + [round(level, 4)]

        started = getattr(self.app, "recording_started", None)
        import time

        return {
            "state": state,
            "levels": self._levels,
            # Recorded seconds, not wall clock. They are the same until the
            # doctor pauses, and after that the wall clock is measuring the
            # interruption rather than the dictation.
            "elapsed": self._elapsed(state, started),
            "hotkey": self.app.hotkey.label(),
            "dictating_into": getattr(self.app, "dictate_target", None),
            "draft_version": getattr(self.app, "draft_version", 0),
            "error": getattr(self.app, "last_error", None),
            "finalized": getattr(self.app, "finalized", None),
            "paused": bool(getattr(self.app._recorder, "paused", False)) if state == "recording" else False,
        }

    def _elapsed(self, state: str, started) -> float:
        if state == "recording":
            try:
                return round(float(self.app._recorder.seconds), 1)
            except Exception:
                pass
        import time

        return round(time.time() - started, 1) if started else 0.0

    def cases(self) -> list[dict]:
        import os

        try:
            from radiology import dicom_context, worklist

            setting = (os.getenv("RADIOLOGY_CONTEXT") or "").strip()
            if setting.startswith("worklist:"):
                patients = worklist.load(setting[9:].strip())
            elif setting.startswith("dicom:"):
                from radiology import dicom_reader

                patients = [s.as_dict() for s in dicom_reader.scan(setting[6:].strip())]
            else:
                current = dicom_context.get_provider().current()
                patients = [] if current.is_empty() else [current.as_dict()]
        except Exception:
            log.exception("could not load the worklist")
            return []

        selected = (os.getenv("RADIOLOGY_PATIENT") or "").strip().lower()
        out = []
        for patient in patients:
            out.append({
                "id": patient.get("patient_id", ""),
                "name": patient.get("patient_name", ""),
                "age": patient.get("age", ""),
                "sex": patient.get("sex", ""),
                "modality": patient.get("modality", ""),
                "body_part": patient.get("body_part", ""),
                "study": patient.get("study_description", ""),
                "date": patient.get("study_date", ""),
                "referrer": patient.get("referring_physician", ""),
                "selected": bool(selected) and patient.get("patient_id", "").lower() == selected,
            })
        return out

    def context(self) -> dict:
        """The patient, and the format their scan implies."""
        try:
            from radiology import context as context_module
            from radiology import dicom_context, registry

            study = dicom_context.get_provider().current().as_dict()
            formats = [{"id": t["template_id"], "name": t["name"], "authored": True}
                       for t in registry.formats().values()]
            formats += [{"id": tid, "name": name, "authored": False}
                        for tid, name in registry.choices()]

            modality = (study.get("modality") or "").upper()
            authored = registry.authored_for(modality) if modality else None
            detection = context_module.detect("", study) if study else None

            if authored:
                chosen, source, confirm, reason = (
                    authored["template_id"], "the scan", False, None)
            elif detection and detection.template_id:
                chosen = detection.template_id
                source = detection.source
                confirm = detection.needs_confirmation
                reason = detection.reason
            else:
                chosen, source, confirm, reason = None, None, True, "No format detected."

            return {"study": study, "formats": formats, "template_id": chosen,
                    "source": source, "needs_confirmation": confirm, "reason": reason}
        except Exception as exc:
            log.exception("context failed")
            return {"study": {}, "formats": [], "template_id": None,
                    "needs_confirmation": True, "reason": str(exc)}

    def draft(self) -> dict | None:
        draft = getattr(self.app, "current_draft", None)
        if draft is None:
            return None
        return {
            "template_id": draft.template_id,
            "template_name": draft.template_name,
            # Not one of the sections. It is drawn above them and is not
            # editable, because it came off the scan rather than out of the
            # dictation.
            "header": draft.header or "",
            "sections": [
                {"id": sid,
                 "title": draft.section_titles.get(sid, sid),
                 "text": draft.sections.get(sid, "") or "",
                 "flagged": sid in (draft.flagged_sections or []),
                 "templated": [t.strip() for t in (draft.templated_lines or {}).get(sid, [])]}
                for sid in draft.section_order
            ],
            "reasons": draft.review_reasons or [],
            "needs_review": draft.needs_review,
            "elapsed": draft.elapsed_s,
            "transcript": draft.transcript,
            "study": draft.study or {},
            "exemplar": draft.exemplar_source,
        }

    # --- writes ------------------------------------------------------------

    def post(self, name: str, body: dict) -> dict:
        if name == "record":
            self.app.toggle()
            return {"ok": True}
        if name == "dictate":
            self.app.dictate_into(body.get("section") or None)
            return {"ok": True, "section": body.get("section")}
        if name == "select":
            return self._select(body.get("patient_id"))
        if name == "format":
            return self._format(body.get("template_id"))
        if name == "pause":
            return self.app.toggle_pause()
        if name == "history-item":
            return self.app.history_item(body.get("id") or "")
        if name == "history-open":
            return self.app.reopen_history(body.get("id") or "")
        if name == "finalize":
            return self.app.finalize_report(body.get("sections") or {})
        if name == "text":
            return {"text": self._sections_from(body.get("sections") or {})}
        if name == "insert":
            return self._insert(body.get("sections") or {})
        if name == "save":
            return self._save(body.get("sections") or {})
        if name == "regenerate":
            return self._regenerate(body.get("template_id"))
        if name == "dismiss-error":
            self.app.last_error = None
            return {"ok": True}
        return {"error": f"unknown route {name!r}"}

    def _select(self, patient_id: str | None) -> dict:
        import os

        if not patient_id:
            return {"error": "no patient"}
        os.environ["RADIOLOGY_PATIENT"] = patient_id
        log.info("patient selected: %s", patient_id)
        return {"ok": True, "context": self.context()}

    def _format(self, template_id: str | None) -> dict:
        if not template_id:
            return {"error": "no format"}
        self.app.forced_template = template_id
        log.info("format overridden: %s", template_id)
        return {"ok": True}

    def _sections_from(self, edited: dict) -> str:
        from .report_review import assemble

        draft = getattr(self.app, "current_draft", None)
        if draft is None:
            return ""
        merged = {sid: edited.get(sid, draft.sections.get(sid, "") or "")
                  for sid in draft.section_order}
        return assemble(draft.section_order, draft.section_titles, merged, draft.header)

    def _insert(self, edited: dict) -> dict:
        text = self._sections_from(edited)
        if not text.strip():
            return {"error": "every section is empty"}
        self.app.post_dashboard_insert(text)
        return {"ok": True, "characters": len(text)}

    def _save(self, edited: dict) -> dict:
        import json as _json
        import os
        from datetime import datetime

        draft = getattr(self.app, "current_draft", None)
        if draft is None:
            return {"error": "no draft"}

        folder = self.app.drafts_dir()
        folder.mkdir(parents=True, exist_ok=True)
        study = draft.study or {}
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = folder / f"{study.get('patient_id') or 'report'}-{stamp}.json"

        payload = draft.as_dict()
        payload["sections"] = {sid: edited.get(sid, draft.sections.get(sid, "") or "")
                               for sid in draft.section_order}
        payload["report_text"] = self._sections_from(edited)
        payload["saved_at"] = datetime.now().isoformat(timespec="seconds")
        path.write_text(_json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        log.info("draft saved: %s", path)
        return {"ok": True, "path": str(path)}

    def _regenerate(self, template_id: str | None) -> dict:
        draft = getattr(self.app, "current_draft", None)
        if draft is None:
            return {"error": "no draft to regenerate"}
        self.app.regenerate_draft(template_id)
        return {"ok": True}


def _free_port(start: int) -> int:
    """The first port from `start` that will accept a bind.

    A second copy of the app, or anything else already on 8756, should move the
    dashboard rather than stop the tool starting.
    """
    for port in range(start, start + 20):
        with socket.socket() as probe:
            try:
                probe.bind((HOST, port))
                return port
            except OSError:
                continue
    return start


def serve(app, port: int = DEFAULT_PORT) -> str:
    """Start the dashboard server. Returns the URL it is on."""
    port = _free_port(port)
    httpd = ThreadingHTTPServer((HOST, port), _Handler)
    httpd.api = Api(app)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, name="webui", daemon=True).start()
    url = f"http://{HOST}:{port}/"
    log.info("dashboard on %s", url)
    return url
