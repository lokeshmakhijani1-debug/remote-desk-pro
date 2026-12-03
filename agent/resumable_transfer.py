"""Endpoint-local resumable file receiver with bounded decompression and SHA-256 checks."""
from __future__ import annotations

import hashlib
import json
import os
import re
import zlib
from pathlib import Path
from typing import Any

MAX_FILE_SIZE = 5368709120
MIN_CHUNK = 64 * 1024
MAX_CHUNK = 2 * 1024 * 1024
MAX_RATIO = 100
_ID = re.compile(r"^[0-9a-fA-F-]{16,64}$")
_SHA = re.compile(r"^[0-9a-fA-F]{64}$")


class EndpointTransferError(ValueError):
    """Invalid transfer metadata, chunk sequence, or integrity result."""


class EndpointFileReceiver:
    """Persist partial bytes and resume offset beside the user-selected destination."""

    def __init__(self, destination: Path, transfer_id: str, total_size: int,
                 expected_sha256: str, chunk_size: int, compression: str) -> None:
        if not _ID.fullmatch(transfer_id) or not 0 < total_size <= MAX_FILE_SIZE:
            raise EndpointTransferError("Invalid transfer identity or size")
        if not _SHA.fullmatch(expected_sha256) or not MIN_CHUNK <= chunk_size <= MAX_CHUNK:
            raise EndpointTransferError("Invalid checksum or chunk size")
        if compression not in {"none", "zstd"}:
            raise EndpointTransferError("Unsupported compression")
        self.destination = destination.resolve()
        self.part = self.destination.with_name(self.destination.name + "." + transfer_id + ".part")
        self.state = self.part.with_suffix(self.part.suffix + ".json")
        self.transfer_id = transfer_id
        self.total_size = total_size
        self.expected_sha256 = expected_sha256.lower()
        self.chunk_size = chunk_size
        self.compression = compression
        self._next_offset = 0
        self._last_offset: int | None = None
        self._last_digest: str | None = None
        if self.state.exists():
            try:
                saved = json.loads(self.state.read_text(encoding="utf-8"))
                if saved.get("transfer_id") == transfer_id and saved.get("sha256") == self.expected_sha256 and self.part.exists():
                    if "next_offset" in saved:
                        next_offset = saved.get("next_offset")
                        last_offset = saved.get("last_offset")
                        last_digest = saved.get("last_digest")
                        if type(next_offset) is not int or not 0 <= next_offset <= total_size:
                            raise EndpointTransferError("Invalid persisted resume offset")
                        if next_offset == 0:
                            last_offset, last_digest = None, None
                        elif (last_offset != ((next_offset - 1) // chunk_size) * chunk_size
                              or not isinstance(last_digest, str) or not _SHA.fullmatch(last_digest)):
                            raise EndpointTransferError("Invalid persisted chunk checkpoint")
                        self._next_offset = next_offset
                        self._last_offset = last_offset
                        self._last_digest = last_digest.lower() if last_digest else None
                    else:
                        # Migrate legacy per-chunk acknowledgements to a compact checkpoint.
                        acknowledged = dict(saved.get("acknowledged", {}))
                        offset = 0
                        while str(offset) in acknowledged:
                            self._last_offset = offset
                            self._last_digest = acknowledged[str(offset)]
                            offset += min(chunk_size, total_size - offset)
                        self._next_offset = offset
                else:
                    self.state.unlink(missing_ok=True)
                    self.part.unlink(missing_ok=True)
            except Exception:
                self.state.unlink(missing_ok=True)
                self.part.unlink(missing_ok=True)
        if not self.part.exists():
            with self.part.open("wb") as stream:
                stream.truncate(total_size)
                stream.flush()
                os.fsync(stream.fileno())
            self._save()

    def _save(self) -> None:
        temporary = self.state.with_suffix(self.state.suffix + ".tmp")
        temporary.write_text(json.dumps({
            "transfer_id": self.transfer_id,
            "sha256": self.expected_sha256,
            "next_offset": self._next_offset,
            "last_offset": self._last_offset,
            "last_digest": self._last_digest,
        }, separators=(",", ":")), encoding="utf-8")
        os.replace(temporary, self.state)

    @property
    def next_offset(self) -> int:
        return self._next_offset

    def append(self, offset: int, encoded: bytes) -> int:
        if not isinstance(offset, int) or offset < 0 or offset >= self.total_size:
            raise EndpointTransferError("Invalid chunk offset")
        limit = min(self.chunk_size, self.total_size - offset)
        if self.compression == "zstd":
            try:
                import zstandard
                decoder = zstandard.ZstdDecompressor()
                try:
                    decoded = decoder.decompress(encoded, max_output_size=limit)
                except Exception:
                    decoded = decoder.decompressobj().decompress(encoded, max_length=limit)
            except Exception as exc:
                if len(encoded) <= limit:
                    decoded = encoded
                else:
                    raise EndpointTransferError("Invalid or oversized Zstandard frame") from exc
            if len(decoded) > max(1, len(encoded)) * MAX_RATIO:
                raise EndpointTransferError("Compression expansion ratio exceeded")
        else:
            decoded = encoded
        if len(decoded) != limit or offset + len(decoded) > self.total_size:
            raise EndpointTransferError("Chunk length does not match the expected transfer range")
        digest = hashlib.sha256(decoded).hexdigest()
        if offset == self._last_offset:
            if self._last_digest != digest:
                raise EndpointTransferError("Conflicting retransmission")
            return self.next_offset
        if offset != self.next_offset:
            raise EndpointTransferError("Out-of-order chunk; request the acknowledged offset")
        with self.part.open("r+b") as stream:
            stream.seek(offset)
            stream.write(decoded)
            stream.flush()
            os.fsync(stream.fileno())
        self._last_offset = offset
        self._last_digest = digest
        self._next_offset = offset + len(decoded)
        self._save()
        return self.next_offset

    def finalize(self) -> Path:
        if self.next_offset != self.total_size:
            raise EndpointTransferError("Transfer is incomplete")
        digest = hashlib.sha256()
        with self.part.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != self.expected_sha256:
            raise EndpointTransferError("Final SHA-256 mismatch")
        os.replace(self.part, self.destination)
        self.state.unlink(missing_ok=True)
        return self.destination
