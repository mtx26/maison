"""Lia against a real Tempo (its package, PostgreSQL, its MCP server over real HTTP), the model
scripted: Home Assistant's contract (``POST /v1/conversation``) kept through Lia.

Needs the ``tempo-backend`` package (group ``tempo``, installed by default) and
``LIA_TEST_DATABASE_URL`` (a PostgreSQL where a database can be created); skipped otherwise."""

import os
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lia.app import create_app
from lia.config import Settings
from lia.loop import LLMUnavailableError
from tests.scripted import ScriptedChat, calls, says

tempo_app = pytest.importorskip("tempo.api.app")
BASE_URL = os.environ.get("LIA_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not BASE_URL, reason="LIA_TEST_DATABASE_URL not set")

API = "Hq8Wm2Zr5Tx9Lb3Nc7Vd1Kf4Gs6Pj0YeUa"
LIA = "L" + API[1:]
HA = "H" + API[1:]
PLACE = {"place_id": "campus", "name": "Campus", "latitude": 50.85, "longitude": 4.35}


@pytest.fixture(scope="module")
def database() -> Iterator[str]:
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session
    from tempo.db.migrations import upgrade_to_head
    from tempo.db.models import PlaceRow
    from tempo.db.store import place_directory, set_base_locations
    from tempo.transport.location import rotation

    assert BASE_URL is not None
    admin = create_engine(BASE_URL, isolation_level="AUTOCOMMIT")
    name = f"lia_test_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    url = make_url(BASE_URL).set(database=name).render_as_string(hide_password=False)
    upgrade_to_head(url)
    engine = create_engine(url)
    with Session(engine) as session:  # a residence, for a plan to preview
        session.add(PlaceRow(id="home", name="Kot", latitude=50.668, longitude=4.612))
        session.flush()
        home = place_directory(session).get("home")
        assert home is not None
        set_base_locations(session, rotation([home], date(2026, 1, 2), 7))
        session.commit()
    engine.dispose()
    try:
        yield url
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(scope="module")
def tempo(database: str) -> Iterator[str]:
    import uvicorn
    from tempo.config import Settings as TempoSettings

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    from tempo.transport.routing import PlanPage

    class NoJourney:  # no activity to reach: Tempo's planner asks for nothing
        def plan(self, request: Any) -> PlanPage:
            return PlanPage()

    app = tempo_app.create_app(TempoSettings(api_token=API, lia_token=LIA, database_url=database))
    app.state.routing = NoJourney()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def lia(tempo: str, tmp_path: Path, chat: ScriptedChat) -> TestClient:
    settings = Settings(
        ha_token=HA,
        servers={"tempo": f"{tempo}/mcp"},
        server_tokens={"tempo": LIA},
        data_dir=tmp_path,
        llm_model="gemini-x",
    )
    app = create_app(settings, gemini=object(), chat=chat)
    return TestClient(app, headers={"Authorization": f"Bearer {HA}"})


def places(tempo: str) -> list[str]:
    import httpx2

    with httpx2.Client(base_url=tempo, headers={"Authorization": f"Bearer {API}"}) as rest:
        listed = rest.post("/v1/operations/list_places", json={}).json()["result"]["places"]
    return sorted(place["id"] for place in listed)


def say(
    client: TestClient, text: str, conversation_id: str | None = None, **headers: str
) -> dict[str, Any]:
    body = {"text": text} | (
        {} if conversation_id is None else {"conversation_id": conversation_id}
    )
    answer = client.post("/v1/conversation", json=body, headers=headers)
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def test_a_change_is_previewed_then_applied_after_yes(tempo: str, tmp_path: Path) -> None:
    chat = ScriptedChat(
        calls(("upsert_place", PLACE)),
        says("J'ajoute Campus, d'accord ?"),
    )
    client = lia(tempo, tmp_path, chat)
    preview = say(client, "Ajoute le lieu Campus", "lia-a")
    assert preview["status"] == "pending_confirmation", preview
    assert preview["used_llm"] and not preview["changed"]
    assert chat.tools is not None and chat.tools.first == frozenset({"decide_proposal"})
    assert chat.model == "gemini-x"
    assert "campus" not in places(tempo)
    (block,) = preview["display"]  # Tempo's block for Lia's card, labelled with its server
    assert (block["element"], block["server"]) == ("tempo-plan-preview", "tempo")
    assert block["data"]["proposal_id"] == preview["proposal_id"]
    assert [a["say"] for a in block["actions"]] == ["oui", "non"]

    decide = calls(("decide_proposal", {"proposal_id": preview["proposal_id"], "approve": True}))
    # Another conversation does not see the request (the user's choice of 08/12).
    chat.steps += [decide, says("Je ne la trouve pas.")]
    elsewhere = say(client, "oui", "lia-b")
    assert not elsewhere["changed"] and "campus" not in places(tempo), elsewhere
    assert chat.results[-1][0][1]["ok"] is False
    chat.steps += [decide, says("C'est fait.")]
    done = say(client, "oui", "lia-a")  # in its conversation
    assert done["status"] == "completed" and done["changed"], done
    assert done["servers"] == ["tempo"]  # Home Assistant tells the integrations of these
    assert "campus" in places(tempo)
    history, prompt = chat.opened[-1]
    assert prompt.endswith(" oui") and preview["proposal_id"] in prompt
    assert [m["content"] for m in history] == ["Ajoute le lieu Campus", preview["reply"]]
    # Assist's dialog (no conversation): the person's last one.
    chat.steps.append(says("Rien d'autre."))
    say(client, "merci")
    history, _ = chat.opened[-1]
    assert [m["content"] for m in history][-2:] == ["oui", done["reply"]]


def test_a_gemini_outage_leaves_nothing(tempo: str, tmp_path: Path) -> None:
    chat = ScriptedChat(
        calls(("upsert_place", {**PLACE, "place_id": "gare", "name": "Gare", "latitude": 50.45})),
        LLMUnavailableError("LLM injoignable"),
    )
    reply = say(lia(tempo, tmp_path, chat), "Ajoute la gare")
    assert reply["error"] == "llm_unavailable" and "LLM injoignable" in reply["reply"]
    assert "gare" not in places(tempo)


def test_the_same_key_gives_the_same_reply(tempo: str, tmp_path: Path) -> None:
    chat = ScriptedChat(says("Bonjour."))
    client = lia(tempo, tmp_path, chat)
    first = say(client, "Salut", **{"Idempotency-Key": "k-lia"})
    assert say(client, "Salut", **{"Idempotency-Key": "k-lia"}) == first
    assert len(chat.opened) == 1  # the model is not asked again
    other = client.post(
        "/v1/conversation", json={"text": "Autre"}, headers={"Idempotency-Key": "k-lia"}
    )
    assert other.status_code == 409


def test_tempo_unreachable_is_503(tmp_path: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    client = lia(f"http://127.0.0.1:{port}", tmp_path, ScriptedChat(says("jamais")))
    answer = client.post("/v1/conversation", json={"text": "Salut"})
    assert answer.status_code == 503, answer.text


def test_the_turn_s_own_tools_are_unknown_to_the_model(tempo: str, tmp_path: Path) -> None:
    """The model sees only Tempo's tools for it: ``end_turn`` or ``start_turn`` asked by the
    model are unknown operations, as in Tempo's loop (review of 745934c)."""
    chat = ScriptedChat(
        calls(("end_turn", {"text": "injecté"}), ("start_turn", {"text": "x", "user_id": "u2"})),
        says("Je ne peux pas."),
    )
    reply = say(lia(tempo, tmp_path, chat), "Bonjour")
    assert reply["reply"] == "Je ne peux pas.", reply
    assert [outcome for _, outcome in chat.results[0]] == [
        {"ok": False, "error": "opération inconnue : end_turn"},
        {"ok": False, "error": "opération inconnue : start_turn"},
    ]


def test_a_token_refused_by_tempo_is_503(tempo: str, tmp_path: Path) -> None:
    settings = Settings(
        ha_token=HA,
        servers={"tempo": f"{tempo}/mcp"},
        server_tokens={"tempo": "W" * 34},
        data_dir=tmp_path,
        llm_model="gemini-x",
    )
    app = create_app(settings, gemini=object(), chat=ScriptedChat(says("jamais")))
    client = TestClient(app, headers={"Authorization": f"Bearer {HA}"})
    assert client.post("/v1/conversation", json={"text": "Salut"}).status_code == 503
