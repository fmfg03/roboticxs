"""Supervised operator commands; no implicit database or public write API."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys

from sqlalchemy.exc import SQLAlchemyError

from app.memory_recall_contract import MAX_PACKET_BYTES
from app.project_context_service import ContextError, ContextService


def _json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ContextError("INVALID_PACKET")
        result[key] = value
    return result


def _packet(path):
    # The candidate is data and may be operator-selected, never imported code.
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ContextError("INVALID_PACKET")
        raw = handle.read(MAX_PACKET_BYTES + 1)
    if len(raw) > MAX_PACKET_BYTES:
        raise ContextError("INVALID_PACKET")
    try:
        return json.loads(raw, object_pairs_hook=_json_object, parse_constant=lambda value: (_ for _ in ()).throw(ContextError("INVALID_PACKET")))
    except (ValueError, UnicodeError):
        raise ContextError("INVALID_PACKET") from None


def main(argv=None):
    parser = argparse.ArgumentParser(prog="roboticxs-project-context")
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--binding", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    propose = sub.add_parser("propose")
    propose.add_argument("--packet", type=Path, required=True)
    propose.add_argument("--base-version", type=int, required=True)
    review = sub.add_parser("review")
    review.add_argument("--proposal-id", required=True)
    approve = sub.add_parser("approve")
    approve.add_argument("--proposal-id", required=True)
    approve.add_argument("--expected-sha256", required=True)
    approve.add_argument("--base-version", type=int, required=True)
    approve.add_argument("--approval-ref", required=True)
    grant = sub.add_parser("grant")
    grant.add_argument("--revision-id", required=True)
    grant.add_argument("--expected-sha256", required=True)
    grant.add_argument("--expires-at", type=int, required=True)
    grant.add_argument("--approval-ref", required=True)
    revoke = sub.add_parser("revoke")
    revoke.add_argument("--grant-id", required=True)
    withdraw = sub.add_parser("withdraw-source")
    withdraw.add_argument("--source-id", required=True)
    forget = sub.add_parser("forget")
    forget.add_argument("--context-id", required=True)
    for command in (propose, approve, grant, revoke, withdraw, forget):
        command.add_argument("--operation-id", required=True)
    args = parser.parse_args(argv)
    service = None
    try:
        from app.project_context_socket import load_binding
        binding = load_binding(args.binding)
        service = ContextService(args.database_url, binding)
        if args.command == "propose":
            result = service.propose(_packet(args.packet), operation_id=args.operation_id, base_version=args.base_version)
        elif args.command == "review":
            result = service.review(args.proposal_id)
        elif args.command == "approve":
            result = service.approve(args.proposal_id, expected_hash=args.expected_sha256, base_version=args.base_version,
                approval_ref=args.approval_ref, operation_id=args.operation_id)
        elif args.command == "grant":
            result = service.grant(args.revision_id, expected_hash=args.expected_sha256, expires_at=args.expires_at,
                approval_ref=args.approval_ref, operation_id=args.operation_id)
        elif args.command == "revoke":
            result = service.revoke(args.grant_id, operation_id=args.operation_id)
        elif args.command == "forget":
            result = service.forget(args.context_id, operation_id=args.operation_id)
        else:
            result = service.withdraw_source(args.source_id, operation_id=args.operation_id)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except ContextError as error:
        print(json.dumps({"error": error.code}), file=sys.stderr)
        return 2
    except (OSError, SQLAlchemyError, ValueError, TypeError):
        print(json.dumps({"error": "CONTEXT_OPERATION_UNAVAILABLE"}), file=sys.stderr)
        return 3
    finally:
        if service is not None:
            service.close()


if __name__ == "__main__":
    raise SystemExit(main())
