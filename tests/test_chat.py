"""Grounded policy chat: verification, server-side provider use and exposure."""

from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from vigil.api.main import create_app
from vigil.chat import ChatService
from vigil.config import Settings
from vigil.embeddings import HashEmbedder
from vigil.llm import LLMError
from vigil.llm.fake import FakeLLM
from vigil.rag.retriever import HybridRetriever
from vigil.rag.store import MemoryVectorStore
from vigil.schemas import MAX_CHAT_IMAGE_DATA_URL_CHARS, ChatContext, ChatFinding

CTX = ChatContext(
    frame_ref="site-two-workers.jpg",
    description=(
        "Photo site-two-workers.jpg (1280x853). Findings: Missing head protection (high); "
        "Missing face covering (medium)."
    ),
    findings=[
        ChatFinding(
            hazard="ppe_missing_helmet",
            hazard_label="Missing head protection",
            severity="high",
            summary="Person without head protection",
            required_actions=[
                "Remove the person from the work area until compliant head protection is worn."
            ],
            clause_ids=["HCS-2.2"],
        ),
        ChatFinding(
            hazard="ppe_missing_mask",
            hazard_label="Missing face covering",
            severity="medium",
            summary="Person without a face covering",
            required_actions=[
                "Provide a compliant face covering before the person continues work."
            ],
            clause_ids=["HCS-2.5"],
        ),
    ],
)


class ScriptedChatLLM:
    """Return one canned chat payload and record calls."""

    model = "scripted-chat"

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[str] = []
        self.images: list[str | None] = []
        self.max_tokens: list[int] = []

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        json_schema=None,
        temperature: float = 0.0,
        max_tokens: int = 1200,
        image_data_url: str | None = None,
    ) -> str:
        self.calls.append(prompt)
        self.images.append(image_data_url)
        self.max_tokens.append(max_tokens)
        return json.dumps(self.payload)


class FailingChatLLM:
    model = "failing-chat"

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        json_schema=None,
        temperature: float = 0.0,
        max_tokens: int = 1200,
        image_data_url: str | None = None,
    ):
        raise LLMError("upstream provider unavailable")


def make_chat(settings: Settings, store: MemoryVectorStore, llm=None) -> ChatService:
    embedder = HashEmbedder(dim=settings.embedding_dim)
    retriever = HybridRetriever(store, embedder, retrieve_k=8, final_k=8)
    return ChatService(retriever, llm or FakeLLM(), settings)


def make_client(settings: Settings, store: MemoryVectorStore, llm=None) -> TestClient:
    app = create_app(settings, llm=llm or FakeLLM(), store=store)
    return TestClient(app)


