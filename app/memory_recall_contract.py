"""Published memory types, operator packet validation, and local search tokens."""

from __future__ import annotations

from datetime import date
import hashlib
import json
import re
import unicodedata


MEMORY_TYPES = frozenset({"core", "episodic", "semantic", "procedural", "resource", "knowledge_vault"})
CONTEXT_KEY = re.compile(r"[a-z0-9][a-z0-9._-]{0,95}\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")
MAX_PACKET_BYTES = 8192
MAX_QUESTION = 512
MAX_RESULTS = 3
MAX_RESULT_BYTES = 12 * 1024
PACKET_KEYS = frozenset({"schema_version", "context_id", "memory_type", "title", "content", "labels", "sources"})
SOURCE_KEYS = frozenset({"source_id", "kind", "reference", "verification", "sha256", "recorded_on"})
SOURCE_KINDS = frozenset({"user_statement", "conversation", "document", "knowledge_reference", "fixture"})
VERIFICATION = frozenset({"owner_asserted", "verified_reference", "disputed", "fixture"})
FTS_SQL = """CREATE VIRTUAL TABLE project_context_search USING fts5(
    revision_id UNINDEXED, title, labels, body, tokenize='unicode61 remove_diacritics 2'
)"""
STOP_WORDS = frozenset(
    "a al algo con cual cuando como de del despues donde el en era es fue ha hay la las "
    "le lo los me mi nos o para por que quedo quien se si su sus te tu un una y".split()
)


class ContextError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def canonical_json(value) -> str:
    try:
        result = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        result.encode()
        return result
    except (ValueError, TypeError, UnicodeError):
        raise ContextError("INVALID_ARGUMENT") from None


def bounded_text(value, maximum):
    return (
        isinstance(value, str) and bool(value.strip()) and len(value) <= maximum
        and not any(ord(ch) < 32 and ch not in "\r\n\t" for ch in value)
    )


def valid_question(value):
    return bounded_text(value, MAX_QUESTION)


def canonical_packet(packet):
    """Keep immutable source references, never require an invented event date."""
    if not isinstance(packet, dict) or set(packet) != PACKET_KEYS:
        raise ContextError("INVALID_PACKET")
    if (
        packet["schema_version"] != "1.0"
        or not isinstance(packet["context_id"], str)
        or not CONTEXT_KEY.fullmatch(packet["context_id"])
        or not isinstance(packet["memory_type"], str)
        or packet["memory_type"] not in MEMORY_TYPES
        or not bounded_text(packet["title"], 180)
        or not bounded_text(packet["content"], 1400)
    ):
        raise ContextError("INVALID_PACKET")
    labels = packet["labels"]
    sources = packet["sources"]
    if (
        not isinstance(labels, list) or len(labels) > 10
        or any(not bounded_text(label, 60) for label in labels)
        or not isinstance(sources, list) or not 1 <= len(sources) <= 4
    ):
        raise ContextError("INVALID_PACKET")
    ids, references = set(), set()
    for source in sources:
        if not isinstance(source, dict) or set(source) != SOURCE_KEYS:
            raise ContextError("INVALID_SOURCE")
        key, kind, verification = source["source_id"], source["kind"], source["verification"]
        if (
            not isinstance(key, str) or not CONTEXT_KEY.fullmatch(key) or key in ids
            or not isinstance(kind, str) or kind not in SOURCE_KINDS
            or not isinstance(verification, str) or verification not in VERIFICATION
            or (kind == "fixture") != (verification == "fixture")
            or not bounded_text(source["reference"], 220)
            or not isinstance(source["sha256"], str) or not HEX.fullmatch(source["sha256"])
        ):
            raise ContextError("INVALID_SOURCE")
        recorded_on = source["recorded_on"]
        try:
            if recorded_on is not None and date.fromisoformat(recorded_on).isoformat() != recorded_on:
                raise ValueError
        except (ValueError, TypeError):
            raise ContextError("INVALID_SOURCE") from None
        ids.add(key)
        references.add(source["reference"].strip().casefold())
    if packet["memory_type"] == "knowledge_vault" and len(references) < 2:
        raise ContextError("MULTIPLE_SOURCES_REQUIRED")
    if packet["memory_type"] == "resource" and not any(s["kind"] in {"document", "fixture"} for s in sources):
        raise ContextError("DOCUMENT_SOURCE_REQUIRED")
    result = canonical_json(packet)
    if len(result.encode()) > MAX_PACKET_BYTES:
        raise ContextError("INVALID_PACKET")
    return json.loads(result)


def packet_sha256(packet):
    return hashlib.sha256(canonical_json(canonical_packet(packet)).encode()).hexdigest()


def search_terms(value, *, maximum=None):
    clean = "".join(
        char for char in unicodedata.normalize("NFKD", value.casefold())
        if not unicodedata.combining(char)
    )
    tokens = re.findall(r"[^\W_]+", clean, flags=re.UNICODE)
    words = tuple(dict.fromkeys(token for token in tokens if 2 <= len(token) <= 40 and token not in STOP_WORDS))
    return words[:maximum]
