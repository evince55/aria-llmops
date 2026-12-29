"""The stand-in for Aria's server gives the answers the app expects."""
import json
import sys
import urllib.error
import urllib.request

import pytest

if sys.platform == "win32" or sys.version_info < (3, 11):
    pytest.skip("the runner needs macOS or Linux and Python 3.11", allow_module_level=True)

from team import fake_server


def test_the_fake_server_answers_like_arias(tmp_path):
    song = fake_server.make_song(tmp_path / "song.wav", seconds=1)
    server = fake_server.start(song, port=0)
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def get(path, **headers):
        return urllib.request.urlopen(urllib.request.Request(base + path, headers=headers), timeout=5)
    try:
        found = json.load(get("/api/search?q=x&limit=25&offset=0"))
        assert set(found[0]) == {"id", "title", "artist", "thumbnail", "duration"}
        assert json.load(get("/api/search?q=x&offset=25")) == []
        stream = json.load(get(f"/api/resolve?video_id={found[0]['id']}"))["url"]
        part = get(stream.replace(base, ""), Range="bytes=0-1")
        assert part.status == 206 and part.headers["Content-Range"] == f"bytes 0-1/{song.stat().st_size}"
        with pytest.raises(urllib.error.HTTPError):
            get("/api/nothing")
    finally:
        server.shutdown()
        server.server_close()
