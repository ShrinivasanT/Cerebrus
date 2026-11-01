"""The user's own profile: questions about themself, and who is asking in the prompts."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import uuid
from collections.abc import Sequence

import pytest
from _fakes_graph import FakeBrain, ScriptedAnswerer, make_chunk

from agent.answer import GatewayAnswerer
from agent.graph import answer_question, build_graph
from agent.ports import Draft, HistoryTurn, RetrievedChunk, UserProfile
from agent.profile import is_about_self, render_profile
from agent.prompts import SYSTEM_PROMPT

USER = uuid.uuid4()
PROFILE = UserProfile(
    email="shri@gmail.com", name="Shri", roles=["member"], departments=["Engineering"]
)


@pytest.mark.parametrize(
    "question",
    [
        "What is my role?",
        "what's my department",
        "Which department am I in?",
        "what roles do I have",
        "who am I?",
        "hi, what is my team?",
        "my role please",
        "show me my profile",
        "What are my permissions?",
    ],
)
def test_questions_about_yourself(question: str) -> None:
    assert is_about_self(question)


@pytest.mark.parametrize(
    "question",
    [
        "What does my department's policy say about leave?",
        "what is my manager's email",  # someone else's data: not in the profile
        "What is the role of the robot arm?",
        "who am I meeting tomorrow?",
        "What is on the Q3 roadmap?",
        "",
    ],
)
def test_other_questions_are_not_about_yourself(question: str) -> None:
    assert not is_about_self(question)


def test_render_profile() -> None:
    assert render_profile(PROFILE) == (
        "You are Shri (shri@gmail.com).\nRoles: member\nDepartments: Engineering"
    )
    bare = UserProfile(email="x@y.test")
    assert render_profile(bare) == (
        "You are x@y.test.\nRoles: none assigned\nDepartments: none assigned"
    )
    assert bare.sentence() == "The user is x@y.test; roles: none; departments: none."


class ProfileAnswerer:
    """Records the profile sentence the graph hands over."""

    def __init__(self) -> None:
        self.profiles: list[str | None] = []

    async def answer(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        chunks: Sequence[RetrievedChunk],
        user_id: uuid.UUID | None = None,
        profile: str | None = None,
    ) -> Draft:
        self.profiles.append(profile)
        return Draft(text="Answer [1].")


async def test_self_question_is_answered_from_the_profile_without_search_or_llm() -> None:
    brain = FakeBrain([make_chunk()])
    answerer = ScriptedAnswerer("x [1]")
    graph = build_graph(brain, answerer)
    res = await answer_question(
        graph, user_id=USER, question="What is my role?", history=[], profile=PROFILE
    )
    assert res.outcome == "answered"
    assert res.text == render_profile(PROFILE)
    assert res.cited_chunk_ids == []
    assert brain.search_calls == [] and answerer.calls == []


async def test_self_question_without_profile_goes_to_documents() -> None:
    brain = FakeBrain([])
    graph = build_graph(brain, ScriptedAnswerer("x [1]"))
    res = await answer_question(graph, user_id=None, question="What is my role?", history=[])
    assert res.outcome == "not_found"
    assert len(brain.search_calls) == 1


async def test_document_answers_are_told_who_is_asking() -> None:
    answerer = ProfileAnswerer()
    graph = build_graph(FakeBrain([make_chunk()]), answerer)
    await answer_question(
        graph, user_id=USER, question="leave policy?", history=[], profile=PROFILE
    )
    await answer_question(graph, user_id=None, question="leave policy?", history=[])
    assert answerer.profiles == [PROFILE.sentence(), None]


def test_gateway_answerer_puts_the_profile_in_the_system_prompt() -> None:
    answerer = GatewayAnswerer("http://gateway.test", "sk-test")
    with_profile = answerer._payload("q", [], [], USER, PROFILE.sentence())
    without = answerer._payload("q", [], [], USER)
    assert with_profile["messages"][0]["content"] == f"{SYSTEM_PROMPT} {PROFILE.sentence()}"
    assert without["messages"][0]["content"] == SYSTEM_PROMPT
