"""
cli/main.py

`python -m cli list-locks` (v0.39 dual-role, Phase A): a READ-ONLY diagnostic that queries both lock roles and prints two
clearly separated tables. It reads the project configuration and database; it never prints a token, a lock combination
or provider text, and never changes anything. Network calls happen only when the command is invoked.

`extension-config` (Phase I1) is READ-ONLY as well: it discovers every lock of the connected account in both roles and prints the
review settings (peer verification, visibility, punishments) of the `tasks` and `verification-picture` extensions.

`extension-review` (Phase I2) is a DRY RUN unless `--apply --plan <id> --yes` is given; the live write is guarded like `freeze-lock`
(owner, runtime halt, audit) and sends exactly the plan the dry run printed.

Phase I3: the forward write also needs the wearer's recorded consent; `--revert` sets visibility back to `keyholder` (no consent needed,
it only reduces who sees the photos). `review-consent` shows the notice and records the owner's own decision about a lock the owner wears.

`peer-reviews` (Phase I4) lists the community review results the bot recorded and the UNCONFIRMED Incidents a rejection created;
`confirm` / `dismiss` is the keyholder's manual decision on one of them (owner only, --yes). Nothing here talks to Chaster.

`trust-domain` lists the Trust domains or creates one (owner only, --yes); the creation writes its consent record first (TI1).

`penalty-status` (Phase J2) is READ-ONLY: the redemption hold and the barrier queue. `check-in-escalations` lists the Warnings from repeated
missed check-ins; `confirm` / `dismiss` is the keyholder's decision (owner only, --yes), and only `confirm` can lead to a Penalty Window.

`coach-status` (Phase J3) is READ-ONLY: the local model, and counts of the coach's proposals, refusal codes and commitments.

`freeze-lock` is the other guarded LIVE command (Phase D): owner only, --yes, runtime halt, managed locks only, audited.

`single-account-check` (D122, owner 2026-12-05) is LIVE on one TEST lock only: single-account mode's one-time proof that Chaster lets the
wearer's own account freeze, unfreeze and edit the extensions of his self-lock (chaster_execution/single_account_check.py); owner only, --yes, runtime halt, recorded.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, TextIO

from chaster.lock_directory import KEYHOLDER_SCOPE, LockDirectory, LockListing
from chaster.managed_locks import ManagedLock

__all__ = ["main", "render_listing", "render_configuration", "render_review", "render_consent", "build_directory", "build_configuration_reader",
           "build_extension_review_service", "build_freeze_service", "build_peer_review_decisions_cli", "build_trust_domain_admin", "describe",
           "discovery_user_ids",
           "render_peer_reviews"]

_HEADERS = ("LOCK ID", "TITLE", "WEARER", "WEARER ID", "STATUS", "isFrozen", "TEST")


def _cell(value: object) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _table(rows: list[tuple[str, ...]]) -> list[str]:
    widths = [max([len(h)] + [len(r[i]) for r in rows]) for i, h in enumerate(_HEADERS)]
    out = ["  ".join(h.ljust(w) for h, w in zip(_HEADERS, widths)), "  ".join("-" * w for w in widths)]
    out += ["  ".join(c.ljust(w) for c, w in zip(r, widths)) for r in rows]
    return out


def _rows(locks: tuple[ManagedLock, ...]) -> list[tuple[str, ...]]:
    return [(l.lock_id, _cell(l.title), _cell(l.wearer_username), _cell(l.wearer_chaster_id), _cell(l.status),
             _cell(l.is_frozen), _cell(l.is_test_lock)) for l in locks]


def render_listing(listing: LockListing) -> str:
    lines = ["SELF-LOCKS (wearer)", *_table(_rows(listing.wearer_locks)), "",
             "MANAGED LOCKS (keyholder)", *_table(_rows(listing.keyholder_locks))]
    if listing.problems:
        lines += ["", "PROBLEMS"] + [f"  {p}" for p in listing.problems]
        if any(p.endswith(f"missing_scope:{KEYHOLDER_SCOPE}") for p in listing.problems):
            lines.append('  hint: connect the keyholder account with CHASTER_OAUTH_SCOPES="locks keyholder" set.')
    return "\n".join(lines)


def _chaster_wiring():
    """The configuration, connection repository and token manager every Chaster CLI command shares."""
    from chaster.oauth_client import ChasterOAuthClient
    from chaster.repository import ChasterConnectionRepository
    from chaster.token_encryptor import TokenEncryptor
    from chaster.token_manager import ChasterTokenManager
    from core.config import Config
    from infrastructure.database import Database as CoreDatabase

    config = Config.load()
    if not (config.chaster_token_encryption_key and config.chaster_client_id and config.chaster_client_secret
            and config.chaster_redirect_uri):
        raise SystemExit("Chaster is not fully configured (token key, client id, client secret and redirect URI are required).")
    core = CoreDatabase(config.db_path)
    connections = ChasterConnectionRepository(
        config.db_path, core=core, encryptor=TokenEncryptor(config.chaster_token_encryption_key))
    oauth = ChasterOAuthClient(client_id=config.chaster_client_id, client_secret=config.chaster_client_secret,
                               redirect_uri=config.chaster_redirect_uri,
                               scopes=tuple(config.chaster_oauth_scopes.split()) or ("locks",))
    return config, connections, ChasterTokenManager(connections=connections, oauth_client=oauth)


def discovery_user_ids(wearer_user_id: str | None, keyholder_user_id: str | None) -> tuple[str | None, str | None]:
    """Role-agnostic default (Phase I1): without a separate CHASTER_EXECUTION_WEARER_USER_ID the one connected account is asked for
    the locks it wears as well as the locks it holds the keys of."""
    return wearer_user_id or keyholder_user_id, keyholder_user_id


def build_directory() -> tuple[LockDirectory, str | None, str | None]:
    """The real wiring from the project configuration (tests inject their own directory instead)."""
    from chaster.lock_client import ChasterLockClient

    config, connections, tokens = _chaster_wiring()
    directory = LockDirectory(token_manager=tokens, lock_client=ChasterLockClient(), connections=connections)
    return (directory, *discovery_user_ids(config.chaster_execution_wearer_user_id, config.chaster_execution_keyholder_user_id))


def build_configuration_reader():
    """(directory, reader, account user id, consent lookup) for `extension-config`; the account is the one holding the Chaster connection.
    The consent lookup only reads `consent_log` (Phase I3)."""
    from chaster.extension_config import LockConfigurationReader
    from chaster.lock_client import ChasterLockClient
    from chaster_execution.review_consent import ReviewConsentLedger

    config, connections, tokens = _chaster_wiring()
    client = ChasterLockClient()
    ledger = ReviewConsentLedger(config.db_path)
    return (LockDirectory(token_manager=tokens, lock_client=client, connections=connections),
            LockConfigurationReader(token_manager=tokens, lock_client=client), config.chaster_execution_keyholder_user_id,
            lambda lock_ids: {lock_id: ledger.state(lock_id) for lock_id in lock_ids})


def render_configuration(listing: LockListing, report, consents: dict | None = None) -> str:
    """Read-only view of the review settings on every lock of the account (enum values only; no task text, no codes)."""
    from chaster.extension_config import EXTENSIONS_EDIT_PERMISSION, REVIEW_EXTENSIONS, community_exposed, describe_review, review_gaps

    lines = [f"ACCOUNT LOCKS: {len(listing.wearer_locks)} worn, {len(listing.keyholder_locks)} held as keyholder"]
    for c in report.configurations:
        lines += ["", f"LOCK {c.lock_id}  role {c.role.value if c.role else 'unknown'}  status {_cell(c.status)}  test lock {_cell(c.is_test_lock)}",
                  f"  extensions: {', '.join(e.slug for e in c.extensions) or 'none'}",
                  f"  may edit extensions: {'yes' if c.can_edit_extensions else 'NO'} "
                  f"({EXTENSIONS_EDIT_PERMISSION} granted to: {', '.join(sorted(c.edit_subjects)) or 'nobody'})"]
        width = max(len(s) for s in REVIEW_EXTENSIONS)
        lines += [f"  {slug.ljust(width)}  {describe_review(c.extension(slug))}" for slug in REVIEW_EXTENSIONS]
        consent = (consents or {}).get(c.lock_id)
        if consent is not None:
            lines.append(f"  wearer consent to community review: {consent.state.value}"
                         + (f" (notice {consent.notice_version}, {consent.decided_at})" if consent.decided_at else ""))
            if community_exposed(c) and consent.refused:
                lines.append("  WARNING: community review is ON although the wearer refused it "
                             f"(python -m cli extension-review {c.lock_id} --owner-id <id> --revert)")
        gaps = review_gaps(c)
        if c.status != "locked":
            lines.append(f"  status {_cell(c.status)}: out of scope, no changes planned")
        elif gaps:
            lines += ["  to change:"] + [f"    - {g}" for g in gaps]
        else:
            lines.append("  matches the target (community review, no Chaster punishments)")
    problems = listing.problems + report.problems
    if problems:
        lines += ["", "PROBLEMS"] + [f"  {p}" for p in problems]
    return "\n".join(lines)


_DESCRIPTIONS = {
    "applied": "Done: Chaster accepted the change.",
    "owner_not_configured": "Refused: OWNER_USER_ID is not configured.",
    "not_owner": "Refused: that identity is not the owner.",
    "not_confirmed": "Refused: add --yes to confirm this live action.",
    "invalid_lock_id": "Refused: not a valid lock id.",
    "halted": "Refused: the execution runtime is halted.",
    "scope_unverifiable": "Refused: could not verify the lock is managed by the keyholder account (check the connection and scope).",
    "not_managed_lock": "Refused: that lock is not a locked lock managed by the keyholder account.",
    "state_unknown": "Refused: Chaster did not report the lock's frozen state.",
    "already_in_state": "Nothing to do: the lock is already in that state.",
    "not_sent": "Failed: nothing was sent to Chaster.",
    "unauthorized": "Failed: Chaster rejected the credentials (reconnect the keyholder account).",
    "forbidden": "Failed: the keyholder account lacks permission to change this lock.",
    "not_eligible": "Failed: Chaster says the lock cannot be changed this way right now.",
    "not_found": "Failed: Chaster does not know that lock.",
    "unknown": "UNKNOWN: the request may or may not have been applied. Check the lock on Chaster before trying again.",
    "attempting": "UNKNOWN: the attempt was not completed.",
}


def describe(outcome: str) -> str:
    return _DESCRIPTIONS.get(outcome, outcome)


def build_freeze_service():
    """The real wiring of the guarded manual freeze (tests inject their own service instead)."""
    from chaster.lock_client import ChasterLockClient
    from chaster.oauth_client import ChasterOAuthClient
    from chaster.repository import ChasterConnectionRepository
    from chaster.token_encryptor import TokenEncryptor
    from chaster.token_manager import ChasterTokenManager
    from chaster_execution.control import ExecutionControl
    from chaster_execution.manual_freeze import ManualFreezeService
    from chaster_execution.transport import ChasterHttpTransport
    from core.config import Config
    from infrastructure.clock import SystemClock
    from infrastructure.database import Database as CoreDatabase

    config = Config.load()
    if not (config.chaster_token_encryption_key and config.chaster_client_id and config.chaster_client_secret
            and config.chaster_redirect_uri and config.chaster_execution_keyholder_user_id):
        raise SystemExit("Chaster is not fully configured (token key, client id/secret, redirect URI and CHASTER_EXECUTION_KEYHOLDER_USER_ID).")
    core = CoreDatabase(config.db_path)
    clock = SystemClock()
    connections = ChasterConnectionRepository(
        config.db_path, core=core, encryptor=TokenEncryptor(config.chaster_token_encryption_key))
    oauth = ChasterOAuthClient(client_id=config.chaster_client_id, client_secret=config.chaster_client_secret,
                               redirect_uri=config.chaster_redirect_uri,
                               scopes=tuple(config.chaster_oauth_scopes.split()) or ("locks",))
    tokens = ChasterTokenManager(connections=connections, oauth_client=oauth)
    from system.single_account import apply as apply_single_account
    apply_single_account(config, core, connections)
    if config.chaster_single_account and not config.single_account_verified:
        raise SystemExit("Single-account mode: lock actions stay off until `python -m cli single-account-check` has passed on a test lock.")
    return ManualFreezeService(
        config.db_path, core=core, control=ExecutionControl(config.db_path, core=core),
        directory=LockDirectory(token_manager=tokens, lock_client=ChasterLockClient(), connections=connections),
        transport=ChasterHttpTransport(token_manager=tokens, keyholder_user_id=config.chaster_execution_keyholder_user_id, clock=clock),
        owner_user_id=config.owner_user_id, keyholder_user_id=config.chaster_execution_keyholder_user_id, clock=clock,
        single_account=config.chaster_single_account)


def build_single_account_check():
    """D122 (owner, 2026-12-05): the real wiring of the single-account test-lock check (tests inject their own)."""
    from chaster.lock_client import ChasterLockClient
    from chaster_execution.control import ExecutionControl
    from chaster_execution.extension_journal import ExtensionJournal
    from chaster_execution.single_account_check import SingleAccountCheck
    from chaster_execution.transport import ChasterHttpTransport
    from infrastructure.clock import SystemClock
    from infrastructure.database import Database as CoreDatabase

    config, connections, tokens = _chaster_wiring()
    if not config.chaster_single_account:
        raise SystemExit("CHASTER_SINGLE_ACCOUNT is not true: this check is for single-account mode only (see SETUP.md).")
    account = config.chaster_execution_keyholder_user_id or config.owner_user_id
    if not account:
        raise SystemExit("OWNER_USER_ID is not set.")
    core = CoreDatabase(config.db_path)
    clock = SystemClock()
    client = ChasterLockClient()

    def read_lock(lock_id: str) -> dict:
        return tokens.call_with_token(account, now=clock.now(), operation=lambda token: client.get_lock(access_token=token, lock_id=lock_id))

    def account_of() -> str | None:
        conn = connections.get(account)
        return getattr(conn, "chaster_account_id", None) if conn is not None else None

    return SingleAccountCheck(core, control=ExecutionControl(config.db_path, core=core),
                              transport=ChasterHttpTransport(token_manager=tokens, keyholder_user_id=account, clock=clock,
                                                             journal=ExtensionJournal(core)),
                              read_lock=read_lock, account_of=account_of, owner_user_id=config.owner_user_id, account_user_id=account, clock=clock)


def build_extension_review_service():
    """The real wiring of the guarded extension-review update (tests inject their own service instead)."""
    from chaster.extension_config import LockConfigurationReader
    from chaster.lock_client import ChasterLockClient
    from chaster_execution.control import ExecutionControl
    from chaster_execution.extension_review import ExtensionReviewService
    from chaster_execution.transport import ChasterHttpTransport
    from infrastructure.clock import SystemClock
    from infrastructure.database import Database as CoreDatabase

    config, _connections, tokens = _chaster_wiring()
    # Single-account mode (D122): the connected account is the owner's own.
    account = config.chaster_execution_keyholder_user_id or (config.owner_user_id if config.chaster_single_account else None)
    if not account:
        raise SystemExit("CHASTER_EXECUTION_KEYHOLDER_USER_ID is not set: no connected Chaster account.")
    from chaster_execution.extension_journal import ExtensionJournal
    core = CoreDatabase(config.db_path)
    clock = SystemClock()
    return ExtensionReviewService(
        config.db_path, core=core, control=ExecutionControl(config.db_path, core=core),
        reader=LockConfigurationReader(token_manager=tokens, lock_client=ChasterLockClient()),
        transport=ChasterHttpTransport(token_manager=tokens, keyholder_user_id=account, clock=clock, journal=ExtensionJournal(core)),
        owner_user_id=config.owner_user_id, account_user_id=account, clock=clock)


_REVIEW_TEXT = {
    "planned": "DRY RUN: nothing was sent.",
    "already_on_target": "Nothing to do: the review settings already match (community review, no Chaster punishments).",
    "nothing_to_revert": "Nothing to do: no review extension has community review.",
    "no_consent": "Refused: the wearer declined or revoked community review, or another account wears this lock without their approval "
                  "(python -m cli review-consent LOCK_ID ...).",
    "applied": "Done: Chaster accepted the update and a fresh read shows community review with the same extensions.",
    "applied_unverified": "CHECK THE LOCK ON CHASTER: the update was accepted, but a fresh read does not confirm it.",
    "attempting": "UNKNOWN: the attempt was not completed.",
    "owner_not_configured": "Refused: OWNER_USER_ID is not configured.",
    "not_owner": "Refused: that identity is not the owner.",
    "not_confirmed": "Refused: add --yes to confirm this live change.",
    "invalid_input": "Refused: give a valid lock id and the 16-character plan id from the dry run (--plan).",
    "halted": "Refused: the execution runtime is halted (python -m scripts.execution_control clear REASON).",
    "account_not_configured": "Refused: CHASTER_EXECUTION_KEYHOLDER_USER_ID is not set.",
    "read_failed": "Refused: the lock could not be read through the connected account.",
    "not_locked": "Refused: the lock is not locked.",
    "not_permitted": "Refused: the account's role on this lock does not hold lock.extensions.edit.",
    "plan_refused": "Refused: the complete extension list could not be rebuilt faithfully.",
    "plan_mismatch": "Refused: the lock changed since the dry run (or the plan id is wrong). Run the dry run again.",
    "not_sent": "Failed: nothing was sent to Chaster.",
    "unauthorized": "Failed: Chaster rejected the credentials (reconnect the account).",
    "forbidden": "Failed: Chaster says the account may not edit this lock's extensions.",
    "not_eligible": "Failed: Chaster rejected the update (HTTP 400); nothing changed.",
    "not_found": "Failed: Chaster does not know that lock.",
    "unknown": "UNKNOWN: the update may or may not have been applied. Check the lock on Chaster before trying again.",
}


def render_review(result, *, lock_id: str, owner_id: str) -> str:
    """The dry-run / apply report: enum values and field names only (no task text, no codes, no tokens)."""
    lines = [_REVIEW_TEXT.get(result.outcome.value, result.outcome.value) + f"  [outcome={result.outcome.value}"
             + (f" audit={result.audit_id}" if result.audit_id else "") + (f" http={result.http_status}" if result.http_status else "") + "]"]
    if result.detail:
        lines.append(f"  detail: {result.detail}")
    c, plan = result.config, result.plan
    if c is not None:
        lines.append(f"Lock {c.lock_id}: role {c.role.value if c.role else 'unknown'}, status {_cell(c.status)}, "
                     f"may edit extensions: {'yes' if c.can_edit_extensions else 'NO'}")
    if result.halted is not None:
        lines.append(f"Runtime halt: {'HALTED' if result.halted else 'clear'}")
    if result.consent is not None and not result.revert:
        lines.append(f"Wearer consent to community review: {result.consent.state.value}")
    if result.revert:
        lines.append("Direction: REVERT (Chaster stops asking for photos: verification-picture removed, task and temporary-opening "
                     "photo requirements and peer verification off; every other extension as read)")
    if plan is not None:
        lines.append(f"Payload: POST /locks/{plan.lock_id}/extensions with ALL {len(plan.body['extensions'])} extensions "
                     f"({', '.join(e['slug'] for e in plan.body['extensions'])}); "
                     + ("added: tasks, " if result.add_tasks and plan.has_changes else "none added, ")
                     + (f"removed: {', '.join(sorted(removed))}." if (removed := {ch.slug for ch in plan.changes if ch.field == 'extension' and ch.after == 'removed'})
                        else "none removed."))
        if plan.changes:
            width = max(len(f"{ch.slug} {ch.field}") for ch in plan.changes)
            lines.append("Changes:")
            lines += [f"  {(ch.slug + ' ' + ch.field).ljust(width)}  {ch.before}  ->  {ch.after}" for ch in plan.changes]
        else:
            lines.append("Changes: none")
        lines.append("Every extension in the payload:")
        for e in plan.body["extensions"]:
            keys = sorted(e["config"])
            note = "sent back exactly as read" if e["slug"] in plan.unchanged else "only the changes above; everything else as read"
            lines.append(f"  {e['slug']}: mode {e['mode']}, regularity {e['regularity']}, config keys {', '.join(keys) or 'none'} ({note})")
        lines.append(f"Plan id: {plan.plan_id}")
    if result.blockers:
        lines += ["A real write would be refused right now because:"] + [f"  - {b}" for b in result.blockers]
    if result.remaining_gaps:
        lines += ["The re-read still shows:"] + [f"  - {g}" for g in result.remaining_gaps]
    if result.outcome.value == "planned" and plan is not None and plan.refusal is None:
        flag = " --revert" if result.revert else ""
        command = "setup tasks" if result.add_tasks else "extension-review"
        lines.append(f"To apply exactly this plan: python -m cli {command} {lock_id} --owner-id {owner_id}{flag} --apply --plan {plan.plan_id} --yes")
    return "\n".join(lines)


_CONSENT_TEXT = {
    "shown": "Community review consent (nothing was changed).",
    "recorded": "Recorded.",
    "owner_not_configured": "Refused: OWNER_USER_ID is not configured.",
    "not_owner": "Refused: that identity is not the owner.",
    "not_confirmed": "Refused: add --yes to record this decision.",
    "invalid_input": "Refused: not a valid lock id.",
    "account_not_configured": "Refused: CHASTER_EXECUTION_KEYHOLDER_USER_ID is not set.",
    "read_failed": "Refused: the lock could not be read through the connected account.",
    "wearer_is_another_account": "Refused: another account wears this lock; only that wearer can give or refuse consent (or add "
                                 "--wearer-is-my-account if that account is your own). Nothing was recorded.",
}


def render_consent(result, *, lock_id: str, owner_id: str) -> str:
    """The `review-consent` report: the exact notice, the consent state, and the automatic revert after a decline or revocation."""
    from chaster_execution.review_consent import NOTICE_TEXT, NOTICE_VERSION

    lines = [f"{_CONSENT_TEXT.get(result.outcome.value, result.outcome.value)}  [outcome={result.outcome.value}]"]
    if result.detail:
        lines.append(f"  detail: {result.detail}")
    if result.config is not None:
        c = result.config
        lines.append(f"Lock {c.lock_id}: role {c.role.value if c.role else 'unknown'}, status {_cell(c.status)}, "
                     f"community review now: {'ON' if result.exposed else 'off'}")
    if result.consent is not None:
        lines.append(f"Consent: {result.consent.state.value}" + (f" (notice {result.consent.notice_version}, {result.consent.decided_at})"
                                                                 if result.consent.decided_at else ""))
    if result.outcome.value == "shown":
        lines += ["", f"--- notice {NOTICE_VERSION} ---", NOTICE_TEXT, "---", "",
                  f"Decide: python -m cli review-consent {lock_id} --owner-id {owner_id} --accept|--decline|--revoke --yes"]
    if result.revert is not None:
        lines += ["", "Automatic revert (consent not given):", render_review(result.revert, lock_id=lock_id, owner_id=owner_id)]
    return "\n".join(lines)


def build_peer_review_decisions_cli():
    """Phase I4: the owner's view of and decisions on community review Incidents (local database only)."""
    from core.config import Config
    from infrastructure.database import Database as CoreDatabase
    from peer_review.wiring import build_peer_review_decisions

    config = Config.load()
    return build_peer_review_decisions(config, CoreDatabase(config.db_path))