def test_explicit_clause_answer_is_grounded_and_verifiable(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    chat = make_chat(settings, seeded_store)
    reply = chat.answer("What does HCS-2.2 require?")

    assert reply.mode == "local"
    assert reply.grounded is True
    assert [citation.clause_id for citation in reply.citations] == ["HCS-2.2"]
    citation = reply.citations[0]
    assert citation.verified is True
    assert citation.quote_verified is True
    assert citation.applicable is True
    assert citation.title == "Head protection"
    assert citation.document_title == "Meridian Construction — Site Safety Manual"
    assert citation.synthetic is True
    assert "chin strap" in citation.text
    assert "Head protection is mandatory" in reply.answer
    assert "HCS-2.2" in reply.answer


def test_face_covering_question_returns_mask_clause(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    chat = make_chat(settings, seeded_store)
    reply = chat.answer("When is a face covering required?")

    assert reply.grounded is True
    assert [citation.clause_id for citation in reply.citations] == ["HCS-2.5"]
    assert reply.citations[0].quote_verified is True
    assert "HCS-2.5" in reply.answer


def test_photo_context_overview_cites_every_finding(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    chat = make_chat(settings, seeded_store)
    reply = chat.answer("What should I do first?", context=CTX)

    assert reply.grounded is True
    assert [citation.clause_id for citation in reply.citations] == ["HCS-2.2", "HCS-2.5"]
    assert "Missing head protection" in reply.answer
    assert "2 findings" in reply.answer
    assert all(
        citation.verified and citation.quote_verified and citation.applicable
        for citation in reply.citations
    )


def test_photo_context_targeted_question_uses_finding(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    chat = make_chat(settings, seeded_store)
    reply = chat.answer("What about the mask?", context=CTX)

    assert reply.grounded is True
    assert [citation.clause_id for citation in reply.citations] == ["HCS-2.5"]
    assert "Missing face covering" in reply.answer
    assert "HCS-2.5" in reply.answer


def test_generic_clauses_question_with_photo_context_is_overview(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    chat = make_chat(settings, seeded_store)
    reply = chat.answer("Which clauses apply?", context=CTX)

    assert reply.grounded is True
    assert {citation.clause_id for citation in reply.citations} == {"HCS-2.2", "HCS-2.5"}


def test_local_photo_question_overview(settings: Settings, seeded_store: MemoryVectorStore) -> None:
    chat = make_chat(settings, seeded_store)
    reply = chat.answer("What is happening in this photo?", context=CTX)

    assert reply.mode == "local"
    assert reply.grounded is True
    assert {citation.clause_id for citation in reply.citations} == {"HCS-2.2", "HCS-2.5"}
    assert "Missing head protection" in reply.answer


def test_local_photo_question_uses_description_without_findings(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    chat = make_chat(settings, seeded_store)
    context = ChatContext(
        frame_ref="walkway.jpg",
        description="Photo walkway.jpg (800x600). 2 detections: 2 person.",
    )
    reply = chat.answer("What is in this photo?", context=context)

    assert reply.mode == "local"
    assert reply.citations == []
    assert "2 detections: 2 person" in reply.answer


def test_unknown_clause_is_refused_without_inventing_text(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    chat = make_chat(settings, seeded_store)
    reply = chat.answer("Explain HCS-9.9")

    assert reply.grounded is False
    assert reply.citations == []
    assert "HCS-9.9" in reply.answer
    assert "couldn't find" in reply.answer.lower()


def test_unmatched_question_returns_no_citation(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    chat = make_chat(settings, seeded_store)
    reply = chat.answer("zxqvbnm plmokn")

    assert reply.grounded is False
    assert reply.citations == []
    # Off-topic gibberish hits the topic guardrail before any model spend.
    assert "only help with site-safety policy" in reply.answer.lower()


def test_model_answer_is_accepted_when_clause_ids_are_valid(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    llm = ScriptedChatLLM(
        {
            "answer": "HCS-2.2 requires head protection with the chin strap fastened.",
            "clause_ids": ["HCS-2.2"],
            "follow_up_questions": ["What about hi-vis clothing?"],
        }
    )
    chat = make_chat(settings, seeded_store, llm=llm)
    reply = chat.answer("What does HCS-2.2 require?", context=CTX)

    assert reply.mode == "model"
    assert reply.model == "scripted-chat"
    assert reply.grounded is True
    assert [citation.clause_id for citation in reply.citations] == ["HCS-2.2"]
    assert reply.follow_up_questions == ["What about hi-vis clothing?"]
    assert len(llm.calls) == 1
    assert "POLICY EXCERPTS" in llm.calls[0]
    assert "site-two-workers.jpg" in llm.calls[0]
    assert "HCS-2.2" in llm.calls[0]


def test_photo_question_forwards_image_and_accepts_uncited_answer(
    settings: Settings, seeded_store: MemoryVectorStore, jpeg_bytes: bytes
) -> None:
    image_url = "data:image/jpeg;base64," + base64.b64encode(jpeg_bytes).decode()
    llm = ScriptedChatLLM(
        {
            "answer": "Two workers are on a ladder indoors; one is steadying it.",
            "clause_ids": [],
            "follow_up_questions": ["Which clauses apply to this photo?"],
        }
    )
    tuned = settings.model_copy(update={"chat_max_tokens": 5000})
    chat = make_chat(tuned, seeded_store, llm=llm)
    context = CTX.model_copy(update={"image_data_url": image_url})
    reply = chat.answer("What is happening in this photo?", context=context)

    assert reply.mode == "model"
    assert reply.grounded is False
    assert reply.citations == []
    assert "ladder" in reply.answer
    assert llm.images == [image_url]
    assert llm.max_tokens == [5000]
    assert "attached_image: yes" in llm.calls[0]
    assert "What is happening in this photo?" in llm.calls[0]


def test_chat_context_rejects_invalid_or_oversized_image() -> None:
    with pytest.raises(ValidationError):
        ChatContext(image_data_url="data:text/html;base64,PGh0bWw+")
    with pytest.raises(ValidationError):
        ChatContext(image_data_url="data:image/jpeg;base64,not-base64!!")
    with pytest.raises(ValidationError):
        ChatContext(image_data_url="data:image/jpeg;base64," + "A" * MAX_CHAT_IMAGE_DATA_URL_CHARS)


def test_model_invented_clause_falls_back_to_verified_local_answer(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    llm = ScriptedChatLLM(
        {
            "answer": "HCS-9.9 requires everyone to wear a golden helmet.",
            "clause_ids": ["HCS-9.9"],
            "follow_up_questions": [],
        }
    )
    chat = make_chat(settings, seeded_store, llm=llm)
    reply = chat.answer("What does HCS-2.2 require?")

    assert reply.mode == "local"
    assert "HCS-9.9" not in reply.answer
    assert reply.grounded is True
    assert [citation.clause_id for citation in reply.citations] == ["HCS-2.2"]
    assert "did not pass citation verification" in reply.notice


def test_model_answer_mentioning_unsupported_clause_is_rejected(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    llm = ScriptedChatLLM(
        {
            "answer": "See HCS-9.9 for the requirement.",
            "clause_ids": ["HCS-2.2"],
            "follow_up_questions": [],
        }
    )
    chat = make_chat(settings, seeded_store, llm=llm)
    reply = chat.answer("What does HCS-2.2 require?")

    assert reply.mode == "local"
    assert "HCS-9.9" not in reply.answer
    assert "did not pass citation verification" in reply.notice
    assert [citation.clause_id for citation in reply.citations] == ["HCS-2.2"]


def test_provider_error_falls_back_to_local_policy_answer(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    chat = make_chat(settings, seeded_store, llm=FailingChatLLM())
    reply = chat.answer("What does HCS-2.2 require?")

    assert reply.mode == "local"
    assert reply.grounded is True
    assert [citation.clause_id for citation in reply.citations] == ["HCS-2.2"]
    assert "provider was unavailable" in reply.notice


def test_chat_endpoint_returns_grounded_reply(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    with make_client(settings, seeded_store) as client:
        response = client.post(
            "/chat",
            json={
                "message": "What does HCS-2.2 require?",
                "history": [
                    {"role": "user", "content": "What is this photo about?"},
                    {"role": "assistant", "content": "The photo shows a site walkway."},
                ],
                "context": CTX.model_dump(),
            },
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "local"
    assert body["grounded"] is True
    assert body["model"] == "local-policy-responder"
    assert body["citations"][0]["clause_id"] == "HCS-2.2"
    assert body["citations"][0]["verified"] is True
    assert body["citations"][0]["quote_verified"] is True
    assert body["citations"][0]["text"]
    assert body["follow_up_questions"]


def test_chat_requires_sign_in_when_admin_auth_is_configured(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    secured = settings.model_copy(update={"api_key": SecretStr("admin-token")})
    with make_client(secured, seeded_store) as client:
        status = client.get("/auth/status").json()
        assert status["required"] is True
        assert status["authenticated"] is False

        # Visitors must sign in before using chat.
        anon = client.post(
            "/chat",
            json={"message": "When is a face covering required?"},
        )
        assert anon.status_code == 401

        response = client.post(
            "/chat",
            json={"message": "When is a face covering required?"},
            headers={"Authorization": "Bearer admin-token"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["citations"][0]["clause_id"] == "HCS-2.5"


def test_anonymous_chat_opt_in_restores_visitor_chat(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    secured = settings.model_copy(
        update={"api_key": SecretStr("admin-token"), "allow_anonymous_chat": True}
    )
    with make_client(secured, seeded_store) as client:
        response = client.post(
            "/chat",
            json={"message": "When is a face covering required?"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["citations"][0]["clause_id"] == "HCS-2.5"


def test_visitor_chat_skips_model_when_configured(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    secured = settings.model_copy(
        update={
            "admin_password": SecretStr("correct horse"),
            "session_secret": SecretStr("test-session-secret"),
            "chat_visitor_model": False,
        }
    )
    llm = ScriptedChatLLM(
        {
            "answer": "HCS-2.2 requires head protection.",
            "clause_ids": ["HCS-2.2"],
            "follow_up_questions": [],
        }
    )
    with make_client(secured, seeded_store, llm=llm) as client:
        visitor = client.post("/chat", json={"message": "What does HCS-2.2 require?"})
        assert visitor.status_code == 401
        assert llm.calls == []

        login = client.post("/auth/login", json={"password": "correct horse"})
        assert login.status_code == 200
        admin = client.post("/chat", json={"message": "What does HCS-2.2 require?"})
        assert admin.status_code == 200, admin.text
        assert admin.json()["mode"] == "model"
        assert len(llm.calls) == 1


def test_chat_rate_limit_returns_retry_after(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    limited = settings.model_copy(update={"chat_rate_limit": 1, "chat_rate_window_seconds": 60})
    with make_client(limited, seeded_store) as client:
        first = client.post("/chat", json={"message": "What does HCS-2.2 require?"})
        assert first.status_code == 200
        blocked = client.post("/chat", json={"message": "What does HCS-2.5 require?"})
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1


def test_chat_validation_rejects_empty_and_oversized_payloads(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    with make_client(settings, seeded_store) as client:
        assert client.post("/chat", json={"message": "   "}).status_code == 422
        assert client.post("/chat", json={"message": "x" * 1001}).status_code == 422
        too_much_history = [{"role": "user", "content": "hello"} for _ in range(9)]
        assert (
            client.post(
                "/chat", json={"message": "What does HCS-2.2 require?", "history": too_much_history}
            ).status_code
            == 422
        )


def test_chat_endpoint_rejects_invalid_image_payload(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    with make_client(settings, seeded_store) as client:
        response = client.post(
            "/chat",
            json={
                "message": "What is happening in this photo?",
                "context": {"image_data_url": "data:text/html;base64,PGh0bWw+"},
            },
        )
    assert response.status_code == 422


def test_chat_response_does_not_echo_uploaded_image(
    settings: Settings, seeded_store: MemoryVectorStore, jpeg_bytes: bytes
) -> None:
    image_url = "data:image/jpeg;base64," + base64.b64encode(jpeg_bytes).decode()
    llm = ScriptedChatLLM(
        {
            "answer": "Two workers are on a ladder indoors.",
            "clause_ids": [],
            "follow_up_questions": [],
        }
    )
    with make_client(settings, seeded_store, llm=llm) as client:
        response = client.post(
            "/chat",
            json={
                "message": "What is happening in this photo?",
                "context": {**CTX.model_dump(), "image_data_url": image_url},
            },
        )
    assert response.status_code == 200, response.text
    assert image_url not in response.text
    assert "image_data_url" not in response.text
    assert llm.images == [image_url]


def test_chat_never_exposes_server_secrets(
    settings: Settings, seeded_store: MemoryVectorStore
) -> None:
    provider_key = "sk-provider-secret-12345"
    admin_token = "admin-token-secret-67890"
    secured = settings.model_copy(
        update={
            "api_key": SecretStr(admin_token),
            "openai_api_key": SecretStr(provider_key),
            "llm_backend": "fake",
        }
    )
    with make_client(secured, seeded_store) as client:
        chat = client.post(
            "/chat",
            json={"message": "What does HCS-2.2 require?"},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert chat.status_code == 200
        bodies = [
            chat.text,
            client.get("/health").text,
            client.get("/app/").text,
            client.get("/app/app.js").text,
            client.get("/openapi.json").text,
        ]
    for body in bodies:
        assert provider_key not in body
        assert admin_token not in body
    assert set(chat.json()) <= {
        "answer",
        "citations",
        "follow_up_questions",
        "grounded",
        "mode",
        "model",
        "notice",
    }
