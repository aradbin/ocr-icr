from collections import deque
from itertools import pairwise

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ocricr.core.schemas.lifecycle import (
    DOCUMENT_INITIAL,
    DOCUMENT_TRANSITIONS,
    FIELD_INITIAL,
    FIELD_TRANSITIONS,
    DocumentState,
    FieldState,
    InvalidTransitionError,
    check_document_transition,
    check_field_transition,
)


def test_every_state_has_a_transition_entry() -> None:
    assert set(DOCUMENT_TRANSITIONS) == set(DocumentState)
    assert set(FIELD_TRANSITIONS) == set(FieldState)


@pytest.mark.parametrize("old", [None, *DocumentState])
@pytest.mark.parametrize("new", list(DocumentState))
def test_document_transitions_match_table(old: DocumentState | None, new: DocumentState) -> None:
    allowed = DOCUMENT_INITIAL if old is None else DOCUMENT_TRANSITIONS[old]
    if new in allowed:
        check_document_transition(old, new)
    else:
        with pytest.raises(InvalidTransitionError):
            check_document_transition(old, new)


@pytest.mark.parametrize("old", [None, *FieldState])
@pytest.mark.parametrize("new", list(FieldState))
def test_field_transitions_match_table(old: FieldState | None, new: FieldState) -> None:
    allowed = FIELD_INITIAL if old is None else FIELD_TRANSITIONS[old]
    if new in allowed:
        check_field_transition(old, new)
    else:
        with pytest.raises(InvalidTransitionError):
            check_field_transition(old, new)


def _reachable[S](initial: frozenset[S], table: dict[S, frozenset[S]]) -> set[S]:
    seen, todo = set(initial), deque(initial)
    while todo:
        for nxt in table[todo.popleft()]:
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return seen


def test_every_state_is_reachable() -> None:
    assert _reachable(DOCUMENT_INITIAL, dict(DOCUMENT_TRANSITIONS)) == set(DocumentState)
    assert _reachable(FIELD_INITIAL, dict(FIELD_TRANSITIONS)) == set(FieldState)


def test_terminal_states() -> None:
    terminal = {s for s, nxt in DOCUMENT_TRANSITIONS.items() if not nxt}
    assert terminal == {DocumentState.EXPORTED, DocumentState.REJECTED}
    assert {s for s, nxt in FIELD_TRANSITIONS.items() if not nxt} == {FieldState.FINAL}


def test_straight_through_processing_path_exists() -> None:
    path = [
        None,
        DocumentState.RECEIVED,
        DocumentState.PREPROCESSED,
        DocumentState.CLASSIFIED,
        DocumentState.EXTRACTED,
        DocumentState.VERIFIED,
        DocumentState.EXPORTED,
    ]
    for old, new in pairwise(path):
        assert new is not None
        check_document_transition(old, new)


@given(st.lists(st.integers(min_value=0, max_value=10), max_size=30))
def test_random_document_walks_stay_valid(choices: list[int]) -> None:
    """Any path through the table is accepted step by step; terminal states end the walk."""
    state = DocumentState.RECEIVED
    check_document_transition(None, state)
    for choice in choices:
        options = sorted(DOCUMENT_TRANSITIONS[state])
        if not options:
            assert state in {DocumentState.EXPORTED, DocumentState.REJECTED}
            return
        nxt = options[choice % len(options)]
        check_document_transition(state, nxt)
        state = nxt