def build_setup_context():
    """(config, core, model_ready) for `setup`: the local configuration, the database (migrated like the bot does) and Ollama's readiness."""
    from conversation_engine.ollama_adapter import OllamaConversationModel
    from core.config import Config
    from infrastructure.database import Database as CoreDatabase

    config = Config.load()
    core = CoreDatabase(config.db_path) if Path(config.db_path).exists() else None     # read-only: a missing database is reported, not created
    model = OllamaConversationModel(host=config.ollama_host, model_name=config.ollama_model)
    return config, core, model.check_ready


def run_patterns(*, out, now, factory=None) -> int:
    """Read-only (learning options 2 and 3, owner 2026-11-16): his patterns and what works on him. `factory()` returns (core, user id,
    local) in tests."""
    from cli.patterns import patterns_report
    if factory is not None:
        core, user_id, local = factory()
    else:
        from core.config import Config
        from infrastructure.database import Database as CoreDatabase
        from system.composition import window_config_from
        config = Config.load()
        core = CoreDatabase(config.db_path)
        user_id = config.check_in_user_id or config.chaster_execution_wearer_user_id or config.owner_user_id
        local = window_config_from(config).local
    if not user_id:
        print("No wearer is configured.", file=out)
        return 3
    from supervision.models import SERIOUS_FROM
    print(patterns_report(core, user_id, now(), local, counts_from=SERIOUS_FROM), file=out)
    return 0


def run_economy(*, out, now, factory=None) -> int:
    """Read-only token pace report (roadmap slice 4). `factory()` returns (core, user id, today) in tests."""
    from cli.economy import economy_report, render_economy
    if factory is not None:
        core, user_id, today = factory()
    else:
        from core.config import Config
        from infrastructure.database import Database as CoreDatabase
        from system.composition import window_config_from
        config = Config.load()
        core = CoreDatabase(config.db_path)
        user_id = config.check_in_user_id or config.chaster_execution_wearer_user_id or config.owner_user_id
        today = window_config_from(config).local(now()).date()
    if not user_id:
        print("No wearer is configured.", file=out)
        return 3
    print(render_economy(*economy_report(core, user_id, today)), file=out)
    return 0


def lock_tasks_reader(config_factory, now):
    """For `setup check` (roadmap slice 6): () -> [(lock id, "on" | "review off" | "missing")] for the connected account's locked locks,
    or None when no Chaster account is connected. Read-only."""
    def read():
        directory, reader, user_id = config_factory()[:3]
        if not user_id:
            return None
        listing = directory.list_account_locks(user_id=user_id, now=now())
        ids = [l.lock_id for l in listing.wearer_locks + listing.keyholder_locks if l.status == "locked"]
        report = reader.read(user_id=user_id, lock_ids=ids, now=now()) if ids else None
        out = []
        for c in report.configurations if report else ():
            tasks = c.extension("tasks")
            pv = tasks.peer_verification if tasks else None
            out.append((c.lock_id, "missing" if tasks is None else "on" if pv is not None and pv.enabled is True else "review off"))
        return out
    return read


def run_setup(args, *, out, now, factory, domain_factory, review_factory=None, lock_tasks=None) -> int:
    from cli.setup import DOMAIN_TEXTS, named_trust_domains, render_report, setup_report
    if args.setup_command == "tasks":
        service = (review_factory or build_extension_review_service)()
        if args.apply:
            result = service.apply(actor=args.owner_id, lock_id=args.lock_id, plan_id=args.plan, confirmed=args.yes, add_tasks=True)
        else:
            result = service.preview(actor=args.owner_id, lock_id=args.lock_id, add_tasks=True)
        print(render_review(result, lock_id=args.lock_id, owner_id=args.owner_id), file=out)
        if result.outcome.value in ("planned", "already_on_target", "applied"):
            return 0
        return 3 if result.refused else 4
    config, core, model_ready = (factory or build_setup_context)()
    if args.setup_command == "check":
        print(render_report(setup_report(config, core, model_ready=model_ready, lock_tasks=lock_tasks)), file=out)
        return 0
    admin = (domain_factory or build_trust_domain_admin)()
    refusal = admin.authorize(args.owner_id)
    if refusal is not None:
        print(_DOMAIN_TEXT[refusal.value], file=out)
        return 3
    if not args.yes:
        print("This creates the Trust domains your configuration names, each with a consent record. Add --yes to do it.", file=out)
        return 3
    existing = {r["domain_id"] for r in admin.list_domains()}
    for name in named_trust_domains(config):
        if name in existing:
            print(f"{name}: already exists.", file=out)
            continue
        display, description = DOMAIN_TEXTS.get(name, (name.replace("_", " ").title(), f"The {name} Trust domain."))
        outcome = admin.create(actor=args.owner_id, domain_id=name, display_name=display, description=description, confirmed=True, now=now())
        print(f"{name}: {_DOMAIN_TEXT[outcome.value]}", file=out)
    return 0


def build_release_test_request():
    """(engine, owner_user_id, release_user_id) for `release-test-override`. The release user is chosen like the composition does."""
    from core.config import Config
    from infrastructure.database import Database as CoreDatabase
    from release_engine.service import ReleaseEngine
    from system.composition import window_config_from

    config = Config.load()
    core = CoreDatabase(config.db_path)
    engine = ReleaseEngine(config.db_path, core=core, window_config=window_config_from(config), min_offset_minutes=30, max_offset_minutes=210,
                           max_hold_hours=config.max_barrier_hold_hours)
    user = (getattr(config, "chaster_execution_wearer_user_id", None) or getattr(config, "check_in_user_id", None)
            or getattr(config, "owner_user_id", None))
    return engine, config.owner_user_id, user


def run_release_test_override(args, *, out, now, factory) -> int:
    import hmac
    engine, owner, user = (factory or build_release_test_request)()
    if not owner:
        print("Refused: OWNER_USER_ID is not configured.", file=out)
        return 3
    if not hmac.compare_digest(str(args.owner_id).encode("utf-8"), str(owner).encode("utf-8")):
        print("Refused: --owner-id must match OWNER_USER_ID.", file=out)
        return 3
    print("This files ONE test release: it spends one token and releases your lock despite supervision or a penalty window. The running bot "
          "carries it out only when Chaster confirms the barrier (locked, keyholder, frozen) in your free time, with execution on and the halt "
          "clear; an unused request expires after 6 hours. It never changes lock time.", file=out)
    if not args.yes:
        print("Refused: add --yes to file it.", file=out)
        return 3
    if not user:
        print("Refused: no release user is configured.", file=out)
        return 3
    request_id = engine.request_owner_test(user_id=user, now=now())
    if request_id is None:
        print("Nothing to do: a test release is already pending.", file=out)
        return 3
    print(f"Filed. [request={request_id}]", file=out)
    return 0


def run_toy_test(args, *, out) -> int:
    """Owner, 2026-11-16 (P6 groundwork): one short, capped buzz through Intiface Central on this PC. Nothing else; never from the bot."""
    if not args.yes:
        out.write("Add --yes to run it: the toy will vibrate.\n")
        return 2
    import asyncio
    import aiohttp
    from toy_control.client import IntifaceClient, ToyError, run_test

    async def go() -> bool:
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(args.url) as ws:
                async def recv() -> str:
                    msg = await ws.receive()
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        raise ToyError("the connection closed")
                    return msg.data
                return await run_test(IntifaceClient(ws.send_str, recv), level=args.level, seconds=args.seconds,
                                      say=lambda text: out.write(text + "\n"))

    try:
        return 0 if asyncio.run(go()) else 1
    except (aiohttp.ClientError, OSError) as exc:
        out.write(f"Could not reach Intiface Central at {args.url} ({exc.__class__.__name__}). Is it running with the server started?\n")
        return 1
    except ToyError as exc:
        out.write(f"Intiface answered with an error: {exc}\n")
        return 1


