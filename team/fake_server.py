"""A small stand-in for Aria's server, so UI tests never touch the real one.

It gives the same answers as backend/app.py for the calls the app makes. When a ticket changes the
real server's answers, this file must change too.
"""
from __future__ import annotations

import json
import math
import re
import struct
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from team.shell import sh

PORT = 8765
SONGS = [{"id": f"fakesong{n:03d}", "title": f"Fake Song {n}", "artist": "Fake Artist",
          "thumbnail": None, "duration": 30.0} for n in range(1, 6)]


def make_song(path: Path, note: int = 440, seconds: int = 30) -> Path:
    """Write a quiet tone as a .wav, or as .m4a when the path ends in that."""
    path.parent.mkdir(parents=True, exist_ok=True)
    wav = path.with_suffix(".wav")
    with wave.open(str(wav), "wb") as out:
        out.setparams((1, 2, 22050, 0, "NONE", ""))
        out.writeframes(b"".join(
            struct.pack("<h", int(3000 * math.sin(2 * math.pi * note * i / 22050)))
            for i in range(22050 * seconds)))
    if path.suffix == ".m4a":
        sh(["afconvert", "-f", "m4af", "-d", "aac", wav, path])
        wav.unlink()
    return path


def start(song: Path, port: int = PORT) -> ThreadingHTTPServer:
    """Serve in the background. Every stream plays `song`. Call .shutdown() to stop."""
    audio = song.read_bytes()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def send(self, body: bytes, kind="application/json", status=200, **headers):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            stream = f"/api/stream/{query.get('video_id', 'fakesong001')}.bestaudio.m4a"
            if url.path.startswith("/api/stream/"):
                return self.send_audio()
            answers = {
                "/api/health": {"status": "ok", "version": "fake"},
                "/api/search": SONGS[int(query.get("offset", 0)):],
                "/api/radio": SONGS,
                "/api/play": {"url": stream, "cached": True},
                "/api/resolve": {"url": f"http://{self.headers['Host']}{stream}", "duration": 30.0},
                "/api/cover": {"cover_url": None, "source": None},
            }
            if url.path in answers:
                return self.send(json.dumps(answers[url.path]).encode())
            self.send(b'{"detail": "Not Found"}', status=404)

        do_HEAD = do_GET

        def do_POST(self):
            # Read the body even though it isn't used: the connection stays open for the next call.
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send(b'{"detail": "Not Found"}', status=404)

        do_DELETE = do_POST

        def send_audio(self):
            """iPhones ask for audio in ranges, and refuse a server that ignores them."""
            wanted = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
            if not wanted:
                return self.send(audio, "audio/mp4", Accept_Ranges="bytes")
            first = int(wanted[1])
            last = min(int(wanted[2] or len(audio)), len(audio) - 1)
            if first > last:
                return self.send(b"", "audio/mp4", 416, Content_Range=f"bytes */{len(audio)}")
            self.send(audio[first:last + 1], "audio/mp4", 206, Accept_Ranges="bytes",
                      Content_Range=f"bytes {first}-{last}/{len(audio)}")

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
