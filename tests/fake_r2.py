"""A tiny in-process stand-in for the S3 API of a Cloudflare R2 bucket, for tests (real HTTP on localhost).

It implements only what app/blobstore.R2Store uses, path-style:
  PUT    /{bucket}/{key}                                   upload (Content-Type and Cache-Control kept)
  GET    /{bucket}/{key}  (If-None-Match -> 304)           download; HEAD the same without a body
  DELETE /{bucket}/{key}                                   204 whether or not it existed (as S3 does)
  GET    /{bucket}?list-type=2&prefix=..&continuation-token=..   ListObjectsV2, PAGE keys per page
Every request must carry a valid AWS SigV4 signature. The fake checks it with its own small implementation (not the app's), so a
signing bug fails here as well as in the published test vector. Two key pairs: a read-write one and a read-only one (403 on writes),
like the two R2 API tokens of the hosted setup. It is NOT the real service: the real bucket still has to be exercised once.
"""
from __future__ import annotations

import hashlib
import hmac
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, quote, unquote, urlsplit
from xml.sax.saxutils import escape

RW = ("rw-key-id", "rw-secret")
RO = ("ro-key-id", "ro-secret")


def _sig(secret: str, day: str, region: str, to_sign: str) -> str:
    k = hmac.new(("AWS4" + secret).encode(), day.encode(), hashlib.sha256).digest()
    for part in (region, "s3", "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    return hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()


class FakeR2:
    PAGE = 2                                        # small, so listing a handful of objects exercises continuation tokens

    def __init__(self, bucket: str = "snow-blobs"):
        self.bucket = bucket
        self.keys = {RW[0]: (RW[1], True), RO[0]: (RO[1], False)}
        self.objects: dict[str, dict] = {}          # key -> {"data", "type", "cache", "etag"}
        self.log: list[tuple[str, str, dict]] = []  # (method, path, lower-cased headers)
        self.lock = threading.Lock()
        fake = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _send(self, code: int, body: bytes = b"", ctype: str = "application/xml", head: bool = False, extra=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if not head:
                    self.wfile.write(body)

            def _error(self, code: int, what: str, head: bool = False):
                self._send(code, f"<Error><Code>{what}</Code></Error>".encode(), head=head)

            def _check(self, body: bytes) -> bool | None:
                """The caller's write permission if the signature is valid; None (after answering 403) if not."""
                auth = self.headers.get("Authorization", "")
                try:
                    algo, rest = auth.split(" ", 1)
                    f = dict(p.strip().split("=", 1) for p in rest.split(","))
                    key_id, day, region, service, term = f["Credential"].split("/")
                    names = f["SignedHeaders"].split(";")
                except ValueError:
                    self._error(403, "AccessDenied")
                    return None
                secret, can_write = fake.keys.get(key_id, (None, False))
                sha = self.headers.get("x-amz-content-sha256", "")
                hdr = {k.lower(): " ".join(v.split()) for k, v in self.headers.items()}
                u = urlsplit(self.path)
                query = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}"
                                 for k, v in sorted(parse_qsl(u.query, keep_blank_values=True)))
                canonical = "\n".join([self.command, u.path, query, "".join(f"{n}:{hdr.get(n, '')}\n" for n in names),
                                       ";".join(names), sha])
                to_sign = "\n".join([algo, hdr.get("x-amz-date", ""), f"{day}/{region}/{service}/{term}",
                                     hashlib.sha256(canonical.encode()).hexdigest()])
                ok = (secret is not None and algo == "AWS4-HMAC-SHA256" and "host" in names and "x-amz-date" in names
                      and sha == hashlib.sha256(body).hexdigest() and hmac.compare_digest(_sig(secret, day, region, to_sign), f["Signature"]))
                if not ok:
                    self._error(403, "SignatureDoesNotMatch")
                    return None
                return can_write

            def _key(self) -> str | None:
                path = urlsplit(self.path).path
                base = f"/{fake.bucket}/"
                return unquote(path[len(base):]) if path.startswith(base) else None

            def _record(self):
                with fake.lock:
                    fake.log.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}))

            def do_PUT(self):
                self._record()
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                can_write = self._check(body)
                if can_write is None:
                    return
                if not can_write:
                    return self._error(403, "AccessDenied")
                key = self._key()
                etag = '"' + hashlib.md5(body).hexdigest() + '"'
                with fake.lock:
                    fake.objects[key] = {"data": body, "type": self.headers.get("Content-Type", ""),
                                         "cache": self.headers.get("Cache-Control"), "etag": etag}
                self._send(200, extra={"ETag": etag})

            def do_DELETE(self):
                self._record()
                can_write = self._check(b"")
                if can_write is None:
                    return
                if not can_write:
                    return self._error(403, "AccessDenied")
                with fake.lock:
                    fake.objects.pop(self._key(), None)
                self._send(204)

            def _get(self, head: bool):
                self._record()
                if self._check(b"") is None:
                    return
                key = self._key()
                if key is None:                                     # /bucket?list-type=2...
                    return self._list()
                with fake.lock:
                    obj = fake.objects.get(key)
                if obj is None:
                    return self._error(404, "NoSuchKey", head=head)
                if self.headers.get("If-None-Match") == obj["etag"]:
                    return self._send(304, head=True, extra={"ETag": obj["etag"]})
                self._send(200, obj["data"], obj["type"] or "application/octet-stream", head=head, extra={"ETag": obj["etag"]})

            def _list(self):
                q = dict(parse_qsl(urlsplit(self.path).query, keep_blank_values=True))
                if q.get("list-type") != "2":
                    return self._error(400, "InvalidArgument")
                pre = q.get("prefix", "")
                with fake.lock:
                    keys = sorted(k for k in fake.objects if k.startswith(pre))
                start = int(q.get("continuation-token", "0") or 0)
                page = keys[start:start + fake.PAGE]
                more = start + fake.PAGE < len(keys)
                xml = ['<?xml version="1.0" encoding="UTF-8"?>',
                       '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">',
                       f"<Name>{fake.bucket}</Name><Prefix>{escape(pre)}</Prefix><KeyCount>{len(page)}</KeyCount>",
                       f"<IsTruncated>{'true' if more else 'false'}</IsTruncated>"]
                xml += [f"<Contents><Key>{escape(k)}</Key><Size>{len(fake.objects[k]['data'])}</Size></Contents>" for k in page]
                if more:
                    xml.append(f"<NextContinuationToken>{start + fake.PAGE}</NextContinuationToken>")
                xml.append("</ListBucketResult>")
                self._send(200, "".join(xml).encode())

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
