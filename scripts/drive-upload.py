#!/usr/bin/env python3
"""Upload a large file to Google Drive via a pre-authorized resumable session URI.

Usage: DRIVE_UPLOAD_URI=... python3 scripts/drive-upload.py <file>
Uses http.client directly so 308 Resume-Incomplete responses are handled
exactly. Progress and errors are emitted as ::notice / ::error annotations.
"""
import hashlib
import http.client
import json
import os
import sys
import time
from urllib.parse import urlparse

CHUNK = 8 * 1024 * 1024


def notice(title, msg):
    print(f"::notice title={title}::{msg}", flush=True)


def put(uri_parts, body, headers):
    conn = http.client.HTTPSConnection(uri_parts.hostname, 443, timeout=900)
    path = uri_parts.path + ("?" + uri_parts.query if uri_parts.query else "")
    conn.request("PUT", path, body=body, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    hdrs = {k.lower(): v for k, v in resp.getheaders()}
    conn.close()
    return resp.status, hdrs, data


def query_received(parts, total):
    status, hdrs, body = put(parts, b"", {
        "X-Goog-Upload-Command": "query",
        "X-Goog-Upload-Total-Size": str(total),
        "Content-Length": "0",
    })
    received = hdrs.get("x-goog-upload-size-received", "0")
    print(f"query: HTTP {status} status={hdrs.get('x-goog-upload-status','')} received={received} body={body[:200]!r}", flush=True)
    return int(received or 0)


def put_chunk(parts, data, offset, total, final):
    status, hdrs, body = put(parts, data, {
        "X-Goog-Upload-Offset": str(offset),
        "X-Goog-Upload-Command": "upload, finalize" if final else "upload",
        "X-Goog-Upload-Total-Size": str(total),
        "Content-Type": "video/x-matroska",
        "Content-Length": str(len(data)),
    })
    up_status = hdrs.get("x-goog-upload-status", "")
    if status in (200, 201, 308) or up_status in ("active", "final"):
        return status, up_status, body.decode("utf-8", "replace")
    raise RuntimeError(f"HTTP {status} upload_status={up_status} at offset {offset}: {body[:600]!r}")


def main():
    uri = os.environ.get("DRIVE_UPLOAD_URI", "")
    if not uri:
        print("::error title=Missing upload URI::DRIVE_UPLOAD_URI env is empty")
        return 2
    parts = urlparse(uri)
    path = sys.argv[1]
    total = os.path.getsize(path)
    try:
        md5 = hashlib.md5()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(4 * 1024 * 1024), b""):
                md5.update(block)
        notice("MD5", md5.hexdigest())
        print(f"Uploading {path} ({total} bytes)", flush=True)

        try:
            offset = query_received(parts, total)
        except Exception as exc:
            print(f"initial query failed ({exc}); starting at 0", flush=True)
            offset = 0
        if offset:
            notice("Resume offset", str(offset))

        last_report = -1
        with open(path, "rb") as f:
            while offset < total:
                f.seek(offset)
                data = f.read(CHUNK)
                if not data:
                    break
                final = offset + len(data) >= total
                done = False
                for attempt in range(5):
                    try:
                        status, up_status, body = put_chunk(parts, data, offset, total, final)
                        done = True
                        break
                    except Exception as exc:
                        print(f"chunk at {offset} failed (attempt {attempt+1}): {exc}", flush=True)
                        if attempt == 4:
                            raise
                        time.sleep(10 * (attempt + 1))
                        received = query_received(parts, total)
                        if received != offset:
                            offset = received
                            break
                if not done:
                    continue
                if final:
                    meta = {}
                    try:
                        meta = json.loads(body) if body else {}
                    except Exception:
                        pass
                    notice("Drive file id", meta.get("id", ""))
                    notice("Drive file name", meta.get("name", ""))
                    notice("Drive file size", meta.get("size", ""))
                    if not meta.get("id"):
                        raise RuntimeError(f"final chunk without file id: body={body[:600]!r}")
                    return 0
                offset += len(data)
                pct = (offset * 100) // total
                if pct // 10 != last_report:
                    last_report = pct // 10
                    notice("Upload progress", f"{pct}% ({offset}/{total})")
        raise RuntimeError("Reached EOF before finalize")
    except Exception as exc:
        print(f"::error title=Drive upload failed::{str(exc)[:700]}")
        raise


if __name__ == "__main__":
    sys.exit(main())