def run_obedience_extra(args, *, out, now) -> int:
    """Owner, 2026-11-15: ONE extra erotic obedience task today at --at (local HH:MM), beside the day's own task (obedience.plan_extra_task)."""
    import hmac
    from datetime import datetime as _dt
    from datetime import time as _time

    from core.config import Config
    from infrastructure.database import Database as CoreDatabase
    from obedience.service import plan_extra_task
    from system.composition import window_config_from

    config = Config.load()
    owner = getattr(config, "owner_user_id", None)
    if not owner or not hmac.compare_digest(str(args.owner_id).encode("utf-8"), str(owner).encode("utf-8")):
        print("Refused: --owner-id must match OWNER_USER_ID.", file=out)
        return 3
    try:
        at = _dt.strptime(args.at, "%H:%M").time()
    except ValueError:
        print("Refused: --at must be HH:MM (your local time).", file=out)
        return 3
    core = CoreDatabase(config.db_path)
    cfg = window_config_from(config)
    current = now()
    day = cfg.local(current).date()
    planned = cfg.to_utc(day, _time(at.hour, at.minute))
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT user_id FROM obedience_tasks ORDER BY created_at DESC LIMIT 1")
    if row is None:
        print("Refused: no obedience task was ever given, so there is no wearer to task.", file=out)
        return 3
    print(f"This files ONE extra obedience task for today ({day.isoformat()}) at {args.at}: the usual \"Are you alone right now?\", a Chaster task "
          "once its task slot is free, photo and community review, the usual consequences. Skipped without consequence if "
          + ("the day ends first (it may run in quiet hours, once)." if getattr(args, "anytime", False) else "your free time ends first."),
          file=out)
    if not args.yes:
        print("Refused: add --yes to file it.", file=out)
        return 3
    if planned < current:
        planned = current
    ident = plan_extra_task(core, row["user_id"], day, planned, current, anytime=bool(getattr(args, "anytime", False)))
    if ident is None:
        print("Nothing to do: an extra task already exists for today.", file=out)
        return 3
    print(f"Filed. [task={ident}]", file=out)
    return 0


def _owner_core(args, out):
    import hmac

    from core.config import Config
    from infrastructure.database import Database as CoreDatabase

    config = Config.load()
    owner = getattr(config, "owner_user_id", None)
    if not owner or not hmac.compare_digest(str(args.owner_id).encode("utf-8"), str(owner).encode("utf-8")):
        print("Refused: --owner-id must match OWNER_USER_ID.", file=out)
        return None, None
    return config, CoreDatabase(config.db_path)


def _cli_review(config, core, *, command: str, detail: str, now) -> None:
    """Owner, 2026-11-30 ("Raise a Claude review"): a command that clears a consequence raises a finding for Claude's review; unless Claude
    confirms it was its own action (`tamper-review --confirm`) within 48 h, it counts as SYSTEM_TAMPERING. Never stops the command."""
    import uuid as _uuid
    try:
        from infractions.signals import InfractionSignals, SignalKind
        signals = InfractionSignals(config.db_path, core=core, excuses=None, judge=None, register_incident=lambda s, n: None,
                                    confirm_incident=lambda *a: None)
        signals.raise_signal(user_id=config.owner_user_id, kind=SignalKind.TAMPERING, subject_id=f"cli:{command}:{_uuid.uuid4()}",
                             trust_domain=getattr(config, "honesty_trust_domain", None) or "honesty", now=now,
                             detail=f"An owner command cleared a consequence: {detail}", wearer_text="", facts=f"Owner CLI `{command}`: {detail}")
    except Exception:
        import logging
        logging.getLogger("ai_coach_keyholder.cli").exception("The finding for Claude's review could not be raised for `%s` (%s).", command, detail)


def run_claude_note(args, *, out, now, sources=None) -> int:
    """Owner, 2026-12-01 ("I want you to do those things (planning, judging, pattern analysis) ... I want you to do this on your own whenever
    you can"): Claude's evening review speaks to him through the bot. A message only: it changes no state and decides nothing. Owner id, --yes.
    D207 (owner, 2026-12-14: "yes, send it"): with `--tenant` it goes to that wearer in the keyholder's voice, not as "From Claude"."""
    if getattr(args, "tenant", None) and args.tenant != "tenant_0":
        return _note_to_wearer(args, out=out, now=now, sources=sources)
    config, core = _owner_core(args, out)
    if core is None:
        return 3
    text = (args.text or "").strip()
    if not text:
        print("Refused: --text is empty.", file=out)
        return 3
    if not args.yes:
        print("Refused: add --yes to send it.", file=out)
        return 3
    import uuid as _uuid

    from infrastructure.database import apply_transition
    from notifications.queue import enqueue_in_transaction
    at, about = now(), getattr(args, "about_wearer", False)
    sent = apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=config.owner_user_id, kind="wearer" if about else CLAUDE_NOTE_KIND,
                                                                              dedupe_key=f"claude:note:{_uuid.uuid4()}", text=text, now=at))
    if not sent:
        print("Not sent: he is unlocked and wants to be left alone until he locks again (D310). Don't send it another way; put it in the "
              "journal. Only a note about another wearer who needs him may go: --about-wearer.", file=out)
        return 3
    print("Queued: the bot sends it on its next pass.", file=out)
    return 0


CLAUDE_NOTE_KIND = "claude_coach"
WEARER_NOTE_KIND = "settings"


def _note_to_wearer(args, *, out, now, sources=None) -> int:
    """D207: one message to another wearer, written as the keyholder; the owner must have approved its wording."""
    text = (args.text or "").strip()
    if not text or not args.yes:
        print("Refused: give a --text and --yes.", file=out)
        return 3
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, user, label = found
    import uuid as _uuid

    from infrastructure.database import apply_transition
    from notifications.queue import enqueue_in_transaction
    at = now()
    apply_transition(db, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=user, kind=WEARER_NOTE_KIND,
                                                                     dedupe_key=f"owner:note:{_uuid.uuid4()}", text=text, now=at))
    print(f"{label}: queued; the bot sends it on its next pass.", file=out)
    return 0


def run_claude(args, *, out, now) -> int:
    """Owner, 2026-12-01 ("something like an api"): Claude's tools. `status` and `commands` are read-only; `run` queues one command for the
    running bot (claude_ops/service.py), owner id, a reason and --yes."""
    config, core = _owner_core(args, out)
    if core is None:
        return 3
    from claude_ops.service import COMMANDS, enqueue, get_recent_commands
    if args.claude_command == "help" or args.claude_command is None:
        for c in COMMANDS.values():
            print(f"{c.name} {' '.join(f'--arg {a}=...' for a in c.args)}\n  {c.help}" + ("  [raises a Claude review]" if c.clears else ""), file=out)
        return 0
    if args.claude_command == "commands":
        for r in get_recent_commands(core, args.limit):
            print(f"{r['created_at']}  {r['command']}  {r['status']}  {r['args_json']}\n  why: {r['reason']}\n  result: {r['result'] or '-'}", file=out)
        return 0
    if args.claude_command == "status":
        print(_claude_status(core, config, now()), file=out)
        return 0
    pairs = {}
    for item in args.arg or []:
        key, sep, value = item.partition("=")
        if not sep:
            print(f"Refused: --arg must be key=value, got {item!r}.", file=out)
            return 3
        pairs[key.strip()] = value
    if not args.yes:
        print("Refused: add --yes to queue it.", file=out)
        return 3
    try:
        cid = enqueue(core, command=args.name, args=pairs, reason=args.reason or "", now=now())
    except ValueError as exc:
        print(f"Refused: {exc}.", file=out)
        return 3
    print(f"Queued {args.name} ({cid}); the bot carries it out within a minute. See `claude commands`.", file=out)
    return 0


def _claude_status(core, config, at) -> str:
    """Read-only: what is open right now, with the ids the commands take. Never the release time, never a secret."""
    lines = []
    with core.transaction() as tx:
        def q(sql, params=()):
            return [dict(r) for r in tx.fetch_all(sql, params)]
        for w in q("SELECT id, status, base_duration_hours, extensions_hours, accumulated_active_hours, active_period_started_at, created_at, "
                   "recovery_credits_earned_hours FROM penalty_windows WHERE status IN ('active', 'frozen')"):
            running = 0.0
            if w["status"] == "active" and w["active_period_started_at"]:
                from infrastructure.time_format import parse_iso
                running = (at - parse_iso(w["active_period_started_at"])).total_seconds() / 3600
            lines.append(f"Penalty Window {w['id']} {w['status']} since {w['created_at']}: about {w['accumulated_active_hours'] + running:.1f} of "
                         f"{w['base_duration_hours'] + w['extensions_hours']:.1f} active h, {w['recovery_credits_earned_hours']:.1f} h earned off")
        lines.append("Open tasks:")
        for t in q("SELECT id, local_date, catalog_key, status, deadline FROM obedience_tasks WHERE status IN ('planned', 'asking', 'assigned', 'submitted') "
                   "ORDER BY local_date"):
            lines.append(f"  {t['id']}  {t['local_date']}  {t['catalog_key']}  {t['status']}  due {t['deadline'] or '-'}")
        lines.append("Open findings:")
        for s in q("SELECT id, kind, status, created_at, review_after, confirm_after, explanation FROM infraction_signals "
                   "WHERE status IN ('waiting', 'judging', 'decided', 'open', 'offered') ORDER BY created_at"):
            lines.append(f"  {s['id']}  {s['kind']}  {s['status']}  raised {s['created_at']}  "
                         f"{'counts at ' + str(s['confirm_after']) if s['status'] == 'decided' else 'answer by ' + str(s['review_after'])}"
                         + (f"\n    his answer: {s['explanation']}" if s['explanation'] else ""))
        lines.append("Open lines:")
        for l in q("SELECT id, required, done, status, task_id, created_at FROM line_assignments WHERE status = 'open'"):
            lines.append(f"  {l['id']}  {l['required']} lines  {'in Chaster' if l['task_id'] else 'not in Chaster'}  since {l['created_at']}")
        lines.append("Training (last 10 days and planned):")
        for t in q("SELECT local_date, session_key, makeup_of FROM training_sessions WHERE local_date >= date('now', '-10 days') ORDER BY local_date"):
            lines.append(f"  {t['local_date']}  {t['session_key']}" + (f"  (make-up of {t['makeup_of']})" if t['makeup_of'] else ""))
        lines.append("Sleep (last 7 nights):")
        for n in q("SELECT night_date, asleep_hours, apple_score FROM health_sleep WHERE night_date >= date('now', '-7 days') ORDER BY night_date"):
            hours = f"{n['asleep_hours']:.1f} h asleep" if n['asleep_hours'] is not None else "hours not shown"
            lines.append(f"  night to {n['night_date']}: {hours}" + (f", Sleep Score {n['apple_score']}" if n['apple_score'] is not None else ""))
        bal = tx.fetch_one("SELECT COALESCE(SUM(delta), 0) AS b FROM token_ledger")
        lines.append(f"Token balance: {bal['b']}")
    return "\n".join(lines)


def run_penalty_window_end(args, *, out, now) -> int:
    """Owner, 2026-11-29: ends the running Penalty Window now (manual termination). Owner only, --yes, a reason; never a DM or a model."""
    config, core = _owner_core(args, out)
    if core is None:
        return 3
    if not args.yes:
        print("Refused: add --yes to end the Penalty Window.", file=out)
        return 3
    from system.penalty_policy import make_penalty_engine
    window_id = make_penalty_engine(core).terminate(reason=args.reason, now=now())
    if window_id is None:
        print("No Penalty Window is running.", file=out)
        return 3
    print(f"Ended: Penalty Window {window_id} (manual termination: {args.reason}).", file=out)
    _cli_review(config, core, command="penalty-window-end", detail=f"Penalty Window {window_id} ended ({args.reason}).", now=now())
    return 0


def run_supervision_end(args, *, out, now) -> int:
    """D209 (owner, 2026-12-15: "yes, build it"): ends a running supervision that no new bad piece started. Owner only, a reason, --yes;
    raises a Claude review like every command that clears a consequence."""
    config, core = _owner_core(args, out)
    if core is None:
        return 3
    if not args.reason or not args.yes:
        print("Refused: give a --reason and --yes.", file=out)
        return 3
    from supervision.repository import SupervisionService
    if not SupervisionService(config.db_path, core=core).end_now(args.domain, now=now(), reason=args.reason):
        print(f"Nothing changed: {args.domain} is not under supervision.", file=out)
        return 3
    print(f"Ended: supervision of {args.domain} ({args.reason}).", file=out)
    _cli_review(config, core, command="supervision-end", detail=f"supervision of {args.domain} ended ({args.reason}).", now=now())
    return 0


def run_incident_withdraw(args, *, out, now, sources=None) -> int:
    """Owner, 2026-11-29: withdraws a confirmed incident (its Trust weight back, its warning and lines dropped). Owner only, --yes. D201: `--tenant`
    for another wearer's."""
    if getattr(args, "tenant", None) and args.tenant != "tenant_0":
        if not args.yes:
            print("Refused: add --yes to withdraw the incident.", file=out)
            return 3
        found = _wearer_db(args, out, sources)
        if found is None:
            return 3
        db, _user, label = found
        from trust_manager.repository import TrustManager
        if not TrustManager(db.db_path, core=db).withdraw_incident(args.incident_id, reason=args.reason, now=now()):
            print("Nothing withdrawn: no confirmed incident with that id, or it was already withdrawn.", file=out)
            return 3
        print(f"{label}: withdrawn: incident {args.incident_id} ({args.reason}).", file=out)
        return 0
    config, core = _owner_core(args, out)
    if core is None:
        return 3
    if not args.yes:
        print("Refused: add --yes to withdraw the incident.", file=out)
        return 3
    from trust_manager.repository import TrustManager
    if not TrustManager(config.db_path, core=core).withdraw_incident(args.incident_id, reason=args.reason, now=now()):
        print("Nothing withdrawn: no confirmed incident with that id, or it was already withdrawn.", file=out)
        return 3
    print(f"Withdrawn: incident {args.incident_id} ({args.reason}).", file=out)
    _cli_review(config, core, command="incident-withdraw", detail=f"incident {args.incident_id} withdrawn ({args.reason}).", now=now())
    return 0


def _print_findings(rows, out, *, who: str = "His") -> None:
    for r in rows:
        print(f"{r['id']}  {r['kind']}{' / ' + r['claude_review'] if r['claude_review'] else ''}  {r['status']}  raised {r['created_at']}  "
              f"review by {r['review_after'] if r['status'] != 'decided' else r['confirm_after']}\n  {r['detail']}\n  {r['facts']}"
              + (f"\n  {who} answer: {r['explanation']}" if r['explanation'] else "") + (f"\n  {who} appeal: {r['appeal']}" if r['appeal'] else ""),
              file=out)


