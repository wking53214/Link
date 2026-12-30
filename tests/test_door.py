"""The front door for non-Triad sources."""

from __future__ import annotations

import pytest
from ccc import Actor, CCCSystem, EpistemicStatus

from link.door import SourceItem, UnrecordedOutput, admit_items, record_items

KEY = b"k" * 32
A = SourceItem("a1", "the config exposes a secret")
B = SourceItem("a2", "the loop is unbounded")
W = SourceItem("a3", "naming is inconsistent", surfaced=False, reason="below the severity bar")


def test_surfaced_items_are_admitted_in_order_and_withheld_ones_are_recorded_but_not_offered():
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    assert admit_items("scanner", [A, W, B], system, attestation_key=KEY) == [A, B]
    assert len(system.store.artifacts) == 3
    withheld = next(a for a in system.store.artifacts.values() if a.metadata["candidate_id"] == "a3")
    assert withheld.metadata["surfacing_reason"] == "below the severity bar"


def test_records_are_machine_originated_under_the_sources_own_identity():
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admit_items("scanner", [A], system, attestation_key=KEY)
    (artifact,) = system.store.artifacts.values()
    assert artifact.origin == Actor.model("scanner")
    assert artifact.epistemic_status is EpistemicStatus.UNKNOWN


def test_running_again_records_nothing_twice():
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admit_items("scanner", [A, B], system, attestation_key=KEY)
    admit_items("scanner", [A, B], system, attestation_key=KEY)
    assert len(system.store.artifacts) == 2


def test_an_erased_item_is_refused_and_stays_refused():
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admit_items("scanner", [A], system, attestation_key=KEY)
    (artifact,) = system.store.artifacts.values()
    system.erase(artifact.artifact_id, actor=Actor.human(), reason="withdrawn", authorization_basis="test")
    for _ in range(2):
        with pytest.raises(UnrecordedOutput) as info:
            admit_items("scanner", [A], system, attestation_key=KEY)
        assert info.value.status == "erased"
    assert len(system.store.artifacts) == 1


def test_the_same_erased_text_under_a_new_id_is_refused_too():
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admit_items("scanner", [A], system, attestation_key=KEY)
    (artifact,) = system.store.artifacts.values()
    system.erase(artifact.artifact_id, actor=Actor.human(), reason="withdrawn", authorization_basis="test")
    with pytest.raises(UnrecordedOutput):
        admit_items("scanner", [SourceItem("new-id", A.text)], system, attestation_key=KEY)


def test_one_source_cannot_use_anothers_records():
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admit_items("scanner", [A], system, attestation_key=KEY)
    other = admit_items("linter", [A], system, attestation_key=KEY)
    assert other == [A]
    assert len(system.store.artifacts) == 2
    assert {a.origin.actor_id for a in system.store.artifacts.values()} == {"scanner", "linter"}


def test_triad_identity_cannot_be_borrowed():
    with pytest.raises(ValueError, match="Triad"):
        admit_items("triad42", [A], CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True), attestation_key=KEY)
    with pytest.raises(ValueError):
        record_items("triad42", [A], CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True), attestation_key=KEY)


def test_a_record_written_by_someone_else_in_the_sources_name_is_not_admitted_with_a_key():
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    system.ingest(A.text, actor=Actor.model("scanner"), epistemic_status=EpistemicStatus.UNKNOWN,
                  topics=("scanner",), reason="forged",
                  metadata={"source": "scanner", "candidate_id": "a1"})
    with pytest.raises(UnrecordedOutput) as info:
        admit_items("scanner", [A], system, attestation_key=KEY)
    assert info.value.status == "unattested"


def test_with_a_key_the_door_stamps_and_admits():
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    assert admit_items("scanner", [A, B], system, attestation_key=KEY) == [A, B]


def test_bad_input_is_refused():
    with pytest.raises(TypeError):
        admit_items("scanner", [A], object(), attestation_key=KEY)
    with pytest.raises(ValueError):
        admit_items("", [A], CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True), attestation_key=KEY)
    with pytest.raises(ValueError):
        SourceItem("x", "withheld without a reason", surfaced=False)


def test_the_decision_is_cnss_and_names_the_source():
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admit_items("scanner", [A], system, attestation_key=KEY)
    (artifact,) = system.store.artifacts.values()
    system.erase(artifact.artifact_id, actor=Actor.human(), reason="withdrawn", authorization_basis="test")
    with pytest.raises(UnrecordedOutput) as info:
        admit_items("scanner", [A], system, attestation_key=KEY)
    cause = info.value.__cause__
    assert cause.result.subject == "scanner:a1"
    assert cause.result.outcome.value == "terminal_breach"


def test_a_resubmission_guard_can_be_supplied():
    from cns_composition.resubmission import ResubmissionGuard

    assert admit_items("scanner", [A, B], CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True), guard=ResubmissionGuard(), attestation_key=KEY) == [A, B]


def test_an_item_ccc_refuses_as_removed_text_is_refused_at_the_door_and_not_recorded(monkeypatch):
    """A stand-in for CCC's refusal, so this holds under the pinned CCC, which does not have it yet."""
    import ccc.errors

    class Refused(Exception):
        pass

    monkeypatch.setattr(ccc.errors, "ErasedContentRefused", Refused, raising=False)
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)

    def refusing(text, **kwargs):
        raise Refused()

    monkeypatch.setattr(system, "ingest", refusing)
    with pytest.warns(UserWarning, match="a1"), pytest.raises(UnrecordedOutput) as info:
        admit_items("scanner", [A], system, attestation_key=KEY)

    assert info.value.status == "absent"
    assert not system.store.artifacts


@pytest.mark.parametrize("text", [A.text, A.text + " ", A.text.upper()])
def test_erased_text_does_not_come_back_through_the_door(text):
    """Against the pinned CCC itself, not a stand-in: no live copy is left after the refusal."""
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admit_items("scanner", [A], system, attestation_key=KEY)
    (artifact,) = system.store.artifacts.values()
    system.erase(artifact.artifact_id, actor=Actor.human(), reason="withdrawn", authorization_basis="test")

    with pytest.warns(UserWarning, match="new-id"), pytest.raises(UnrecordedOutput):
        admit_items("scanner", [SourceItem("new-id", text)], system, attestation_key=KEY)

    assert [a.content for a in system.store.artifacts.values() if a.content is not None] == []
