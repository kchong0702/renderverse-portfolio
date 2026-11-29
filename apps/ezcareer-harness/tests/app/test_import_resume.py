from base64 import b64decode, b64encode
from functools import partial
from hashlib import sha256

from fastapi.testclient import TestClient
from fpdf import FPDF
from PIL import Image
from pydantic import JsonValue

from src.app.app import create_app
from src.app.container import Container
from src.features.import_document import build_graph
from tests.agents.career_consultant.test_career_consultant import _print
from tests.conftest import ScriptedChatModel
from tests.features.import_document.test_extract import _artifact_service
from tests.features.import_document.test_import_graph import _model, _reply
from tests.pdfs import make_pdf

PDF = make_pdf([(10, 10, "Ada Lovelace"), (10, 20, "Engineer")])


def _client(model: ScriptedChatModel) -> TestClient:
    """The app with import-resume on model, converting and printing through a fake
    artifact-service"""
    container = Container()
    container.import_document.import_resume_executable(
        graph=build_graph(
            container.import_document.agent(model=model),
            _artifact_service(partial(_print, sent=[])),
            checkpointer=container.checkpointer(),
        )
    )
    return TestClient(create_app(container))


def _send(
    client: TestClient, parts: list[dict[str, JsonValue]]
) -> dict[str, JsonValue]:
    """Sends parts to import-resume over A2A and returns the task"""
    response = client.post(
        "/ezcareer/a2a/import-resume",
        headers={"A2A-Version": "1.0"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "SendMessage",
            "params": {
                "message": {"messageId": "m-1", "role": "ROLE_USER", "parts": parts}
            },
        },
    )
    return response.json()["result"]["task"]


def test_an_unreadable_upload_fails_the_task_with_its_reason():
    task = _send(
        _client(_model()),
        [{"data": {"file": b64encode(b"%PDF-1.7 broken").decode()}}],
    )

    assert task["status"]["state"] == "TASK_STATE_FAILED"
    assert (
        task["status"]["message"]["parts"][0]["text"]
        == "the file is not a readable PDF"
    )


def test_a_completed_import_returns_its_result_as_the_artifact():
    model = _model(_reply("Engineer"))

    task = _send(
        _client(model),
        [
            {"text": "Keep my headline"},
            {"data": {"file": b64encode(PDF).decode()}},
        ],
    )

    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    [part] = task["artifacts"][0]["parts"]
    assert sorted(part["data"]) == [
        "document",
        "pdf",
        "pdf_lines",
        "photo",
        "report",
        "suggestion",
    ]
    assert part["data"]["photo"] is None
    assert part["data"]["suggestion"] == {
        "template": "classic",
        "columns": 1,
        "traits": [],
    }
    assert part["data"]["pdf"] == "JVBERg=="
    assert [line["id"] for line in part["data"]["pdf_lines"]] == ["p1.s1", "p1.s2"]
    assert model.requests[0][-1].text == "Keep my headline"


def test_a_photo_on_the_first_page_comes_back_as_base64_and_shows_in_the_draft():
    pdf = FPDF()
    pdf.add_page()
    pdf.image(Image.new("RGB", (90, 90), (120, 140, 160)), 170, 5, 30)
    pdf.set_font("Helvetica", size=11)
    for y, text in ((10, "Ada Lovelace"), (20, "Engineer")):
        pdf.set_xy(10, y)
        pdf.cell(text=text)

    task = _send(
        _client(_model(_reply("Engineer"))),
        [{"data": {"file": b64encode(bytes(pdf.output())).decode()}}],
    )

    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    [part] = task["artifacts"][0]["parts"]
    photo = b64decode(part["data"]["photo"])
    assert photo.startswith(b"\x89PNG")
    file = sha256(photo).hexdigest()
    assert part["data"]["document"]["content"]["blocks"][0] == {
        "kind": "photo",
        "id": "photo",
        "hidden": False,
        "file": file,
    }
    assert part["data"]["document"]["assets"] == {
        file: {"media_type": "image/png", "uri": None}
    }
