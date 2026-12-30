"""admit_session: CCC decides what is held, CNS decides what is admitted.

These tests run against the real CCC and Triad-42 packages, with the real
CNS admission door. Nothing is stubbed except where a test counts calls.
"""

from __future__ import annotations

import inspect

import pytest
from ccc import Actor, CCCSystem
from cns.gate import GateOutcome
from cns_composition.ccc_admission import GATE_NAME as CCC_GATE
from cns_composition.ccc_admission import UnrecordedTriadOutput, text_digest
from triad42 import Label, LabeledItem, Session, Severity
from triad42.retrieval import SurfacingStatus

from link import admission
from link.admission import admit_session
from link.door import SourceItem, admit_items, record_items
from link.recurrence import record_recurrence
from link.revocation import admit_session_with_receipts, revoked, use_admitted


def _session(*texts: str) -> Session:
    """A session whose one harvested pass surfaces each text as a finding."""
    session = Session()
    rp = session.start_pass(LabeledItem("The plan as written.", Label.ASSUMPTION))
    ids = {rp.add_finding(text, Severity.HIGH, scope="plan").finding_id for text in texts}
    session.harvest(rp, surfaced_ids=ids)
    return session


def test_candidates_are_recorded_and_admitted_in_session_order():
    session = _session("first finding", "second finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)

    admitted = admit_session(session, system, attestation_key=KEY)

    expected = [c.candidate_id for c in session.candidates.all()]
    assert [a.candidate_id for a in admitted] == expected
    assert [a.text for a in admitted] == ["first finding", "second finding"]
    assert len(system.store.artifacts) == 2


def test_running_again_admits_without_recording_twice():
    session = _session("only finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admit_session(session, system, attestation_key=KEY)

    admitted = admit_session(session, system, attestation_key=KEY)

    assert len(admitted) == 1
    assert len(system.store.artifacts) == 1


def test_held_candidates_are_not_recorded_again(monkeypatch):
    session = _session("finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admit_session(session, system, attestation_key=KEY)
    calls = []
    real_hand_off = admission.hand_off

    def counting_hand_off(sess, target, **kw):
        calls.append(sess)
        return real_hand_off(sess, target, **kw)

    monkeypatch.setattr(admission, "hand_off", counting_hand_off)

    admit_session(session, system, attestation_key=KEY)

    assert len(calls) == 1
    assert len(system.store.artifacts) == 1


def test_an_unharvested_pass_is_refused_even_when_every_candidate_is_held():
    session = _session("finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admit_session(session, system, attestation_key=KEY)
    session.start_pass(LabeledItem("Started, never harvested.", Label.ASSUMPTION))

    with pytest.raises(ValueError, match="never harvested"):
        admit_session(session, system, attestation_key=KEY)

    assert len(system.store.artifacts) == 1


def test_an_erased_candidate_is_refused_and_not_brought_back():
    session = _session("withdrawn finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admitted = admit_session(session, system, attestation_key=KEY)
    artifact_id = session.handed_off[admitted[0].candidate_id]
    system.erase(
        artifact_id,
        actor=Actor.human(),
        reason="withdrawn by the reviewer",
        authorization_basis="test",
    )

    with pytest.raises(UnrecordedTriadOutput) as info:
        admit_session(session, system, attestation_key=KEY)

    assert info.value.result.gate == CCC_GATE
    assert info.value.result.outcome is GateOutcome.TERMINAL_BREACH
    assert len(system.store.artifacts) == 1


def test_an_unharvested_pass_blocks_the_handoff_for_new_candidates():
    session = _session("finding")
    session.start_pass(LabeledItem("Started, never harvested.", Label.ASSUMPTION))
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)

    with pytest.raises(ValueError, match="never harvested"):
        admit_session(session, system, attestation_key=KEY)

    assert len(system.store.artifacts) == 0


def test_a_target_that_is_not_a_real_ccc_system_is_refused():
    session = _session("finding")

    with pytest.raises(TypeError, match="ccc.CCCSystem"):
        admit_session(session, object(), attestation_key=KEY)


def _session_with_hidden(shown: str, hidden: str) -> Session:
    """A harvested pass in which `shown` surfaces and `hidden` is detected but not shown to the reviewer."""
    session = Session()
    rp = session.start_pass(LabeledItem("The plan as written.", Label.ASSUMPTION))
    shown_id = rp.add_finding(shown, Severity.HIGH, scope="plan").finding_id
    rp.add_finding(hidden, Severity.HIGH, scope="plan")
    session.harvest(rp, surfaced_ids={shown_id})
    return session


def test_the_fixture_really_contains_a_hidden_candidate():
    session = _session_with_hidden("shown finding", "hidden finding")
    status = {c.text: c.status for c in session.candidates.all()}
    assert status == {"shown finding": SurfacingStatus.SURFACED, "hidden finding": SurfacingStatus.NOT_SURFACED}


def test_a_candidate_the_reviewer_was_not_shown_is_not_admitted():
    """Triad records a hidden candidate, with its reason, so that not showing it is never silent. That record
    is an audit trail of what was withheld, not output to use. Admitting it would put into CNS something the
    review never presented."""
    session = _session_with_hidden("shown finding", "hidden finding")

    admitted = admit_session(session, CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True), attestation_key=KEY)

    assert [a.text for a in admitted] == ["shown finding"]


def test_a_hidden_candidate_is_still_recorded_in_ccc_for_the_audit_trail():
    session = _session_with_hidden("shown finding", "hidden finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)

    admit_session(session, system, attestation_key=KEY)

    assert len(system.store.artifacts) == 2


def test_a_session_with_nothing_surfaced_admits_nothing_and_does_not_fail():
    session = Session()
    rp = session.start_pass(LabeledItem("The plan as written.", Label.ASSUMPTION))
    rp.add_finding("hidden one", Severity.HIGH, scope="plan")
    rp.add_finding("hidden two", Severity.HIGH, scope="plan")
    session.harvest(rp, surfaced_ids=set())

    assert admit_session(session, CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True), attestation_key=KEY) == []


def test_admitted_candidates_keep_session_order_around_a_hidden_one():
    session = Session()
    rp = session.start_pass(LabeledItem("The plan as written.", Label.ASSUMPTION))
    first = rp.add_finding("first", Severity.HIGH, scope="plan").finding_id
    rp.add_finding("hidden between", Severity.HIGH, scope="plan")
    third = rp.add_finding("third", Severity.HIGH, scope="plan").finding_id
    session.harvest(rp, surfaced_ids={first, third})

    assert [a.text for a in admit_session(session, CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True), attestation_key=KEY)] == ["first", "third"]


def test_a_status_that_is_not_exactly_surfaced_is_never_admitted():
    """Only SURFACED is permission. A status Triad adds later, which this code has not seen, is not."""
    from enum import Enum

    class FutureStatus(Enum):
        SOMETHING_NEW = "SOMETHING_NEW"

    session = _session("finding")
    for candidate in session.candidates.all():
        candidate.status = FutureStatus.SOMETHING_NEW

    assert admit_session(session, CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True), attestation_key=KEY) == []


# ------------------------------------------------------------ a key: only the handoff's own records count

KEY = b"k" * 32


def _plant_forgery(system: CCCSystem, session: Session, *, in_this_session: bool = False) -> None:
    """A record written in the Triad's name, for a candidate the session really has, by anything but the handoff."""
    (candidate,) = session.candidates.all()
    metadata = {"source": "triad42", "candidate_id": candidate.candidate_id}
    if in_this_session:
        metadata["session_id"] = session.session_id
    system.ingest(candidate.text, actor=Actor.model("triad42"), metadata=metadata)


def test_with_a_key_the_handoff_stamps_and_the_session_is_admitted():
    session = _session("only finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)

    admitted = admit_session(session, system, attestation_key=KEY)

    assert [a.text for a in admitted] == ["only finding"]
    (artifact,) = system.store.artifacts.values()
    assert isinstance(artifact.metadata.get("attestation"), str)


def test_with_a_key_running_again_admits_without_recording_twice():
    session = _session("only finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admit_session(session, system, attestation_key=KEY)

    assert len(admit_session(session, system, attestation_key=KEY)) == 1
    assert len(system.store.artifacts) == 1


def test_with_a_key_a_forged_record_beside_the_session_never_counts_the_handoffs_own_stamped_one_does():
    session = _session("only finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    _plant_forgery(system, session)

    assert [a.text for a in admit_session(session, system, attestation_key=KEY)] == ["only finding"]
    stamped = [a for a in system.store.artifacts.values() if "attestation" in a.metadata]
    assert len(system.store.artifacts) == 2 and len(stamped) == 1


def test_with_a_key_a_forged_record_claiming_this_session_is_refused_and_nothing_is_recorded():
    session = _session("only finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    _plant_forgery(system, session, in_this_session=True)

    with pytest.raises(ValueError, match="no valid attestation"):
        admit_session(session, system, attestation_key=KEY)
    assert len(system.store.artifacts) == 1  # only the forgery: nothing was recorded or admitted on top of it


def test_with_a_key_a_session_handed_off_earlier_without_one_is_refused():
    session = _session("only finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admission.hand_off(session, system)

    with pytest.raises(ValueError, match="no valid attestation"):
        admit_session(session, system, attestation_key=KEY)


def test_a_forgery_with_no_handoff_beside_it_does_not_make_an_item_held():
    """CCC's lookup, given the key, does not count the planted record: this is what the key is for."""
    session = _session("only finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    _plant_forgery(system, session)
    (candidate,) = session.candidates.all()
    digest = text_digest(candidate.text)

    assert admission.MachineRecords(system).status("triad42", candidate.candidate_id, digest) == "held"
    assert admission.MachineRecords(system, attestation_key=KEY).status(
        "triad42", candidate.candidate_id, digest) != "held"


@pytest.mark.parametrize("bad", [None, b"", b"k" * 15, "k" * 32, 32])
def test_without_a_usable_key_every_way_in_is_refused_and_nothing_is_recorded(bad):
    session = _session("only finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    item = SourceItem("a1", "the config exposes a secret")
    for call in (lambda: admit_session(session, system, attestation_key=bad),
                 lambda: admit_session_with_receipts(session, system, attestation_key=bad),
                 lambda: use_admitted(object(), system, attestation_key=bad),
                 lambda: revoked([], system, attestation_key=bad),
                 lambda: record_recurrence(session, system, attestation_key=bad),
                 lambda: admit_items("scanner", [item], system, attestation_key=bad),
                 lambda: record_items("scanner", [item], system, attestation_key=bad)):
        with pytest.raises(ValueError, match="attestation_key"):
            call()
    assert not system.store.artifacts


@pytest.mark.parametrize("way_in", [admit_session, admit_session_with_receipts, use_admitted, revoked, record_recurrence,
                                    admit_items, record_items])
def test_leaving_the_key_out_is_an_error_and_not_a_default(way_in):
    key = inspect.signature(way_in).parameters["attestation_key"]
    assert key.kind is key.KEYWORD_ONLY and key.default is key.empty


def test_erased_text_from_a_new_session_under_a_new_id_is_refused_too():
    """CCC-002: erasure follows the text, so a later review that produces the same words cannot bring them back."""
    first = _session("withdrawn finding")
    system = CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True)
    admitted = admit_session(first, system, attestation_key=KEY)
    system.erase(first.handed_off[admitted[0].candidate_id], actor=Actor.human(),
                 reason="withdrawn by the reviewer", authorization_basis="test")

    second = _session("withdrawn finding")
    assert [c.candidate_id for c in second.candidates.all()] != [c.candidate_id for c in first.candidates.all()]
    with pytest.raises(UnrecordedTriadOutput) as info:
        admit_session(second, system, attestation_key=KEY)

    assert info.value.result.outcome is GateOutcome.TERMINAL_BREACH
    assert "erased" in info.value.result.reason


def test_with_a_key_cnss_door_checks_the_stamp_itself_and_a_lookup_that_only_says_held_is_refused(monkeypatch):
    """The key reaches CNS's door as well as CCC's lookup: a lookup that answers held but shows no stamp is refused."""

    class SaysHeld:
        def __init__(self, system, attestation_key=None):
            pass

        def status(self, source, candidate_id, text_digest):
            return "held"

        def stamps(self, source, candidate_id, text_digest):
            return ()

    monkeypatch.setattr(admission, "MachineRecords", SaysHeld)
    with pytest.raises(UnrecordedTriadOutput) as refused:
        admit_session(_session("only finding"), CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True), attestation_key=KEY)
    assert "stamp" in refused.value.result.reason


def test_with_a_key_the_real_lookup_still_admits_through_cnss_stamp_check():
    session = _session("only finding")
    assert [a.text for a in admit_session(session, CCCSystem(allow_unguarded_writes=True, allow_unverified_humans=True), attestation_key=KEY)] == ["only finding"]


def test_a_session_is_admitted_on_a_ccc_built_with_a_real_permission_and_verifier():
    """Not only on a CCC that opted out: with a write permission that allows only `ingest` and a human verifier that
    allows nothing, the handoff records the candidates and they are admitted, and CCC still refuses any other write."""
    from ccc.errors import WritePermissionRefused

    asked = []

    def write_permission(request) -> bool:
        asked.append(request.operation)
        return request.operation == "ingest"

    system = CCCSystem(write_permission=write_permission, human_verifier=lambda request: False)
    session = _session("first finding", "second finding")

    admitted = admit_session(session, system, attestation_key=KEY)

    assert len(admitted) == 2
    assert set(asked) == {"ingest"}
    with pytest.raises(WritePermissionRefused):
        system.record("a write nobody permitted", actor=Actor.model("someone"))
