import json
import threading
import tomllib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from synced_data.copying import Copying, CopyingError, info_of, stanza_of, with_source

_STARTER = """# ── the unified grid and search index ──────────────────────────────────
# Sources go above this block.

[[groups]]
id = "unified_grid_and_search_index"
name = "Grid and Search Index"

[[steps]]
group = "unified_grid_and_search_index"
function = "unified_grid_and_search_index"
command = "datalib-step"
inputs = ["*/render_markdown"]
"""


def _group_ids(text: str) -> list[str]:
    return [str(group["id"]) for group in tomllib.loads(text)["groups"]]


def _kind_of(service: str) -> str | None:
    info = info_of(service)
    return None if info is None else info.data_type


def test_the_services_it_copies_are_known_by_name_and_by_scope() -> None:
    assert _kind_of("google-gmail") == "email"
    assert _kind_of("google-gmail-api") == "email"
    assert _kind_of("google-calendar-api") == "calendar"
    assert _kind_of("slack-api") == "slack"
    assert _kind_of("strava") == "strava"
    assert _kind_of("github-rest-api") is None
    assert _kind_of("google-drive-api") is None


@pytest.mark.parametrize("kind", ["email", "calendar", "slack", "strava"])
def test_a_source_goes_above_the_grid_and_the_config_still_reads(kind: str) -> None:
    stanza = stanza_of(kind)
    assert stanza is not None
    text = with_source(_STARTER, stanza)
    assert _group_ids(text) == [kind, "unified_grid_and_search_index"]
    assert text.endswith(_STARTER)


def test_a_second_source_goes_below_the_first() -> None:
    first = with_source(_STARTER, stanza_of("email") or "")
    both = with_source(first, stanza_of("slack") or "")
    assert _group_ids(both) == ["email", "slack", "unified_grid_and_search_index"]


def test_a_config_without_the_grid_gets_the_source_at_its_end() -> None:
    text = with_source('[[groups]]\nid = "strava"\ntype = "strava"\n', stanza_of("email") or "")
    assert _group_ids(text) == ["strava", "email"]


class _FakeEngine:
    """The sync engine's three routes the copying uses: health, writing the config, and asking for a sync."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.syncs: list[list[str]] = []
        engine = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 -- the base method's own name
                return

            def _answer(self, body: object) -> None:
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _body(self) -> dict[str, object]:
                return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

            def do_GET(self) -> None:
                self._answer({"ok": True})

            def do_PUT(self) -> None:
                text = str(self._body()["text"])
                tomllib.loads(text)
                (engine.root / "config.toml").write_text(text, encoding="utf-8")
                self._answer({"ok": True})

            def do_POST(self) -> None:
                listed = self._body()["roots"]
                roots = [str(each) for each in listed] if isinstance(listed, list) else []
                engine.syncs.append(roots)
                self._answer([{"id": f"request-{len(engine.syncs)}"}])

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[_FakeEngine]:
    root = tmp_path / "store"
    (root / "system").mkdir(parents=True)
    (root / "system" / "api-token").write_text("token", encoding="utf-8")
    (root / "config.toml").write_text(_STARTER, encoding="utf-8")
    fake = _FakeEngine(root)
    yield fake
    fake.server.shutdown()


def test_copying_adds_the_source_and_starts_its_first_sync(engine: _FakeEngine) -> None:
    copying = Copying(engine.root, engine.origin)
    assert copying.start("google-gmail").stage == "preparing"
    copying.wait("email", 10)
    (state,) = copying.states().jobs
    assert state.stage == "done", state.message
    assert state.request_ids == ("request-1",)
    assert _group_ids((engine.root / "config.toml").read_text(encoding="utf-8")) == ["email", "unified_grid_and_search_index"]
    assert engine.syncs == [["email/ingest"]]


def test_a_source_already_copied_is_not_added_twice(engine: _FakeEngine) -> None:
    (engine.root / "config.toml").write_text(with_source(_STARTER, stanza_of("strava") or ""), encoding="utf-8")
    before = (engine.root / "config.toml").read_text(encoding="utf-8")
    copying = Copying(engine.root, engine.origin)
    copying.start("strava")
    copying.wait("strava", 10)
    assert copying.states().jobs[0].stage == "done"
    assert (engine.root / "config.toml").read_text(encoding="utf-8") == before
    assert engine.syncs == [["strava/ingest"]]


def test_a_failed_install_says_so(tmp_path: Path) -> None:
    root = tmp_path / "empty"
    script = tmp_path / "install.sh"
    script.write_text("exit 3\n", encoding="utf-8")
    copying = Copying(root, "http://127.0.0.1:9", install_script=script)
    copying.start("slack")
    copying.wait("slack", 10)
    (state,) = copying.states().jobs
    assert state.stage == "failed"
    assert state.message is not None and "didn't finish" in state.message


def test_a_service_it_cannot_copy_is_refused(tmp_path: Path) -> None:
    with pytest.raises(CopyingError):
        Copying(tmp_path, "http://127.0.0.1:9").start("github")
