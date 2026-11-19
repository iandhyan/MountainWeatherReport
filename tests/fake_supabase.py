"""A tiny in-process stand-in for the Supabase Storage REST API, for tests (real HTTP on localhost).

It implements only what app/blobstore.py uses and mirrors the documented behaviour:
  POST   /storage/v1/object/{bucket}/{path}                 upload (service key; x-upsert; cache-control kept)
  POST   /storage/v1/object/list/{bucket}                   list a folder prefix (service key); folders come back without an id
  DELETE /storage/v1/object/{bucket}                        {"prefixes": [...]} (service key)
  GET    /storage/v1/object/authenticated/{bucket}/{path}   download (service key)
  GET/HEAD /storage/v1/object/public/{bucket}/{path}        download, no key (public bucket)
A missing object answers 400 with a JSON body, as Supabase does. It is NOT the real service: the real API still has to be
exercised once against a Supabase project (see the deployment plan).
"""
from __future__ import annotations

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

KEY = "test-service-key"


class FakeSupabase:
    def __init__(self, bucket: str = "snow-public", key: str = KEY):
        self.bucket, self.key = bucket, key
        self.objects: dict[str, dict] = {}        # path -> {"data", "type", "cache"}
        self.log: list[tuple[str, str, dict]] = []  # (method, path, lower-cased headers)
        self.lock = threading.Lock()
        self.fail_next = 0
        fake = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            # -- plumbing
            def _body(self) -> bytes:
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def _send(self, code: int, body: bytes = b"", ctype: str = "application/json", head: bool = False):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if not head:
                    self.wfile.write(body)

            def _json(self, code: int, obj):
                self._send(code, json.dumps(obj).encode())

            def _authed(self) -> bool:
                ok = self.headers.get("Authorization") == f"Bearer {fake.key}" and self.headers.get("apikey") == fake.key
                if not ok:
                    self._json(400, {"statusCode": "403", "error": "Unauthorized", "message": "new row violates row-level security policy"})
                return ok

            def _record(self):
                with fake.lock:
                    fake.log.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}))

            def _flaky(self) -> bool:
                """Answer 503 while `fail_next` > 0 (to exercise client retries)."""
                with fake.lock:
                    if fake.fail_next <= 0:
                        return False
                    fake.fail_next -= 1
                self._body()
                self._send(503, b'{"error":"unavailable"}')
                return True

            def _split(self, prefix: str):
                """'/storage/v1/object/<prefix>/<bucket>/<path>' -> path, or None."""
                base = f"/storage/v1/object/{prefix}{fake.bucket}/"
                return unquote(self.path[len(base):]) if self.path.startswith(base) else None

            # -- verbs
            def do_POST(self):
                self._record()
                if self._flaky():
                    return
                data = self._body()
                if not self._authed():
                    return
                if self.path == f"/storage/v1/object/list/{fake.bucket}":
                    req = json.loads(data)
                    pre = (req.get("prefix") or "").strip("/")
                    pre = pre + "/" if pre else ""
                    seen, rows = set(), []
                    with fake.lock:
                        items = sorted(fake.objects)
                    for p in items:
                        if not p.startswith(pre):
                            continue
                        rest = p[len(pre):]
                        if "/" in rest:
                            top = rest.split("/")[0]
                            if top not in seen:
                                seen.add(top)
                                rows.append({"name": top, "id": None})
                        else:
                            rows.append({"name": rest, "id": str(uuid.uuid5(uuid.NAMESPACE_URL, p)),
                                         "metadata": {"size": len(fake.objects[p]["data"])}})
                    off, lim = int(req.get("offset", 0)), int(req.get("limit", 100))
                    return self._json(200, rows[off:off + lim])
                path = self._split("")
                if path is None:
                    return self._json(404, {"error": "not_found"})
                upsert = self.headers.get("x-upsert", "false").lower() == "true"
                with fake.lock:
                    if path in fake.objects and not upsert:
                        return self._json(400, {"statusCode": "409", "error": "Duplicate", "message": "The resource already exists"})
                    fake.objects[path] = {"data": data, "type": self.headers.get("Content-Type", ""),
                                          "cache": self.headers.get("Cache-Control")}
                self._json(200, {"Key": f"{fake.bucket}/{path}"})

            def do_DELETE(self):
                self._record()
                req = json.loads(self._body() or b"{}")
                if not self._authed():
                    return
                gone = []
                with fake.lock:
                    for p in req.get("prefixes", []):
                        if fake.objects.pop(p, None) is not None:
                            gone.append({"name": p})
                self._json(200, gone)

            def _get(self, head: bool):
                self._record()
                if self._flaky():
                    return
                path = self._split("public/")
                if path is None:
                    path = self._split("authenticated/")
                    if path is None or not self._authed():
                        return self._json(404, {"error": "not_found"}) if path is None else None
                with fake.lock:
                    obj = fake.objects.get(path)
                if obj is None:
                    return self._send(400, json.dumps({"statusCode": "404", "error": "not_found", "message": "Object not found"}).encode(),
                                      head=head)
                self._send(200, obj["data"], obj["type"] or "application/octet-stream", head=head)

            def do_GET(self):
                self._get(False)

            def do_HEAD(self):
                self._get(True)

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self._srv.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        threading.Thread(target=self._srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self._srv.shutdown()
        self._srv.server_close()

    def paths(self, prefix: str = "") -> list[str]:
        with self.lock:
            return sorted(p for p in self.objects if p.startswith(prefix))