def run_tamper_review(args, *, out, now, sources=None) -> int:
    """Owner, 2026-11-30 ("Claude reviews, 48 h"): Claude's review of tamper findings. Without --signal-id: lists the open ones (read-only).
    With it: --confirm (Claude's own work or a mistake: never counts) or --reject (counts in two hours), a --reason, and --yes."""
    config, core = _owner_core(args, out)
    if core is None:
        return 3
    from infrastructure.database import Database as CoreDatabase
    from infractions.signals import get_open_tamper_findings
    # D151 (owner, 2026-12-08: "Yes for both"): every managed wearer's open reviews too, read-only from their own database, under their
    # tenant id; `--tenant <id>` acts on one of theirs in THAT database (default tenant_0, his own). `sources`: build_idea_sources.
    tenant = getattr(args, "tenant", None) or "tenant_0"

    def tenant_dbs() -> list:
        try:
            _owner, found = (sources or build_idea_sources)()
        except Exception as exc:
            print(f"Other wearers could not be read ({exc.__class__.__name__}); only your own findings are listed.", file=out)
            return []
        return [(label, path) for label, path in found if label != "tenant_0"]

    if not args.signal_id:
        rows = get_open_tamper_findings(core)
        if not rows:
            print("No open tamper findings.", file=out)
        _print_findings(rows, out)
        for label, path in tenant_dbs():
            if not Path(path).exists():
                continue
            try:
                theirs = get_open_tamper_findings(CoreDatabase(path))
            except Exception as exc:
                print(f"{label}: its findings could not be read ({exc.__class__.__name__}).", file=out)
                continue
            if theirs:
                print(f"\n{label} (another wearer; act with --tenant {label}):", file=out)
                _print_findings(theirs, out, who="Their")
        return 0
    if args.confirm == args.reject or not args.reason or not args.yes:
        print("Refused: give exactly one of --confirm / --reject, a --reason, and --yes.", file=out)
        return 3
    db_path = config.db_path
    if tenant != "tenant_0":
        match = [path for label, path in tenant_dbs() if label == tenant]
        if not match or not Path(match[0]).exists():
            print(f"Refused: no managed wearer database for {tenant}.", file=out)
            return 3
        db_path, core = match[0], CoreDatabase(match[0])
    from infractions.signals import InfractionSignals
    signals = InfractionSignals(db_path, core=core, excuses=None, judge=None, register_incident=lambda s, n: None,
                                confirm_incident=lambda *a: None)
    done = signals.review_by_claude(args.signal_id, confirmed=args.confirm, reason=args.reason, now=now())
    if done is None:
        print("Nothing changed: no open tamper finding with that id.", file=out)
        return 3
    print(f"Tamper finding {args.signal_id}{'' if tenant == 'tenant_0' else ' of ' + tenant}: {done} ({args.reason}).", file=out)
    return 0


def _wearer_db(args, out, sources=None):
    """D187: (database, wearer's user id, label) of `--tenant` (default: his own), or None after printing why. Owner id checked."""
    config, core = _owner_core(args, out)
    if core is None:
        return None
    tenant = getattr(args, "tenant", None) or "tenant_0"
    if tenant == "tenant_0":
        user = getattr(config, "check_in_user_id", None) or config.owner_user_id
        return core, user, tenant
    from infrastructure.database import Database as CoreDatabase
    try:
        _owner, found = (sources or build_idea_sources)()
    except Exception as exc:
        print(f"Refused: the other wearers could not be read ({exc.__class__.__name__}).", file=out)
        return None
    match = [path for label, path in found if label == tenant]
    if not match or not Path(match[0]).exists():
        print(f"Refused: no managed wearer database for {tenant}.", file=out)
        return None
    db = CoreDatabase(match[0])
    with db.transaction() as tx:
        users = [r["user_id"] for r in tx.fetch_all("SELECT DISTINCT user_id FROM check_ins")]
    if len(users) != 1:
        print(f"Refused: {tenant} has {len(users)} wearers with check-ins; expected one.", file=out)
        return None
    return db, users[0], tenant


def run_check_in_excuse(args, *, out, now, sources=None) -> int:
    """D187 (owner, 2026-12-12): a missed check-in that should not count is excused; its Trust comes back and its day is evaluated again."""
    if not args.reason or not args.yes:
        print("Refused: give a --reason and --yes.", file=out)
        return 3
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, user, label = found
    from supervision.checkins import excuse_missed_check_in
    day = excuse_missed_check_in(db, user_id=user, check_in_id=args.check_in, reason=args.reason, now=now())
    if day is None:
        print("Nothing changed: no missed check-in with that id.", file=out)
        return 3
    print(f"{label}: the missed check-in of {day} is excused ({args.reason}). Its Trust comes back and the day is evaluated again in the next cycle.", file=out)
    return 0


def run_day_paused(args, *, out, now, sources=None) -> int:
    """D268 (owner, 2026-12-22: "honour what the bot told me"): the newest evaluated day becomes a paused day (streaks back, no progress)."""
    from datetime import date
    if not args.reason or not args.yes:
        print("Refused: give a --reason and --yes.", file=out)
        return 3
    try:
        day = date.fromisoformat(args.date)
    except ValueError:
        print("Refused: --date is YYYY-MM-DD.", file=out)
        return 3
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, user, label = found
    from system.daily_evaluation import correct_days_as_paused
    if not correct_days_as_paused(db, user, [day], reason=args.reason, now=now(), tell=args.tell):
        print("Nothing changed: only the newest evaluated day, not paused yet and without a token earned, can be corrected.", file=out)
        return 3
    print(f"{label}: {day} is a paused day now ({args.reason}). Lines it had added come off in the next cycle.", file=out)
    return 0


def run_day_credit(args, *, out, now, sources=None) -> int:
    """D283 (owner, 2026-12-23): progress the newest evaluated day lost through the bot's own mistake is added back."""
    from datetime import date
    from decimal import Decimal, InvalidOperation
    if not args.reason or not args.yes:
        print("Refused: give a --reason and --yes.", file=out)
        return 3
    try:
        day, amount = date.fromisoformat(args.date), Decimal(args.amount)
    except (ValueError, InvalidOperation):
        print("Refused: --date is YYYY-MM-DD and --amount is a number, like 0.05.", file=out)
        return 3
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, user, label = found
    from system.daily_evaluation import credit_day
    pool = credit_day(db, user, day, amount, reason=args.reason, now=now())
    if pool is None:
        print("Nothing changed: only the newest evaluated day, not paused, once, and with more than 0 and at most 1.", file=out)
        return 3
    print(f"{label}: {amount} of a token added back for {day}; {pool} collected now ({args.reason}).", file=out)
    return 0


def run_morning_due(args, *, out, now, sources=None) -> int:
    """D271 (owner, 2026-12-22): another wearer's own workday deadline of the morning report. Applies from the bot's next start."""
    if not args.yes or getattr(args, "tenant", None) in (None, "tenant_0"):
        print("Refused: give another wearer's --tenant and --yes.", file=out)
        return 3
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, _user, label = found
    from system.wearer_locale import WearerLocaleStore
    try:
        WearerLocaleStore(db).set_morning_due_workday(args.at, now=now())
    except ValueError as exc:
        print(f"Refused: {exc}.", file=out)
        return 3
    print(f"{label}: the morning report is due by {args.at} on workdays, from the bot's next start.", file=out)
    return 0


def run_morning_only(args, *, out, now, sources=None) -> int:
    """D327 (owner, 2026-12-30): another wearer has the morning report and no check-ins at random times. Applies in the next cycle."""
    if not args.yes or getattr(args, "tenant", None) in (None, "tenant_0"):
        print("Refused: give another wearer's --tenant and --yes.", file=out)
        return 3
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, _user, label = found
    from system.wearer_locale import WearerLocaleStore
    WearerLocaleStore(db).set_morning_only(not args.off, now=now())
    print(f"{label}: " + ("check-ins at random times are back." if args.off else "only the morning report is asked, nothing at random times."), file=out)
    return 0


def run_check_in_time(args, *, out, now, sources=None) -> int:
    """D218 (owner, 2026-12-17: "give him 3 hours"): another wearer's own time to answer a check-in. Applies from the bot's next start."""
    if not args.yes or getattr(args, "tenant", None) in (None, "tenant_0"):
        print("Refused: give another wearer's --tenant and --yes (your own time is CHECKIN_RESPONSE_TIMEOUT_MINUTES).", file=out)
        return 3
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, _user, label = found
    from system.wearer_locale import WearerLocaleStore
    try:
        WearerLocaleStore(db).set_check_in_answer_minutes(args.minutes, now=now())
    except ValueError as exc:
        print(f"Refused: {exc}.", file=out)
        return 3
    print(f"{label}: {args.minutes} minutes to answer a check-in, from the bot's next start.", file=out)
    return 0


def run_finding_withdraw(args, *, out, now, sources=None) -> int:
    """D201 (owner, 2026-12-14: "Yes, do all of suggested"): an open finding of a wearer that should not count closes without consequence; they are
    told why (`--reason`, whole sentences, written to them)."""
    if not args.reason or not args.yes:
        print("Refused: give a --reason and --yes.", file=out)
        return 3
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, _user, label = found
    from infractions.signals import withdraw_finding
    if not withdraw_finding(db, args.signal_id, reason=args.reason, now=now()):
        print("Nothing changed: no open finding with that id.", file=out)
        return 3
    print(f"{label}: finding {args.signal_id} withdrawn; they are told: {args.reason}", file=out)
    return 0


def run_school_holidays(args, *, out, now, sources=None) -> int:
    """D281 (owner, 2026-12-23): the weekdays of a wearer's school holidays count as free days, at once."""
    from datetime import date as _date
    try:
        first, last = _date.fromisoformat(args.first), _date.fromisoformat(args.last)
    except ValueError:
        first = last = None
    if first is None or last < first or not args.yes:
        print("Refused: give --first and --last as YYYY-MM-DD, and --yes.", file=out)
        return 3
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, user, label = found
    from schedule_settings.service import add_holidays
    add_holidays(db, user_id=user, first=first, last=last, now=now())
    print(f"{label}: {first} to {last} are free days; the running bot reads it within a minute.", file=out)
    return 0


def run_release_refund(args, *, out, now, sources=None) -> int:
    """D279: the token of a release the wearer could not use comes back. Nothing is sent."""
    if not args.reason or not args.yes:
        print("Refused: give a --reason and --yes.", file=out)
        return 3
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, _user, label = found
    from release_engine.service import refund_release
    if refund_release(db, release_id=args.release_id, reason=args.reason, now=now()) is None:
        print("Nothing changed: no release with that id, or its token is back already.", file=out)
        return 3
    print(f"{label}: the token of release {args.release_id} is back; nothing was sent.", file=out)
    return 0


def run_notice_withdraw(args, *, out, now, sources=None) -> int:
    """D278 (live, 2026-12-23: a wrong late reply waited for a wearer's morning): a notice that has not gone out yet is taken back; nothing is sent.
    Without `--key` it lists what waits."""
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, _user, label = found
    if not args.key:
        with db.transaction() as tx:
            rows = tx.fetch_all("SELECT dedupe_key, kind, text FROM notifications WHERE status = 'pending' AND attempts = 0 ORDER BY created_at")
        for r in rows:
            print(f"{r['dedupe_key']}  [{r['kind']}]  {' '.join(r['text'].split())[:200]}", file=out)
        print(f"{label}: {len(rows)} waiting.", file=out)
        return 0
    if not args.reason or not args.yes:
        print("Refused: give a --reason and --yes.", file=out)
        return 3
    from infrastructure.database import apply_transition
    from infrastructure.decision_log import decision
    from notifications.queue import withdraw_in_transaction
    if not apply_transition(db, write=lambda tx, _s: withdraw_in_transaction(tx, args.key)):
        print("Nothing changed: no waiting notice with that key.", file=out)
        return 3
    decision("notifications", "A waiting notice was taken back by hand.", key=args.key, reason=args.reason)
    print(f"{label}: {args.key} taken back; nothing was sent.", file=out)
    return 0


def run_release_to_partner(args, *, out, now, sources=None) -> int:
    """D201: an opened release becomes that weekend's free partner opening (3 hours from its opening) and its token comes back."""
    if not args.reason or not args.yes:
        print("Refused: give a --reason and --yes.", file=out)
        return 3
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, _user, label = found
    from exemptions.service import release_to_partner
    ends = release_to_partner(db, args.exemption_id, now=now())
    if ends is None:
        print("Nothing changed: no opened release with that id, or it is already a partner opening.", file=out)
        return 3
    print(f"{label}: release {args.exemption_id} is now the free weekend opening, ending {ends.isoformat()}; its token is back ({args.reason}).", file=out)
    return 0


def run_check_in_window(args, *, out, now, sources=None) -> int:
    """D187 (owner, 2026-12-12): a wearer's own check-in hours, local HH:MM (`--clear` removes them)."""
    from datetime import time as _time
    if not args.reason or not args.yes or (args.clear == bool(args.starts or args.ends)):
        print("Refused: give --from and --to (or --clear), a --reason and --yes.", file=out)
        return 3
    found = _wearer_db(args, out, sources)
    if found is None:
        return 3
    db, user, label = found
    from supervision.check_in_window import set_check_in_window
    try:
        starts, ends = (None, None) if args.clear else (_time.fromisoformat(args.starts), _time.fromisoformat(args.ends))
        set_check_in_window(db, user, starts, ends, reason=args.reason, now=now())
    except ValueError as exc:
        print(f"Refused: {exc}", file=out)
        return 3
    print(f"{label}: " + ("their own check-in hours are removed." if args.clear else f"check-ins go out between {args.starts} and {args.ends} their time."), file=out)
    return 0


def run_obedience_credit(args, *, out, now) -> int:
    import hmac

    from core.config import Config
    from infrastructure.database import Database as CoreDatabase
    from obedience.service import credit_training

    config = Config.load()
    owner = getattr(config, "owner_user_id", None)
    if not owner or not hmac.compare_digest(str(args.owner_id).encode("utf-8"), str(owner).encode("utf-8")):
        print("Refused: --owner-id must match OWNER_USER_ID.", file=out)
        return 3
    core = CoreDatabase(config.db_path)
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT user_id FROM obedience_tasks ORDER BY created_at DESC LIMIT 1")
    if row is None or not credit_training(core, row["user_id"], args.date, now()):
        print("Nothing to credit: no training session that day was cancelled by a wear exemption.", file=out)
        return 3
    print(f"Credited: the training session of {args.date} counts as verified.", file=out)
    _cli_review(config, core, command="obedience-credit-training", detail=f"the training session of {args.date} credited as verified.", now=now())
    return 0


def build_trust_domain_admin():
    from core.config import Config
    from trust_manager.domain_admin import TrustDomainAdmin

    config = Config.load()
    return TrustDomainAdmin(config.db_path, owner_user_id=config.owner_user_id)


_DOMAIN_TEXT = {
    "created": "Created.",
    "owner_not_configured": "Refused: OWNER_USER_ID is not configured.",
    "not_owner": "Refused: that identity is not the owner.",
    "not_confirmed": "Refused: add --yes to create the domain (the text above is what you consent to).",
    "invalid_input": "Refused: a domain id is 2-32 characters of a-z, 0-9 and '_' starting with a letter; name and description 1-200 characters.",
    "already_exists": "Nothing to do: that Trust domain already exists.",
    "reset": "Reset.",
    "not_found": "Refused: no such Trust domain.",
}


