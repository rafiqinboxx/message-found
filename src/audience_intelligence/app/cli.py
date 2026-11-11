from __future__ import annotations

import argparse
import getpass
import os
from pathlib import Path

from .service import ResearchService
from .web import serve


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser(description="Audience Intelligence Stage 1 walking skeleton")
    value.add_argument("--config", type=Path, default=Path("config/walking_skeleton_stage1.json"))
    value.add_argument("--database", type=Path, default=Path("var/audience_intelligence.sqlite3"))
    # Second, independent gate for the approved paid Phase 2C run. The armed
    # configuration alone is not enough: the operator must also pass both flags,
    # so no ordinary serve can ever reach a real provider.
    value.add_argument("--execute-live", action="store_true",
                       help="Required, with --authorization, to compose real Phase 2C transports")
    value.add_argument("--authorization", default="",
                       help="Exact Phase 2C authorization string")
    value.add_argument("--read-only", action="store_true",
                       help="Serve saved research only. Composes no provider capability and "
                            "refuses every route that could start work or spend money, so a "
                            "completed project can be viewed without arming a live run.")
    sub = value.add_subparsers(dest="command", required=True)
    admin = sub.add_parser("init-admin", help="Create the first approved admin")
    admin.add_argument("--email", required=True)
    admin.add_argument("--display-name", required=True)
    admin.add_argument("--workspace", default="Amura Health")
    admin.add_argument("--password-env", default="AUDIENCE_INTELLIGENCE_ADMIN_PASSWORD")
    reset = sub.add_parser(
        "reset-admin-password", help="Securely reset one existing admin password"
    )
    reset.add_argument("--email", required=True)
    server = sub.add_parser("serve", help="Run the local walking-skeleton web app")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8080)
    server.add_argument("--secure-cookies", action="store_true")
    fixture = sub.add_parser("fixture-run", help="Run one frozen project without a browser")
    fixture.add_argument("--admin-email", required=True)
    fixture.add_argument("--company", default="Demo Financial Services Company")
    fixture.add_argument("--topic", default="Financial Freedom")
    fixture.add_argument("--market", default="India")
    fixture.add_argument("--depth", type=int, default=1000)
    return value


def _guard_live_execution(args) -> None:
    """Refuse a live configuration unless both CLI gates are supplied.

    The configuration's own switch and authorization are checked separately by
    ``validate_live_config``. This is the outer, operator-facing gate: without it
    a live configuration cannot be served at all, even if it is armed on disk.
    """
    import json

    from .live_safety import PHASE2C_AUTHORIZATION, SafetyError

    try:
        config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if config.get("mode") != "LIVE_VALIDATION":
        if args.execute_live:
            raise SafetyError("--execute-live requires a live-validation configuration")
        return
    if getattr(args, "read_only", False):
        # Reading saved research needs no authorization, because it reaches no
        # provider. Refuse the combination that would be a contradiction.
        if args.execute_live:
            raise SafetyError("--read-only cannot be combined with --execute-live")
        return
    if not args.execute_live or args.authorization != PHASE2C_AUTHORIZATION:
        raise SafetyError(
            "a live-validation configuration requires --execute-live together with the exact "
            "Phase 2C authorization"
        )


def main() -> int:
    args = parser().parse_args()
    _guard_live_execution(args)
    service = ResearchService.from_config(
        args.config, args.database, read_only=getattr(args, "read_only", False))
    if args.command == "init-admin":
        password = os.environ.get(args.password_env) or getpass.getpass("Admin password (not echoed): ")
        service.initialize_admin(args.email, args.display_name, password, args.workspace)
        print(f"Admin account created for {args.email}; no credential value was logged.")
        return 0
    if args.command == "reset-admin-password":
        password = getpass.getpass("New admin password (not echoed): ")
        confirmation = getpass.getpass("Confirm new admin password (not echoed): ")
        if password != confirmation:
            raise SystemExit("password confirmation did not match")
        service.reset_admin_password(args.email, password)
        print(f"Admin password reset succeeded for {args.email}; existing sessions were revoked.")
        return 0
    if args.command == "serve":
        print(f"Stage 1 frozen app listening on http://{args.host}:{args.port} (external APIs disabled)")
        serve(service, args.host, args.port, secure_cookies=args.secure_cookies)
        return 0
    user = service.repository.user_by_email(args.admin_email)
    if not user:
        raise SystemExit("approved admin account not found; run init-admin first")
    project_id = service.create_research(
        user, company_name=args.company, topic=args.topic,
        target_market=args.market, depth=args.depth,
    )
    service.coordinator.wait(project_id)
    project = service.project_detail(project_id, user)
    print(
        f"{project_id} {project['status']} "
        f"{project['conversations_analyzed']}/{project['requested_depth']} conversations "
        f"{len(project['findings'])} findings"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
