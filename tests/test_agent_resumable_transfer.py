"""Disk-backed host transfer receiver tests, including 5 GB checkpoint invariants."""
import hashlib
import json
from pathlib import Path

import pytest

from agent.resumable_transfer import EndpointFileReceiver, EndpointTransferError, MIN_CHUNK


TRANSFER_ID = "12345678-1234-5678-1234-567812345678"


def make_receiver(destination: Path, payload: bytes) -> EndpointFileReceiver:
    return EndpointFileReceiver(
        destination, TRANSFER_ID, len(payload), hashlib.sha256(payload).hexdigest(),
        MIN_CHUNK, "none",
    )


def test_large_file_receiver_resumes_from_compact_checkpoint_and_finalizes(tmp_path):
    payload = b"A" * (MIN_CHUNK * 2 + 17)
    destination = tmp_path / "large.bin"
    receiver = make_receiver(destination, payload)

    assert receiver.append(0, payload[:MIN_CHUNK]) == MIN_CHUNK
    state = json.loads(receiver.state.read_text(encoding="utf-8"))
    assert state["next_offset"] == MIN_CHUNK
    assert "acknowledged" not in state

    # Restart the receiver to prove that the durable checkpoint is sufficient.
    receiver = make_receiver(destination, payload)
    assert receiver.next_offset == MIN_CHUNK
    assert receiver.append(MIN_CHUNK, payload[MIN_CHUNK:MIN_CHUNK * 2]) == MIN_CHUNK * 2

    # Final partial chunk is accepted and the completed file is atomically verified.
    receiver = make_receiver(destination, payload)
    assert receiver.next_offset == MIN_CHUNK * 2
    assert receiver.append(MIN_CHUNK * 2, payload[MIN_CHUNK * 2:]) == len(payload)
    assert receiver.finalize() == destination
    assert destination.read_bytes() == payload
    assert not receiver.state.exists()


def test_receiver_accepts_only_identical_retransmission_of_last_chunk(tmp_path):
    payload = b"B" * (MIN_CHUNK * 2)
    receiver = make_receiver(tmp_path / "duplicate.bin", payload)
    chunk = payload[:MIN_CHUNK]
    last_chunk = payload[MIN_CHUNK:]
    assert receiver.append(0, chunk) == MIN_CHUNK
    assert receiver.append(MIN_CHUNK, last_chunk) == len(payload)
    assert receiver.append(MIN_CHUNK, last_chunk) == len(payload)
    with pytest.raises(EndpointTransferError, match="Conflicting retransmission"):
        receiver.append(MIN_CHUNK, b"C" * MIN_CHUNK)
    with pytest.raises(EndpointTransferError, match="Out-of-order"):
        receiver.append(0, chunk)


def test_receiver_rejects_short_nonfinal_chunks_and_out_of_range_offsets(tmp_path):
    payload = b"C" * (MIN_CHUNK * 2)
    receiver = make_receiver(tmp_path / "bounds.bin", payload)
    with pytest.raises(EndpointTransferError, match="expected transfer range"):
        receiver.append(0, b"C" * (MIN_CHUNK - 1))
    with pytest.raises(EndpointTransferError, match="Invalid chunk offset"):
        receiver.append(len(payload), b"C")


def test_legacy_per_chunk_checkpoint_migrates_to_compact_format(tmp_path):
    payload = b"D" * (MIN_CHUNK * 2 + 9)
    destination = tmp_path / "legacy.bin"
    part = destination.with_name(destination.name + "." + TRANSFER_ID + ".part")
    state_path = part.with_suffix(part.suffix + ".json")
    part.write_bytes(b"\0" * len(payload))
    first = payload[:MIN_CHUNK]
    state_path.write_text(json.dumps({
        "transfer_id": TRANSFER_ID,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "acknowledged": {"0": hashlib.sha256(first).hexdigest()},
    }), encoding="utf-8")

    receiver = make_receiver(destination, payload)
    assert receiver.next_offset == MIN_CHUNK
    assert receiver.append(MIN_CHUNK, payload[MIN_CHUNK:MIN_CHUNK * 2]) == MIN_CHUNK * 2
    migrated = json.loads(state_path.read_text(encoding="utf-8"))
    assert "acknowledged" not in migrated
    assert migrated["next_offset"] == MIN_CHUNK * 2