def build_escalation_decisions():
    """Phase J2: (decisions, core) for `check-in-escalations` and `penalty-status` (local database only)."""
    from core.config import Config
    from infrastructure.database import Database as CoreDatabase
    from supervision.escalation import EscalationDecisions
    from trust_manager.models import ConfirmationSource, IncidentConfirmation
    from trust_manager.repository import TrustManager

    config = Config.load()
    core = CoreDatabase(config.db_path)
    trust = TrustManager(config.db_path, core=core)
    return EscalationDecisions(config.db_path, core=core, owner_user_id=config.owner_user_id,
                               confirm_incident=lambda incident_id, evidence, at: trust.confirm_incident(
                                   incident_id, new_confirmation=IncidentConfirmation.CONFIRMED, source=ConfirmationSource.KEYHOLDER_REVIEW,
                                   evidence_description=evidence, now=at)), core


_ESCALATION_TEXT = {
    "confirmed": "Confirmed: the Incident is CONFIRMED (keyholder review); the Penalty Engine now resolves it as a Warning or a Penalty Window.",
    "dismissed": "Dismissed: the Incident stays UNCONFIRMED for good and never counts.",
    "owner_not_configured": "Refused: OWNER_USER_ID is not configured.",
    "not_owner": "Refused: that identity is not the owner.",
    "not_confirmed": "Refused: add --yes to record this decision.",
    "not_found": "No check-in escalation has that incident id.",
    "already_decided": "Nothing to do: that escalation was already decided.",
    "failed": "Failed: the Incident could not be confirmed; nothing was recorded.",
}


def render_penalty_status(core) -> str:
    """Ids, enum codes and timestamps only."""
    with core.transaction() as tx:
        holds = tx.fetch_all("SELECT * FROM penalty_holds ORDER BY started_at DESC LIMIT 10")
        intents = tx.fetch_all("SELECT * FROM penalty_barrier_intents ORDER BY created_at DESC, rowid DESC LIMIT 20")
    active = sum(1 for h in holds if h["released_at"] is None)
    lines = [f"Token redemption: {'BLOCKED by a Penalty Window' if active else 'not blocked by a Penalty Window'}"]
    lines += [f"  window {h['penalty_window_id']}  started {h['started_at']}  released {h['released_at'] or '-'}  raised freeze: "
              f"{'yes' if h['raised_freeze'] else 'no'}" for h in holds]
    lines.append("Barrier queue:" if intents else "Barrier queue: empty")
    lines += [f"  {i['created_at']}  {i['action']:<8}  {i['reason']:<17}  {i['status']:<12}  {i['detail'] or ''}" for i in intents]
    return "\n".join(lines)


_PEER_TEXT = {
    "confirmed": "Confirmed: the Incident is now CONFIRMED (keyholder review) and counts like any confirmed Incident.",
    "dismissed": "Dismissed: the Incident stays UNCONFIRMED for good and never counts.",
    "owner_not_configured": "Refused: OWNER_USER_ID is not configured.",
    "not_owner": "Refused: that identity is not the owner.",
    "not_confirmed": "Refused: add --yes to record this decision.",
    "not_found": "No community review Incident has that id (see: python -m cli peer-reviews list --owner-id <id>).",
    "already_decided": "Nothing to do: that Incident was already decided.",
    "failed": "Failed: the Incident could not be confirmed; nothing was recorded.",
}


def render_peer_reviews(rows) -> str:
    """Ids, enum statuses and vote counts only (no task text, no codes, no image keys)."""
    if not rows:
        return "No community review results recorded."
    lines = []
    for r in rows:
        votes = f"{'?' if r.verified_votes is None else r.verified_votes}/{'?' if r.rejected_votes is None else r.rejected_votes}"
        if r.incident_id is None:
            state = "-"
        elif r.owner_decision:
            state = f"incident {r.incident_id} {r.owner_decision.upper()}"
        elif r.incident_registered:
            state = f"incident {r.incident_id} UNCONFIRMED, awaiting your decision" + ("" if r.notified else " (not yet notified)")
        else:
            state = f"incident {r.incident_id} being recorded"
        lines.append(f"{r.first_seen_at}  lock {r.lock_id}  {r.source:<20}  {r.status:<8}  votes {votes:<7}  {state}")
    return "\n".join(lines)


_ADMIN_TEXT = {
    "done": "Done.",
    "owner_not_configured": "Refused: OWNER_USER_ID is not configured.",
    "not_owner": "Refused: that identity is not the owner.",
    "not_confirmed": "Refused: add --yes to confirm.",
    "not_found": "No such tenant, or it is not in a state this action applies to.",
    "cap_reached": "Refused: the tenant cap is reached.",
    "refused": "Refused: that Discord id already belongs to a tenant.",
    "invalid": "Refused: invalid input (a Discord id is 5-25 digits; a name is 1-64 characters).",
    "wearer_halt": "Refused: the wearer halted their own execution; only the wearer can clear it (`resume` in their DM).",
}


def build_tenant_admin():
    """The real wiring of the owner tenant administration (tests inject their own)."""
    from core.config import Config
    from infrastructure.clock import SystemClock
    from infrastructure.database import Database as CoreDatabase
    from tenancy.admin import TenantAdmin
    from tenancy.services import open_platform_services

    config = Config.load()
    clock = SystemClock()
    services = open_platform_services(
        platform_db_path=config.platform_db_path or (config.db_path.parent / "platform.sqlite"), main_db_path=config.db_path,
        main_core=CoreDatabase(config.db_path), owner_user_id=config.owner_user_id, clock=clock, cap=config.tenant_cap)
    return TenantAdmin(registry=services.registry, halt=services.halt, owner_user_id=config.owner_user_id, clock=clock), services


_PAIR_TEXT = {
    "paired_awaiting_wearer": "Paired. The wearer must now send `confirm lock` in their DM before anything can act on it.",
    "paired_confirmed": "Paired and confirmed (the wearer's own connected Chaster account is this lock's wearer).",
    "not_a_tenant": "Refused: not an active tenant (tenant zero is never paired this way).",
    "unavailable": "Refused: the keyholder search could not be done (check the keyholder connection and its `keyholder` scope).",
    "not_managed": "Refused: that lock is not a locked lock held by the bot's keyholder account.",
    "already_paired_elsewhere": "Refused: that lock or that Chaster account is already paired with another tenant.",
    "invalid": "Refused: invalid lock id.",
    "someone_elses": "Refused: this wearer joined from another Chaster account than the one wearing that lock.",
}


def build_pairing_service(services):
    """The real lock-pairing wiring (tests inject their own)."""
    from chaster.lock_client import ChasterLockClient
    from chaster.oauth_client import ChasterOAuthClient
    from chaster.repository import ChasterConnectionRepository
    from chaster.token_encryptor import TokenEncryptor
    from chaster.token_manager import ChasterTokenManager
    from core.config import Config
    from infrastructure.clock import SystemClock
    from infrastructure.database import Database as CoreDatabase
    from system.lock_pairing import LockPairingService, wearer_account_lookup

    config = Config.load()
    if not (config.chaster_token_encryption_key and config.chaster_client_id and config.chaster_client_secret
            and config.chaster_redirect_uri and config.chaster_execution_keyholder_user_id):
        raise SystemExit("Chaster is not fully configured (token key, client id/secret, redirect URI and CHASTER_EXECUTION_KEYHOLDER_USER_ID).")
    connections = ChasterConnectionRepository(config.db_path, core=CoreDatabase(config.db_path),
                                              encryptor=TokenEncryptor(config.chaster_token_encryption_key))
    oauth = ChasterOAuthClient(client_id=config.chaster_client_id, client_secret=config.chaster_client_secret,
                               redirect_uri=config.chaster_redirect_uri, scopes=tuple(config.chaster_oauth_scopes.split()) or ("locks",))
    return LockPairingService(
        registry=services.registry, lock_client=ChasterLockClient(),
        keyholder_tokens=ChasterTokenManager(connections=connections, oauth_client=oauth), keyholder_connections=connections,
        keyholder_user_id=config.chaster_execution_keyholder_user_id, clock=SystemClock(),
        wearer_account_of=wearer_account_lookup(services.tenant_dir))


def _slave_training(args, services, out, now) -> int:
    """The owner's per-database switch, and (for the owner only) the current hidden factor of the database's users."""
    from infrastructure.database import Database as CoreDatabase
    from release_engine.conditioning import ProgressiveConditioning
    from tenancy.registry import resolve_db_path

    tenant = services.registry.get(args.tenant_id)
    if tenant is None or tenant.status.value == "removed":
        print("No such tenant.", file=out)
        return 3
    path = resolve_db_path(tenant, services.tenant_dir)
    if not path.exists():
        print("That tenant has no database yet.", file=out)
        return 3
    core = CoreDatabase(path)
    conditioning = ProgressiveConditioning(path, core=core)
    if args.enable or args.disable:
        conditioning.set_owner_enabled(bool(args.enable), now=now())
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT user_id, factor FROM training_state ORDER BY user_id")
    state = "on" if conditioning.owner_enabled() else "off"
    print(f"Progressive Conditioning owner switch for {tenant.id}: {state}.", file=out)
    for row in rows:
        print(f"  user {row['user_id'][:8]}: factor {row['factor']}", file=out)
    print("The wearer's own `conditioning off` still freezes the factor; ENABLE_SLAVE_TRAINING must be true for anything to change.", file=out)
    return 0


def _tenant_custom_tasks(args, services, out, now) -> int:
    """Owner, 2026-11-17: read another wearer's limits, tasks and plan (`limits`), or send them a task or temptation (`task-propose`) or a
    training plan (`training-propose`) to approve."""
    from custom_tasks.service import CustomTasks
    from infrastructure.database import Database as CoreDatabase
    from obedience.service import GEAR_ALIASES, ROLE
    from tenancy.registry import resolve_db_path

    tenant = services.registry.get(args.tenant_id)
    if tenant is None or tenant.status.value == "removed" or tenant.is_tenant_zero:
        print("No such tenant (your own tasks are the built-in catalogue).", file=out)
        return 3
    path = resolve_db_path(tenant, services.tenant_dir)
    if not path.exists() or not (tenant.discord_id or tenant.chaster_account_id):
        print("That tenant has no database yet.", file=out)
        return 3
    core = CoreDatabase(path)
    # D152: a wearer who joined over Chaster has a Chaster identity only (before, they were refused here).
    channel, external = ("chaster", tenant.chaster_account_id) if tenant.joined_over_chaster else ("discord", tenant.discord_id)
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT user_account_id FROM user_channel_identities WHERE channel = ? AND external_id = ?", (channel, external))
    if row is None:
        print("That wearer has not written to the bot yet.", file=out)
        return 3
    if args.tenant_command == "offer-discord":        # D275 (owner, 2026-12-23): continue the same lock on Discord
        from notifications.queue import NotificationQueue
        from system.discord_move import OFFER, OFFER_ACTIONS
        if tenant.discord_id or not tenant.is_managed:
            print("They are on Discord already, or not active.", file=out)
            return 3
        if not args.yes:
            print(f"{OFFER}\n\nNothing was sent. Add --yes to send it.", file=out)
            return 0
        sent = NotificationQueue(path, core=core).enqueue(user_id=row["user_account_id"], kind="discord_move", text=OFFER, now=now(),
                                                          dedupe_key=f"discord-offer:{now().date().isoformat()}", actions=OFFER_ACTIONS)
        print("The offer goes out at the end of their quiet hours at the latest." if sent else "It was already offered today.", file=out)
        return 0
    if args.tenant_command == "partner-weekend":      # D153 (owner, 2026-12-09): their weekend with their partner is assured
        from exemptions.service import get_partner_weekend, set_partner_weekend
        user = row["user_account_id"]
        if args.on or args.off:
            set_partner_weekend(core, user, bool(args.on), now())
        state = "on" if get_partner_weekend(core, user) else "off"
        print(f"Free partner weekend for {tenant.id}: {state}. When on, one partner release of 3 hours each weekend (Saturday or Sunday in their time "
              "zone) costs nothing, also during a Penalty Window; any other one is paid as usual.", file=out)
        return 0
    if args.tenant_command == "task-photos":          # D162 (owner, 2026-12-10): "Just turn off picture verification for him"
        from obedience.service import set_task_photos, task_photos_on
        user = row["user_account_id"]
        if args.on or args.off:
            set_task_photos(core, user, bool(args.on), now())
        state = "on" if task_photos_on(core, user) else "off"
        print(f"Photos of tasks for {tenant.id}: {state}. When off, a task needs no photo and no community vote: they mark it as done and are "
              "believed. Spot checks, relock pictures and chores that shorten a penalty are off too, and lines are typed. Restart the bot "
              "after a change.", file=out)
        return 0
    custom = CustomTasks(core, user_id=row["user_account_id"])
    if args.tenant_command == "limits":
        for key, value in custom.limits().items():
            print(f"{key}: {value or '(not given)'}", file=out)
        with core.transaction() as tx:
            gear = [r["gear"] for r in tx.fetch_all("SELECT gear FROM obedience_gear WHERE user_id = ? AND owned = 1", (custom.user_id,))]
        print("gear: " + (", ".join(f"{g} ({ROLE.get(g, g)})" for g in sorted(gear)) or "(none)"), file=out)
        from kinks.catalogue import AREAS
        from kinks.service import LEVELS, get_kink_profile
        profile = get_kink_profile(core, custom.user_id)           # D152
        for level in LEVELS:
            names = [AREAS[a][0] for a in AREAS if profile.get(a) == level]
            print(f"kinks {level}: {', '.join(names) or '-'}", file=out)
        for t in custom.tasks():
            print(f"  {t.number}. [{t.status}]{' temptation:' if t.kind == 'temptation' else ''} {t.text}", file=out)
        with core.transaction() as tx:
            plans = tx.fetch_all("SELECT number, status FROM wearer_training_plans WHERE user_id = ? ORDER BY number", (custom.user_id,))
        from custom_tasks.training_interview import get_training_answers
        interview = get_training_answers(core, custom.user_id)                      # D170
        print("training questions: " + ("not asked yet" if interview is None else "they want no plan" if interview["declined_at"] else
                                        f"asked {interview['asked_at'][:16]}, " + (f"answered:\n{interview['answers']}" if interview["answers"] else "no answer yet")), file=out)
        print("training plans: " + (", ".join(f"{r['number']} [{r['status']}]" for r in plans) or "(none)"), file=out)
        return 0
    if args.tenant_command == "training-propose":
        import json
        from obedience.service import task_photos_on
        custom.photos = lambda: task_photos_on(core, custom.user_id)              # D172: the plan they read says how a session is reported
        try:
            with open(args.file, encoding="utf-8") as fh:
                data = json.load(fh)
            number = custom.propose_plan(data, now())
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            print(f"Not sent: {exc}.", file=out)
            return 3
        print(f"Training plan {number} sent to {tenant.display_name} for approval (the running bot delivers the DM).", file=out)
        return 0
    needs = set()
    for word in filter(None, (args.needs or "").replace(" ", "").split(",")):
        piece = word if word in ROLE else GEAR_ALIASES.get(word)
        if piece is None:
            print(f"Unknown gear '{word}'. Pieces: {', '.join(sorted(ROLE))}.", file=out)
            return 3
        needs.add(piece)
    try:
        number = custom.propose(text=args.text, needs=frozenset(needs), modes=args.modes, now=now(),
                                kind="temptation" if args.temptation else "task")
    except ValueError as exc:
        print(f"Not sent: {exc}.", file=out)
        return 3
    print(f"{'Temptation' if args.temptation else 'Task'} {number} sent to {tenant.display_name} for approval (the running bot delivers the DM).", file=out)
    return 0


def _tenant_execution(admin, services, args, now):
    """Sets or clears the execution halt inside ONE tenant's own database (owner only; the file must already exist)."""
    from chaster_execution.control import ExecutionControl
    from infrastructure.database import Database as CoreDatabase
    from tenancy.admin import AdminOutcome, AdminResult
    from tenancy.registry import resolve_db_path

    refusal = admin.authorize(args.owner_id, "execution")
    if refusal is not None:
        return refusal
    tenant = services.registry.get(args.tenant_id)
    if tenant is None or tenant.is_tenant_zero or not tenant.is_managed:
        return AdminResult(AdminOutcome.NOT_FOUND)
    path = resolve_db_path(tenant, services.tenant_dir)
    if not path.exists():
        return AdminResult(AdminOutcome.NOT_FOUND)
    from tenancy.models import WEARER_HALT_REASON

    control = ExecutionControl(path, core=CoreDatabase(path))
    if args.action == "clear" and control.is_halted() and control.reason() == WEARER_HALT_REASON:
        return AdminResult(AdminOutcome.WEARER_HALT, tenant)                 # the wearer's own stop is theirs to lift
    try:
        control.set_halted(args.action == "halt", reason=args.reason, now=now())
    except ValueError:
        return AdminResult(AdminOutcome.INVALID)
    return AdminResult(AdminOutcome.DONE, tenant)


class _CliClock:
    def __init__(self, now) -> None:
        self._now = now

    def now(self):
        return self._now()


def build_idea_sources():
    """(owner id, [(label, database path)]): the owner's main database plus, with multi-wearer on, every live tenant database."""
    from core.config import Config
    from infrastructure.database import Database as CoreDatabase
    from tenancy.registry import resolve_db_path

    config = Config.load()
    sources = [("tenant_0", config.db_path)]
    if config.enable_multi_wearer:
        from infrastructure.clock import SystemClock
        from tenancy.services import open_platform_services
        services = open_platform_services(
            platform_db_path=config.platform_db_path or (config.db_path.parent / "platform.sqlite"), main_db_path=config.db_path,
            main_core=CoreDatabase(config.db_path), owner_user_id=config.owner_user_id, clock=SystemClock(), cap=config.tenant_cap)
        for tenant in services.registry.list_tenants():
            if not tenant.is_tenant_zero:
                sources.append((tenant.id, resolve_db_path(tenant, services.tenant_dir)))
    return config.owner_user_id, sources


def _ai_ideas(args, out, ideas_factory, now) -> int:
    """Owner-only review of the idea box across tenants. Read-only except the verdict on one suggestion; never shown to a model."""
    import hmac

    from infrastructure.database import Database as CoreDatabase
    from idea_box.service import IdeaBox

    owner, sources = ideas_factory()
    if not owner or not hmac.compare_digest(str(args.owner_id).encode("utf-8"), str(owner).encode("utf-8")):
        print("Refused: that identity is not the owner (or OWNER_USER_ID is not configured).", file=out)
        return 3
    if args.ideas_command == "list":
        status = None if args.status == "all" else args.status
        shown = 0
        for label, path in sources:
            if args.tenant and label != args.tenant:
                continue
            if not path.exists():
                continue
            try:
                ideas = IdeaBox(path, core=CoreDatabase(path)).list(status=status)
            except Exception:
                print(f"[{label}] could not be read", file=out)
                continue
            for idea in ideas:
                shown += 1
                print(f"{label}:{idea.short_id}  [{idea.suggestion_type}] ({idea.status}) {idea.created_at:%Y-%m-%d}  {idea.content}", file=out)
        print(f"{shown} suggestion(s).", file=out)
        return 0
    label, _, short = args.ref.partition(":")
    path = dict(sources).get(label)
    if path is None or not short or not path.exists():
        print("No such tenant or suggestion.", file=out)
        return 3
    status = {"accept": "accepted", "reject": "rejected", "archive": "archived"}[args.ideas_command]
    if not IdeaBox(path, core=CoreDatabase(path)).review(short, status=status, note=args.note, now=now()):
        print("No single suggestion matches that id.", file=out)
        return 3
    print(f"Marked {status}. Nothing changes by itself: adopting an idea is a separate change that needs the wearer's consent.", file=out)
    return 0


def build_research_model(timeout: float):
    """The local Ollama model for the offline analysis. Refuses a non-local OLLAMA_HOST: the summary never leaves this machine."""
    from behavioral_telemetry.analysis import is_local_host
    from conversation_engine.ollama_adapter import OllamaConversationModel
    from core.config import Config

    config = Config.load()
    if not is_local_host(config.ollama_host):
        raise ValueError("OLLAMA_HOST is not this machine")
    return OllamaConversationModel(host=config.ollama_host, model_name=config.research_ollama_model or config.ollama_model,
                                   read_timeout_seconds=timeout, keep_alive=config.ollama_keep_alive, num_ctx=config.ollama_num_ctx)


_DATABASE_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm")


def _research_analyze(args, out, tenants_factory, model_factory, now) -> int:
    """Owner only. Reads one tenant's telemetry read-only, asks the local model for a report and prints it or writes it to a plain file. The report is never
    stored in any database and never reaches a prompt of the coaching conversation."""
    from behavioral_telemetry.analysis import analyze, bot_is_live, summarize
    from behavioral_telemetry.store import RETENTION_DAYS
    from conversation_engine.model_types import LLMGenerationError
    from tenancy.registry import resolve_db_path

    admin, services = tenants_factory()
    refusal = admin.authorize(args.owner_id, "research_analyze")
    if refusal is not None:
        print(f"{_ADMIN_TEXT[refusal.outcome.value]} [outcome={refusal.outcome.value}]", file=out)
        return 3
    if not 1 <= args.days <= RETENTION_DAYS:
        print(f"--days must be between 1 and {RETENTION_DAYS}.", file=out)
        return 3
    tenant = services.registry.get(args.tenant_id)
    if tenant is None or tenant.status.value == "removed":
        print("No such tenant.", file=out)
        return 3
    path = resolve_db_path(tenant, services.tenant_dir)
    if not path.exists():
        print("That tenant has no database yet.", file=out)
        return 3
    if args.output is not None:
        target = Path(args.output)
        if target.suffix.lower() in _DATABASE_SUFFIXES or target.resolve().parent == Path(services.tenant_dir).resolve():
            print("Refused: the report is written only to a plain file outside the database folders.", file=out)
            return 3
    zero = [t for t in services.registry.list_tenants() if t.is_tenant_zero]
    live_paths = [path] + [resolve_db_path(t, services.tenant_dir) for t in zero]
    if not args.allow_while_live and bot_is_live(live_paths, now()):
        print("Refused: the bot is running (its startup lease is held or was taken in the last 10 minutes). The analysis would compete with live replies "
              "for the GPU. Stop the bot, wait, or pass --allow-while-live.", file=out)
        return 3
    summaries = summarize(path, days=args.days, now=now())
    if not summaries:
        print(f"No behavioral telemetry for {tenant.id} in the last {args.days} days.", file=out)
        return 0
    try:
        model = model_factory(args.timeout)
    except ValueError as exc:
        print(f"Refused: {exc}. The analysis only uses a model on this machine.", file=out)
        return 3
    sections = []
    for summary in summaries:
        try:
            report = analyze(model, summary)
        except LLMGenerationError as exc:
            print(f"The local model did not answer ({exc.code}). Nothing was written.", file=out)
            return 4
        sections.append(f"=== Behavioral analysis: {tenant.id}, user {summary.user_id[:8]}, last {args.days} days, {summary.records} records, "
                        f"generated {now():%Y-%m-%d %H:%M} UTC ===\n\n{report}")
    text = "\n\n".join(sections) + "\n"
    if args.output is None:
        print(text, file=out)
    else:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"Report written to {args.output} (it is not stored anywhere else).", file=out)
    return 0


def _render_tenants(tenants) -> str:
    rows = [(t.id, t.display_name, t.status.value, "yes" if t.is_tenant_zero else "-", t.discord_id or "-", t.lock_id or "-")
            for t in tenants]
    headers = ("TENANT", "NAME", "STATUS", "ZERO", "DISCORD ID", "LOCK ID")
    rows = [r + (("archived" if t.archived_at else "-"),) for r, t in zip(rows, tenants)] if tenants else rows
    headers = headers + ("ARCHIVE",)
    widths = [max([len(h)] + [len(r[i]) for r in rows]) for i, h in enumerate(headers)]
    lines = ["  ".join(h.ljust(w) for h, w in zip(headers, widths)), "  ".join("-" * w for w in widths)]
    return "\n".join(lines + ["  ".join(c.ljust(w) for c, w in zip(r, widths)) for r in rows])


def _state(value: str) -> bool:
    if value.strip().lower() in ("true", "1", "yes"):
        return True
    if value.strip().lower() in ("false", "0", "no"):
        return False
    raise argparse.ArgumentTypeError("expected true or false")


def _coach_status(args, out: TextIO) -> int:
    """Phase J3, read-only: is the local model there, and what did the coach propose, refuse and record. Codes and counts; proposal texts stay in the DM."""
    from conversation_engine.ollama_adapter import OllamaConversationModel
    from core.config import Config
    from infrastructure.database import Database as CoreDatabase

    config = Config.load()
    if not config.owner_user_id or args.owner_id != config.owner_user_id:
        print("Refused: --owner-id must match OWNER_USER_ID.", file=out)
        return 1
    ready = OllamaConversationModel(host=config.ollama_host, model_name=config.ollama_model).check_ready()
    print(f"ENABLE_COACH: {config.enable_coach}. Model {config.ollama_model}: "
          f"{'installed' if ready.installed else 'NOT installed' if ready.reachable else 'Ollama did not answer'}; "
          f"context window: {config.ollama_num_ctx or 'Ollama default (the model maximum)'}.", file=out)
    core = CoreDatabase(config.db_path)
    with core.transaction() as tx:
        proposals = tx.fetch_all("SELECT kind, status, COUNT(*) AS n FROM coach_proposals GROUP BY kind, status ORDER BY kind, status")
        refusals = tx.fetch_all("SELECT reason, COUNT(*) AS n FROM coach_refusals GROUP BY reason ORDER BY n DESC")
        commitments = tx.fetch_all("SELECT status, COUNT(*) AS n FROM daily_commitments GROUP BY status ORDER BY status")
    print("Proposals: " + (", ".join(f"{r['kind']} {r['status']} {r['n']}" for r in proposals) or "none"), file=out)
    print("Refused: " + (", ".join(f"{r['reason']} {r['n']}" for r in refusals) or "none"), file=out)
    print("Commitments: " + (", ".join(f"{r['status']} {r['n']}" for r in commitments) or "none"), file=out)
    return 0


def main(argv: list[str], *, out: TextIO | None = None,
         directory_factory: Callable[[], tuple[LockDirectory, str | None, str | None]] = build_directory,
         now: Callable[[], datetime] | None = None, freeze_factory: Callable[[], object] = build_freeze_service,
         tenants_factory: Callable[[], tuple] = build_tenant_admin, pairing_factory: Callable[[object], object] | None = None,
         ideas_factory: Callable[[], tuple] | None = None, research_model_factory: Callable[[float], object] | None = None,
         config_factory: Callable[[], tuple] | None = None, review_factory: Callable[[], object] | None = None,
         peer_factory: Callable[[], object] | None = None, domain_factory: Callable[[], object] | None = None,
         escalation_factory: Callable[[], tuple] | None = None, release_test_factory: Callable[[], tuple] | None = None,
         setup_factory: Callable[[], tuple] | None = None, single_check_factory: Callable[[], object] | None = None) -> int:
    from infrastructure.clock import SystemClock

    out = out or sys.stdout
    pairing_factory = pairing_factory or build_pairing_service
    ideas_factory = ideas_factory or build_idea_sources
    research_model_factory = research_model_factory or build_research_model
    config_factory = config_factory or build_configuration_reader
    review_factory = review_factory or build_extension_review_service
    peer_factory = peer_factory or build_peer_review_decisions_cli
    domain_factory = domain_factory or build_trust_domain_admin
    escalation_factory = escalation_factory or build_escalation_decisions
    now = now or SystemClock().now
    parser = argparse.ArgumentParser(prog="python -m cli", description="Chaster diagnostics (read-only).")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list-locks", help="List self-locks (wearer) and managed locks (keyholder).")
    sub.add_parser("extension-config", help="READ-ONLY: review settings (peer verification, visibility, punishments) of every lock of the account.")
    freeze = sub.add_parser("freeze-lock", help="LIVE: freeze or unfreeze a managed lock (owner only, audited).")
    freeze.add_argument("lock_id")
    freeze.add_argument("--state", type=_state, required=True, help="true = freeze, false = unfreeze")
    freeze.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    freeze.add_argument("--yes", action="store_true", help="confirm that this really changes a live lock")
    single = sub.add_parser("single-account-check", help="LIVE: single-account mode's one-time test: freezes and unfreezes your TEST self-lock "
                                                         "through your own account (owner only, runtime halt, recorded).")
    single.add_argument("lock_id", help="a TEST lock you wear yourself with the hygiene opening, whose permissions let the wearer freeze, unfreeze and edit extensions")
    single.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    single.add_argument("--yes", action="store_true", help="confirm that this really freezes and unfreezes that test lock")
    review = sub.add_parser("extension-review", help="Community review on a lock's tasks and verification pictures: DRY RUN by default; "
                                                     "--apply writes (owner only, runtime halt, audited).")
    review.add_argument("lock_id")
    review.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    review.add_argument("--apply", action="store_true", help="LIVE: send the plan (needs --plan and --yes, and a cleared runtime halt)")
    review.add_argument("--plan", default=None, help="the plan id printed by the dry run")
    review.add_argument("--yes", action="store_true", help="confirm that this really changes a live lock")
    review.add_argument("--revert", action="store_true", help="the other direction: Chaster stops asking for photos (no consent needed)")
    consent = sub.add_parser("review-consent", help="Phase I3: show the community review notice, or record the owner's own decision for a "
                                                    "lock the owner wears.")
    consent.add_argument("lock_id")
    consent.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    decision = consent.add_mutually_exclusive_group()
    for flag in ("accept", "decline", "revoke"):
        decision.add_argument(f"--{flag}", action="store_true")
    consent.add_argument("--yes", action="store_true", help="confirm the decision (a decline or revocation also reverts a live lock)")
    consent.add_argument("--wearer-is-my-account", action="store_true",
                         help="attest that the lock's wearer account is your own second account (recorded with the decision)")
    peers = sub.add_parser("peer-reviews", help="Phase I4: community review results and the keyholder's decision on rejection Incidents.")
    psub = peers.add_subparsers(dest="peer_command", required=True)
    pl = psub.add_parser("list", help="Rejections with their Incident (default) or every recorded review (--all). Read-only.")
    pl.add_argument("--all", action="store_true")
    for verb, help_text in (("confirm", "CONFIRM the Incident (it then counts like any confirmed Incident)."),
                            ("dismiss", "Dismiss the Incident (it stays UNCONFIRMED and never counts).")):
        pd = psub.add_parser(verb, help=help_text)
        pd.add_argument("incident_id")
        pd.add_argument("--yes", action="store_true")
    for pp in psub.choices.values():
        pp.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    coach = sub.add_parser("coach-status", help="READ-ONLY: the local model, the coach's proposals, refusal codes and commitments (owner only).")
    coach.add_argument("--owner-id", required=True, help="Your internal user id (OWNER_USER_ID).")
    status = sub.add_parser("penalty-status", help="READ-ONLY: the token redemption hold and the penalty barrier queue (owner only).")
    status.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    escalations = sub.add_parser("check-in-escalations", help="Warnings from repeated missed check-ins and the keyholder's decision on them.")
    esub = escalations.add_subparsers(dest="escalation_command", required=True)
    esub.add_parser("list", help="Read-only.")
    for verb, help_text in (("confirm", "CONFIRM the Incident (the Penalty Engine then resolves it)."), ("dismiss", "Dismiss it (it never counts).")):
        ep = esub.add_parser(verb, help=help_text)
        ep.add_argument("incident_id")
        ep.add_argument("--yes", action="store_true")
    for ep in esub.choices.values():
        ep.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    domains = sub.add_parser("trust-domain", help="List the Trust domains or create one with recorded consent (owner only).")
    dsub = domains.add_subparsers(dest="domain_command", required=True)
    dsub.add_parser("list", help="Read-only.")
    dc = dsub.add_parser("create", help="Create a Trust domain; writes the consent record first.")
    dc.add_argument("domain_id")
    dc.add_argument("--name", required=True)
    dc.add_argument("--description", required=True)
    dc.add_argument("--yes", action="store_true")
    dr = dsub.add_parser("reset", help="Owner, 2026-11-13: the long-term score back to the starting value (evidence and supervision stay).")
    dr.add_argument("domain_id")
    dr.add_argument("--yes", action="store_true")
    for dp in dsub.choices.values():
        dp.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    sub.add_parser("patterns", help="READ-ONLY (learning options 2 and 3, owner 2026-11-16): his patterns and what works on him, as proposals.")
    sub.add_parser("economy", help="READ-ONLY (owner, 2026-11-13): how fast tokens are earned over 7 / 14 / 30 days and what held progress back.")
    setup = sub.add_parser("setup", help="Owner, 2026-11-13: `check` (read-only: what is set up and what is missing) or `init` (create the "
                                          "Trust domains the configuration names, with consent).")
    ssub = setup.add_subparsers(dest="setup_command", required=True)
    ssub.add_parser("check", help="READ-ONLY: one line per piece of the setup; never prints a secret.")
    si = ssub.add_parser("init", help="Create the missing Trust domains the configuration names (owner only, --yes).")
    si.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    si.add_argument("--yes", action="store_true")
    st = ssub.add_parser("tasks", help="Roadmap slice 6: add Chaster's Tasks extension for the spot checks (community review on, no points, no "
                                       "time actions) to a lock: DRY RUN by default; --apply writes (owner only, runtime halt, consent, audited).")
    st.add_argument("lock_id")
    st.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    st.add_argument("--apply", action="store_true", help="LIVE: send the plan (needs --plan and --yes, and a cleared runtime halt)")
    st.add_argument("--plan", default=None, help="the plan id printed by the dry run")
    st.add_argument("--yes", action="store_true", help="confirm that this really changes a live lock")
    rt = sub.add_parser("release-test-override", help="Owner, 2026-11-13: file ONE test release that spends a token despite supervision or a "
                                                       "penalty window; the running bot carries it out only with a confirmed barrier in free time.")
    rt.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    rt.add_argument("--yes", action="store_true", help="confirm that this really spends a token and releases the live lock")
    tt = sub.add_parser("toy-test", help="Owner, 2026-11-16 (P6): one short capped buzz through Intiface Central on this PC (toy paired, server started).")
    tt.add_argument("--level", type=float, default=0.2, help="0-1, capped at 0.5")
    tt.add_argument("--seconds", type=float, default=2.0, help="capped at 10")
    tt.add_argument("--url", default="ws://127.0.0.1:12345")
    tt.add_argument("--yes", action="store_true", help="confirm (the toy will vibrate)")
    ox = sub.add_parser("obedience-extra", help="Owner, 2026-11-15: file ONE extra erotic obedience task for today at a local time (the running bot gives it).")
    ox.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    ox.add_argument("--at", required=True, help="local time HH:MM")
    ox.add_argument("--anytime", action="store_true", help="one-time exception: it may run outside free time (quiet hours)")
    ox.add_argument("--yes", action="store_true", help="confirm")
    cl = sub.add_parser("claude", help="Owner, 2026-12-01: Claude's tools: `status` / `commands` (read-only), `run <command>` (queued for the bot), `help`.")
    cl.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    clsub = cl.add_subparsers(dest="claude_command")
    clsub.add_parser("help", help="The command list.")
    clsub.add_parser("status", help="READ-ONLY: what is open now, with ids.")
    cc = clsub.add_parser("commands", help="READ-ONLY: recent commands and their results.")
    cc.add_argument("--limit", type=int, default=20)
    cr = clsub.add_parser("run", help="Queue one command for the running bot.")
    cr.add_argument("name")
    cr.add_argument("--arg", action="append", help="key=value (repeat)")
    cr.add_argument("--reason", required=True)
    cr.add_argument("--yes", action="store_true", help="confirm")
    cn = sub.add_parser("claude-note", help="LIVE, owner only (2026-12-01): queue a message from Claude's evening review to the wearer (a message only).")
    cn.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    cn.add_argument("--text", required=True)
    cn.add_argument("--yes", action="store_true", help="confirm")
    cn.add_argument("--about-wearer", action="store_true", help="D310: it is about another wearer who needs the owner, so it goes even while he is unlocked")
    cn.add_argument("--tenant", help="D207: another wearer's tenant id; the message goes to them in the keyholder's voice")
    pe = sub.add_parser("penalty-window-end", help="LIVE, owner only (2026-11-29): end the running Penalty Window now (manual termination).")
    pe.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    pe.add_argument("--reason", required=True, help="why it ends early (stored with the event)")
    pe.add_argument("--yes", action="store_true", help="confirm")
    se = sub.add_parser("supervision-end", help="LIVE, owner only (D209): end a running supervision that no new bad piece started.")
    se.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    se.add_argument("--domain", required=True, help="the Trust domain, e.g. hygiene")
    se.add_argument("--reason", required=True)
    se.add_argument("--yes", action="store_true", help="confirm")
    iw = sub.add_parser("incident-withdraw", help="LIVE, owner only (2026-11-29): withdraw a confirmed incident (Trust back, warning and lines dropped).")
    iw.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    iw.add_argument("--incident-id", required=True)
    iw.add_argument("--reason", required=True)
    iw.add_argument("--yes", action="store_true", help="confirm")
    iw.add_argument("--tenant", help="D201: another wearer's tenant id (default: your own, tenant_0)")
    ct = sub.add_parser("check-in-time", help="LIVE, owner only (D218): another wearer's own time to answer a check-in, in minutes (from the next start).")
    ct.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    ct.add_argument("--tenant", required=True, help="the wearer's tenant id")
    ct.add_argument("--minutes", type=int, required=True)
    ct.add_argument("--yes", action="store_true", help="confirm")
    mo = sub.add_parser("morning-only", help="LIVE, owner only (D327): another wearer has only the morning report, no check-ins at random times.")
    mo.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    mo.add_argument("--tenant", required=True, help="the wearer's tenant id")
    mo.add_argument("--off", action="store_true", help="the check-ins at random times come back")
    mo.add_argument("--yes", action="store_true", help="confirm")
    md = sub.add_parser("morning-due", help="LIVE, owner only (D271): another wearer's own workday deadline of the morning report (from the next start).")
    md.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    md.add_argument("--tenant", required=True, help="the wearer's tenant id")
    md.add_argument("--at", required=True, help="their local time, HH:MM (12:00 to 20:00)")
    md.add_argument("--yes", action="store_true", help="confirm")
    sh = sub.add_parser("school-holidays", help="LIVE, owner only (D281): the weekdays between two days count as free days.")
    sh.add_argument("--owner-id", required=True)
    sh.add_argument("--tenant")
    sh.add_argument("--first", required=True, help="first free day, YYYY-MM-DD")
    sh.add_argument("--last", required=True, help="last free day, YYYY-MM-DD")
    sh.add_argument("--yes", action="store_true")
    rr = sub.add_parser("release-refund", help="LIVE, owner only (D279): the token of a release the wearer could not use comes back; nothing is sent.")
    rr.add_argument("--owner-id", required=True)
    rr.add_argument("--tenant")
    rr.add_argument("--release-id", required=True)
    rr.add_argument("--reason")
    rr.add_argument("--yes", action="store_true")
    nw = sub.add_parser("notice-withdraw", help="LIVE, owner only (D278): takes back a notice that has not gone out yet; without --key it lists them.")
    nw.add_argument("--owner-id", required=True)
    nw.add_argument("--tenant")
    nw.add_argument("--key")
    nw.add_argument("--reason")
    nw.add_argument("--yes", action="store_true")
    fw = sub.add_parser("finding-withdraw", help="LIVE, owner only (D201): an open finding of a wearer closes without consequence; they are told the reason.")
    fw.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    fw.add_argument("--signal-id", required=True)
    fw.add_argument("--reason", help="written to the wearer, in whole sentences")
    fw.add_argument("--yes", action="store_true", help="confirm")
    fw.add_argument("--tenant", help="another wearer's tenant id (default: your own, tenant_0)")
    rp = sub.add_parser("release-to-partner", help="LIVE, owner only (D201): an opened release becomes the weekend's free partner opening; its token comes back.")
    rp.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    rp.add_argument("--exemption-id", required=True)
    rp.add_argument("--reason")
    rp.add_argument("--yes", action="store_true", help="confirm")
    rp.add_argument("--tenant", help="another wearer's tenant id (default: your own, tenant_0)")
    tr = sub.add_parser("tamper-review", help="LIVE, owner only (2026-11-30): Claude's review of tamper findings; without --signal-id it only lists them.")
    tr.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    tr.add_argument("--signal-id")
    tr.add_argument("--confirm", action="store_true", help="Claude's own work or a mistake: it never counts")
    tr.add_argument("--reject", action="store_true", help="not confirmed: it counts in two hours")
    tr.add_argument("--reason")
    tr.add_argument("--yes", action="store_true", help="confirm")
    tr.add_argument("--tenant", help="D151: another wearer's tenant id, as the list shows it (default: your own, tenant_0)")
    ce = sub.add_parser("check-in-excuse", help="D187, LIVE, owner only: a missed check-in that should not count is excused (Trust back, day evaluated again).")
    ce.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    ce.add_argument("--check-in", required=True)
    ce.add_argument("--reason")
    ce.add_argument("--yes", action="store_true", help="confirm")
    ce.add_argument("--tenant", help="another wearer's tenant id, as `tamper-review` lists it (default: your own, tenant_0)")
    dp = sub.add_parser("day-paused", help="D268, LIVE, owner only: the newest evaluated day becomes a paused day (streaks back, no progress).")
    dp.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    dp.add_argument("--date", required=True, help="the local day, YYYY-MM-DD")
    dp.add_argument("--reason")
    dp.add_argument("--tell", help="a notice to the wearer (default: none)")
    dp.add_argument("--yes", action="store_true", help="confirm")
    dp.add_argument("--tenant", help="another wearer's tenant id, as `tamper-review` lists it (default: your own, tenant_0)")
    dc = sub.add_parser("day-credit", help="D283, LIVE, owner only: adds back progress the newest evaluated day lost through a mistake of the bot.")
    dc.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    dc.add_argument("--date", required=True, help="the local day, YYYY-MM-DD")
    dc.add_argument("--amount", required=True, help="the share of a token to add, more than 0 and at most 1")
    dc.add_argument("--reason")
    dc.add_argument("--yes", action="store_true", help="confirm")
    dc.add_argument("--tenant", help="another wearer's tenant id, as `tamper-review` lists it (default: your own, tenant_0)")
    cw = sub.add_parser("check-in-window", help="D187, LIVE, owner only: a wearer's own check-in hours (their local time).")
    cw.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    cw.add_argument("--from", dest="starts", help="HH:MM")
    cw.add_argument("--to", dest="ends", help="HH:MM")
    cw.add_argument("--clear", action="store_true", help="remove their own hours")
    cw.add_argument("--reason")
    cw.add_argument("--yes", action="store_true", help="confirm")
    cw.add_argument("--tenant", help="another wearer's tenant id (default: your own, tenant_0)")
    oc = sub.add_parser("obedience-credit-training", help="Owner, 2026-11-15: count a training session a wear exemption cancelled as verified.")
    oc.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    oc.add_argument("--date", required=True, help="the local date YYYY-MM-DD")
    tenants = sub.add_parser("tenants", help="Multi-wearer tenant administration (owner only; list is read-only).")
    tsub = tenants.add_subparsers(dest="tenant_command", required=True)
    ideas = sub.add_parser("ai-ideas", help="Owner: review the model's private suggestions from every tenant (read across databases).")
    isub = ideas.add_subparsers(dest="ideas_command", required=True)
    il = isub.add_parser("list", help="List suggestions (default: new ones).")
    il.add_argument("--status", choices=("new", "accepted", "rejected", "archived", "all"), default="new")
    il.add_argument("--tenant", help="only this tenant id")
    for verb in ("accept", "reject", "archive"):
        ip = isub.add_parser(verb, help=f"Mark one suggestion {verb}ed (changes nothing else).")
        ip.add_argument("ref", help="<tenant id>:<suggestion id prefix>, as shown by list")
        ip.add_argument("--note", default=None)
    for p in isub.choices.values():
        p.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    research = sub.add_parser("research", help="Owner: offline analysis of Behavioral Telemetry with the LOCAL model (nothing is stored).")
    rsub = research.add_subparsers(dest="research_command", required=True)
    ra = rsub.add_parser("analyze", help="A 'Psychological Profile & Recommendations' report for one tenant (tenant_0 = your own database).")
    ra.add_argument("tenant_id")
    ra.add_argument("--days", type=int, default=30, help="how many days back (1-180, default 30)")
    ra.add_argument("--output", default=None, help="write the report to this plain file instead of printing it")
    ra.add_argument("--allow-while-live", action="store_true", help="run even while the bot is running (competes with live replies for the GPU)")
    ra.add_argument("--timeout", type=float, default=600.0, help="seconds to wait for the model (default 600)")
    ra.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    lst = tsub.add_parser("list", help="List tenants and the platform halt.")
    lst.add_argument("--all", action="store_true", help="also show removed and archived tenants")
    tsub.add_parser("archive", help="Archive the database files of removed tenants now (normally the bot does it).")
    invite = tsub.add_parser("invite", help="Invite a person (they must accept in their own Discord DM).")
    invite.add_argument("--name", required=True)
    invite.add_argument("--discord-id", required=True)
    for name, help_text in (("suspend", "Pause a tenant (management and polling off)."), ("resume", "Resume a suspended tenant."),
                            ("remove", "Remove a tenant (immediate, unilateral).")):
        sp = tsub.add_parser(name, help=help_text)
        sp.add_argument("tenant_id")
        if name == "remove":
            sp.add_argument("--yes", action="store_true")
    for name, help_text in (("halt", "Stop execution for EVERY tenant."), ("unhalt", "Clear the global halt.")):
        hp = tsub.add_parser(name, help=help_text)
        hp.add_argument("--reason", required=True)
    pr = tsub.add_parser("pair", help="Pair a tenant with ONE managed lock (verified live; the wearer must confirm).")
    pr.add_argument("tenant_id")
    pr.add_argument("lock_id")
    up = tsub.add_parser("unpair", help="Remove a tenant's lock pairing.")
    up.add_argument("tenant_id")
    st = tsub.add_parser("slave-training", help="Owner switch for Progressive Conditioning in ONE database (tenant_0 = the owner's).")
    st.add_argument("tenant_id")
    group = st.add_mutually_exclusive_group(required=True)
    group.add_argument("--enable", action="store_true")
    group.add_argument("--disable", action="store_true")
    group.add_argument("--status", action="store_true")
    lim = tsub.add_parser("limits", help="Owner, 2026-11-17: READ-ONLY: a wearer's limits, gear and their own tasks with each one's status.")
    lim.add_argument("tenant_id")
    od = tsub.add_parser("offer-discord", help="LIVE, owner only (D275): offers a wearer who joined over Chaster to continue the same lock on Discord.")
    od.add_argument("tenant_id")
    od.add_argument("--yes", action="store_true", help="Send it; without this only the text is shown.")
    pw = tsub.add_parser("partner-weekend", help="D153, D166 (owner, 2026-12-10): one partner release of 3 hours each weekend (Saturday or Sunday in "
                                                 "their time zone) is free, also during a Penalty Window.")
    pw.add_argument("tenant_id")
    group = pw.add_mutually_exclusive_group(required=True)
    group.add_argument("--on", action="store_true")
    group.add_argument("--off", action="store_true")
    group.add_argument("--status", action="store_true")
    ph = tsub.add_parser("task-photos", help="D162 (owner, 2026-12-10): whether a wearer's tasks end with a photo and the community vote.")
    ph.add_argument("tenant_id")
    group = ph.add_mutually_exclusive_group(required=True)
    group.add_argument("--on", action="store_true")
    group.add_argument("--off", action="store_true")
    group.add_argument("--status", action="store_true")
    tp = tsub.add_parser("task-propose", help="Owner, 2026-11-17: send a wearer one erotic task written from their limits; given only after they approve it.")
    tp.add_argument("tenant_id")
    tp.add_argument("--text", required=True, help="the Chaster task: what to do and exactly what the photo shows")
    tp.add_argument("--needs", default="", help="gear the task needs, comma-separated (e.g. collar,blindfold)")
    tp.add_argument("--modes", choices=("alone", "discreet", "both"), default="alone", help="when it may be given (default: only alone)")
    tp.add_argument("--temptation", action="store_true", help="owner, 2026-11-17: a temptation (offered now and then at a cost), not a daily task")
    trp = tsub.add_parser("training-propose", help="Owner, 2026-11-17: send a wearer a training plan (a JSON file, format in training/plan.py); "
                                                   "workouts only after they approve it.")
    trp.add_argument("tenant_id")
    trp.add_argument("--file", required=True, help="the plan as JSON")
    ex = tsub.add_parser("execution", help="Halt or clear ONE tenant's execution runtime (a new tenant starts halted).")
    ex.add_argument("tenant_id")
    ex.add_argument("action", choices=("halt", "clear"))
    ex.add_argument("--reason", required=True)
    for p in tsub.choices.values():
        if p.prog.split()[-1] != "list":
            p.add_argument("--owner-id", required=True, help="your internal user id (must equal OWNER_USER_ID)")
    args = parser.parse_args(argv)

    if args.command == "list-locks":
        directory, wearer_id, keyholder_id = directory_factory()
        listing = directory.list_locks(wearer_user_id=wearer_id, keyholder_user_id=keyholder_id, now=now())
        print(render_listing(listing), file=out)
        return 0 if not listing.problems else 2
    if args.command == "extension-config":
        parts = config_factory()
        directory, reader, user_id = parts[:3]
        consent_lookup = parts[3] if len(parts) > 3 else None
        if not user_id:
            print("CHASTER_EXECUTION_KEYHOLDER_USER_ID is not set: no connected Chaster account to read.", file=out)
            return 2
        listing = directory.list_account_locks(user_id=user_id, now=now())
        report = reader.read(user_id=user_id, lock_ids=[l.lock_id for l in listing.wearer_locks + listing.keyholder_locks], now=now())
        consents = consent_lookup([c.lock_id for c in report.configurations]) if consent_lookup else None
        print(render_configuration(listing, report, consents), file=out)
        return 0 if not (listing.problems or report.problems) else 2
    if args.command == "ai-ideas":
        return _ai_ideas(args, out, ideas_factory, now)
    if args.command == "research":
        return _research_analyze(args, out, tenants_factory, research_model_factory, now)
    if args.command == "tenants":
        admin, services = tenants_factory()
        cmd = args.tenant_command
        if cmd == "list":
            print(_render_tenants(services.registry.list_tenants(include_removed=args.all)), file=out)
            print(f"\nPlatform halt: {'HALTED' if services.halt.is_halted() else 'clear'}", file=out)
            return 0
        if cmd == "invite":
            result = admin.invite(actor=args.owner_id, display_name=args.name, discord_id=args.discord_id)
        elif cmd == "suspend":
            result = admin.suspend(actor=args.owner_id, tenant_id=args.tenant_id)
        elif cmd == "resume":
            result = admin.resume(actor=args.owner_id, tenant_id=args.tenant_id)
        elif cmd == "remove":
            result = admin.remove(actor=args.owner_id, tenant_id=args.tenant_id, confirmed=args.yes)
        elif cmd == "archive":
            refusal = admin.authorize(args.owner_id, "archive")
            if refusal is not None:
                result = refusal
            else:
                from tenancy.archive import TenantArchiver
                from tenancy.admin import AdminOutcome, AdminResult
                done = TenantArchiver(registry=services.registry, tenant_dir=services.tenant_dir, clock=_CliClock(now)).archive_pending()
                print(f"Archived {len(done)} tenant database(s).", file=out)
                result = AdminResult(AdminOutcome.DONE)
        elif cmd == "slave-training":
            refusal = admin.authorize(args.owner_id, "slave_training")
            if refusal is not None:
                result = refusal
            else:
                return _slave_training(args, services, out, now)
        elif cmd in ("pair", "unpair"):
            refusal = admin.authorize(args.owner_id, cmd)
            if refusal is not None:
                result = refusal
            elif cmd == "unpair":
                from tenancy.admin import AdminOutcome, AdminResult
                ok = services.registry.unpair(args.tenant_id, actor="owner", now=now())
                result = AdminResult(AdminOutcome.DONE if ok else AdminOutcome.NOT_FOUND)
            else:
                paired = pairing_factory(services).pair(args.tenant_id, args.lock_id, actor="owner")
                print(_PAIR_TEXT[paired.outcome.value] + (f" Lock: '{paired.title}' of Chaster user {paired.wearer_username}."
                                                          if paired.title or paired.wearer_username else ""), file=out)
                return 0 if paired.outcome.value.startswith("paired") else 3
        elif cmd in ("limits", "task-propose", "training-propose", "partner-weekend", "task-photos", "offer-discord"):
            refusal = admin.authorize(args.owner_id, cmd.replace("-", "_"))
            if refusal is not None:
                result = refusal
            else:
                return _tenant_custom_tasks(args, services, out, now)
        elif cmd == "execution":
            result = _tenant_execution(admin, services, args, now)
        elif cmd == "halt":
            result = admin.halt_all(actor=args.owner_id, reason=args.reason)
        else:
            result = admin.resume_all(actor=args.owner_id, reason=args.reason)
        suffix = f" tenant={result.tenant.id}" if result.tenant is not None else ""
        print(f"{_ADMIN_TEXT[result.outcome.value]} [outcome={result.outcome.value}{suffix}]", file=out)
        return 0 if result.done else 3
    if args.command == "extension-review":
        service = review_factory()
        if args.apply:
            result = service.apply(actor=args.owner_id, lock_id=args.lock_id, plan_id=args.plan, confirmed=args.yes, revert=args.revert)
        else:
            result = service.preview(actor=args.owner_id, lock_id=args.lock_id, revert=args.revert)
        print(render_review(result, lock_id=args.lock_id, owner_id=args.owner_id), file=out)
        if result.outcome.value in ("planned", "already_on_target", "nothing_to_revert", "applied"):
            return 0
        return 3 if result.refused else 4
    if args.command == "review-consent":
        from chaster_execution.review_consent import ConsentDecision
        decision = (ConsentDecision.APPROVED if args.accept else ConsentDecision.REJECTED if args.decline
                    else ConsentDecision.REVOKED if args.revoke else None)
        result = review_factory().decide_consent(actor=args.owner_id, lock_id=args.lock_id, decision=decision, confirmed=args.yes,
                                                 attest_own_account=args.wearer_is_my_account)
        print(render_consent(result, lock_id=args.lock_id, owner_id=args.owner_id), file=out)
        if not result.done:
            return 3
        return 0 if result.revert is None or result.revert.outcome.value in ("applied", "nothing_to_revert") else 4
    if args.command == "coach-status":
        return _coach_status(args, out)
    if args.command in ("penalty-status", "check-in-escalations"):
        decisions, core = escalation_factory()
        refusal = decisions.authorize(args.owner_id)
        if refusal is not None:
            print(_ESCALATION_TEXT[refusal.value], file=out)
            return 3
        if args.command == "penalty-status":
            print(render_penalty_status(core), file=out)
            return 0
        if args.escalation_command == "list":
            rows = decisions.rows()
            print("\n".join(f"{r['created_at']}  incident {r['incident_id']}  {r['reason']}  warned {r['warned_at'] or '-'}  "
                            f"decision {r['keyholder_decision'] or 'awaiting you'}" for r in rows) or "No check-in escalations.", file=out)
            return 0
        outcome = decisions.decide(actor=args.owner_id, incident_id=args.incident_id, confirm=args.escalation_command == "confirm",
                                   confirmed=args.yes, now=now())
        print(f"{_ESCALATION_TEXT[outcome.value]} [outcome={outcome.value}]", file=out)
        return 0 if outcome.value in ("confirmed", "dismissed") else 4 if outcome.value == "failed" else 3
    if args.command == "trust-domain":
        from trust_manager.domain_admin import domain_explanation
        admin = domain_factory()
        refusal = admin.authorize(args.owner_id)
        if refusal is not None:
            print(_DOMAIN_TEXT[refusal.value], file=out)
            return 3
        if args.domain_command == "list":
            rows = admin.list_domains()
            print("\n".join(f"{r['domain_id']}  {r['display_name']}  active {'yes' if r['is_active'] else 'no'}  score {r['score']}  "
                            f"confidence {r['confidence']}  created {r['created_at']}" for r in rows) or "No Trust domains.", file=out)
            return 0
        if args.domain_command == "reset":
            from trust_manager.domain_admin import reset_explanation
            print(reset_explanation(args.domain_id), file=out)
            outcome, scores = admin.reset(actor=args.owner_id, domain_id=args.domain_id, confirmed=args.yes, now=now())
            detail = f" {scores[0]:.2f} -> {scores[1]:.2f}" if scores else ""
            print(f"{_DOMAIN_TEXT[outcome.value]}{detail} [outcome={outcome.value}]", file=out)
            if outcome.value == "reset":
                from core.config import Config
                from infrastructure.database import Database as CoreDatabase
                _config = Config.load()
                _cli_review(_config, CoreDatabase(_config.db_path), command="trust-domain reset",
                            detail=f"Trust domain {args.domain_id} reset{detail}.", now=now())
            return 0 if outcome.value == "reset" else 3
        print(domain_explanation(args.domain_id, args.name, args.description), file=out)
        outcome = admin.create(actor=args.owner_id, domain_id=args.domain_id, display_name=args.name, description=args.description,
                               confirmed=args.yes, now=now())
        print(f"{_DOMAIN_TEXT[outcome.value]} [outcome={outcome.value}]", file=out)
        return 0 if outcome.value == "created" else 3
    if args.command == "peer-reviews":
        decisions = peer_factory()
        if args.peer_command == "list":
            refusal = decisions.authorize(args.owner_id)
            if refusal is not None:
                print(_PEER_TEXT[refusal.value], file=out)
                return 3
            print(render_peer_reviews(decisions.rows(include_all=args.all)), file=out)
            return 0
        outcome = decisions.decide(actor=args.owner_id, incident_id=args.incident_id, confirm=args.peer_command == "confirm",
                                   confirmed=args.yes, now=now())
        print(f"{_PEER_TEXT[outcome.value]} [outcome={outcome.value}]", file=out)
        return 0 if outcome.value in ("confirmed", "dismissed") else 4 if outcome.value == "failed" else 3
    if args.command == "economy":
        return run_economy(out=out, now=now)
    if args.command == "patterns":
        return run_patterns(out=out, now=now)
    if args.command == "setup":
        return run_setup(args, out=out, now=now, factory=setup_factory, domain_factory=domain_factory, review_factory=review_factory,
                         lock_tasks=lock_tasks_reader(config_factory, now) if args.setup_command == "check" else None)
    if args.command == "toy-test":
        return run_toy_test(args, out=out)
    if args.command == "obedience-extra":
        return run_obedience_extra(args, out=out, now=now)
    if args.command == "obedience-credit-training":
        return run_obedience_credit(args, out=out, now=now)
    if args.command == "penalty-window-end":
        return run_penalty_window_end(args, out=out, now=now)
    if args.command == "claude-note":
        return run_claude_note(args, out=out, now=now)
    if args.command == "claude":
        return run_claude(args, out=out, now=now)
    if args.command == "supervision-end":
        return run_supervision_end(args, out=out, now=now)
    if args.command == "incident-withdraw":
        return run_incident_withdraw(args, out=out, now=now)
    if args.command == "check-in-time":
        return run_check_in_time(args, out=out, now=now)
    if args.command == "morning-only":
        return run_morning_only(args, out=out, now=now)
    if args.command == "morning-due":
        return run_morning_due(args, out=out, now=now)
    if args.command == "finding-withdraw":
        return run_finding_withdraw(args, out=out, now=now)
    if args.command == "school-holidays":
        return run_school_holidays(args, out=out, now=now)
    if args.command == "release-refund":
        return run_release_refund(args, out=out, now=now)
    if args.command == "notice-withdraw":
        return run_notice_withdraw(args, out=out, now=now)
    if args.command == "release-to-partner":
        return run_release_to_partner(args, out=out, now=now)
    if args.command == "tamper-review":
        return run_tamper_review(args, out=out, now=now)
    if args.command == "check-in-excuse":
        return run_check_in_excuse(args, out=out, now=now)
    if args.command == "day-credit":
        return run_day_credit(args, out=out, now=now)
    if args.command == "day-paused":
        return run_day_paused(args, out=out, now=now)
    if args.command == "check-in-window":
        return run_check_in_window(args, out=out, now=now)
    if args.command == "release-test-override":
        return run_release_test_override(args, out=out, now=now, factory=release_test_factory)
    if args.command == "single-account-check":
        result = (single_check_factory or build_single_account_check)().run(actor=args.owner_id, lock_id=args.lock_id, confirmed=args.yes)
        print(f"{result.outcome.upper()}: {result.detail}", file=out)
        for step in result.steps:
            print(f"  - {step}", file=out)
        return 0 if result.passed else 3 if result.outcome == "refused" else 4
    if args.command == "freeze-lock":
        service = freeze_factory()
        result = service.run(actor=args.owner_id, lock_id=args.lock_id, frozen=args.state, confirmed=args.yes)
        print(f"{describe(result.outcome.value)} [outcome={result.outcome.value} audit={result.audit_id}]", file=out)
        return 0 if result.outcome.value in ("applied", "already_in_state") else 3 if result.refused else 4
    return 1
