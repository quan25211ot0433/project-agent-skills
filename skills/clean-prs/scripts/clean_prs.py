#!/usr/bin/env python3
"""Deterministic CLI controller for pull-request backlog discovery, plan sync, queuing, and receipts."""
from __future__ import annotations
import argparse, json, re, sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import NoReturn

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import baseline_scanner  # noqa: E402
import gh_inventory  # noqa: E402
import plan_writer  # noqa: E402

_RANGE_RE = re.compile(r'^(\d+)\.\.(\d+)$')


class _UsageError(Exception):
    """Raised on invalid CLI arguments or primary-checkout write refusal."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _UsageError(message)


def _add_filter_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('--open-only', action='store_true', help='Include only OPEN pull requests')
    parser.add_argument('--range', dest='pr_range', metavar='A..B', help='Inclusive pull-request range A..B')
    parser.add_argument('--pr', action='extend', nargs='+', type=int, metavar='N', help='Explicit PR number(s)')


def _parse_filters(args: argparse.Namespace) -> tuple[bool, tuple[int, int] | None, list[int] | None, dict[str, object] | None]:
    if int(bool(args.open_only)) + int(args.pr_range is not None) + int(bool(args.pr)) > 1:
        raise _UsageError('Cannot combine --open-only, --range, and --pr')
    if args.open_only:
        return True, None, None, {'open_only': True}
    if args.pr_range is not None:
        match = _RANGE_RE.match(args.pr_range.strip())
        if not match:
            raise _UsageError(f'Invalid --range {args.pr_range!r}; expected A..B with positive integers')
        start, end = int(match.group(1)), int(match.group(2))
        if start < 1 or start > end:
            raise _UsageError(f'Invalid --range {args.pr_range!r}; require 1 <= start <= end')
        return False, (start, end), None, {'range': f'{start}..{end}'}
    if args.pr:
        if any(num < 1 for num in args.pr):
            raise _UsageError('--pr values must be positive integers')
        prs = sorted(set(args.pr))
        return False, None, prs, {'prs': prs}
    return False, None, None, None


def _parse_findings(args: argparse.Namespace) -> list[dict[str, object]] | None:
    raw = Path(args.findings_file).read_text(encoding='utf-8') if args.findings_file is not None else args.findings_json
    if raw is None:
        return None
    parsed = json.loads(raw)
    if not isinstance(parsed, list) or any(not isinstance(item, dict) for item in parsed):
        raise ValueError('Findings payload must be a JSON array of objects')
    return parsed


def _build_parser() -> _Parser:
    parser = _Parser(prog='clean_prs.py', description='Deterministic pull-request plan sync and audit queue controller.')
    sub = parser.add_subparsers(dest='subcommand', required=True, parser_class=_Parser)
    disc = sub.add_parser('discover', help='Read-only PR cohort and baseline discovery')
    disc.add_argument('--root', required=True, type=Path)
    _add_filter_args(disc)
    disc.add_argument('--fixture-prs', type=Path, default=None)
    disc.add_argument('--json', action='store_true')

    sync = sub.add_parser('sync-plan', help='Create or refresh co-located clean-prs plan bundle')
    sync.add_argument('--root', required=True, type=Path)
    sync.add_argument('--plan-dir', default=None)
    sync.add_argument('--slug', default='clean-prs')
    _add_filter_args(sync)
    sync.add_argument('--dry-run', action='store_true')
    sync.add_argument('--allow-primary-checkout', action='store_true')
    sync.add_argument('--fixture-prs', type=Path, default=None)
    sync.add_argument('--now-iso', default=None)
    sync.add_argument('--json', action='store_true')

    nxt = sub.add_parser('next', help='Select next read-only audit batch or sequential execution item')
    nxt.add_argument('--root', required=True, type=Path)
    nxt.add_argument('--plan-dir', required=True)
    nxt.add_argument('--phase', required=True, choices=('audit', 'execute'))
    nxt.add_argument('--batch-size', type=int, default=4)
    nxt.add_argument('--json', action='store_true')

    rec = sub.add_parser('record', help='Record audit or execution verdict for a pull request')
    rec.add_argument('--root', required=True, type=Path)
    rec.add_argument('--plan-dir', required=True)
    rec.add_argument('--pr', required=True, type=int)
    rec.add_argument('--verdict', required=True)
    fg = rec.add_mutually_exclusive_group()
    fg.add_argument('--findings-file', type=Path, default=None)
    fg.add_argument('--findings-json', default=None)
    for opt in ('--head-sha', '--merge-sha', '--ci-run-id', '--worktree', '--now-iso'):
        rec.add_argument(opt, default=None)
    rec.add_argument('--remediation-pr', type=int, default=None)
    rec.add_argument('--notes', default='')
    rec.add_argument('--allow-primary-checkout', action='store_true')
    rec.add_argument('--json', action='store_true')

    summ = sub.add_parser('summary', help='Render receipt table and aggregate verdict counts')
    summ.add_argument('--root', required=True, type=Path)
    summ.add_argument('--plan-dir', required=True)
    summ.add_argument('--json', action='store_true')
    return parser


def _emit_error(exc: BaseException, want_json: bool) -> None:
    print(json.dumps({'ok': False, 'error': str(exc)})) if want_json else print(f'error: {exc}', file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    want_json = '--json' in raw_argv
    try:
        args = _build_parser().parse_args(raw_argv)
        want_json = bool(getattr(args, 'json', False))
        if args.subcommand == 'discover':
            open_only, pr_range, explicit_prs, _ = _parse_filters(args)
            baseline = baseline_scanner.scan_baselines(args.root)
            origin_sha, cohort = gh_inventory.collect_cohort(
                args.root, baseline, open_only=open_only, pr_range=pr_range,
                explicit_prs=explicit_prs, fixture_prs=args.fixture_prs,
            )
            payload = {
                'origin_main_sha': origin_sha, 'active_plan_dir': baseline.active_plan_dir,
                'highest_seeded_baseline_pr': baseline.highest_certified_pr, 'cohort_count': len(cohort),
                'dispositions': dict(Counter(item.disposition for item in cohort)),
                'prs': [asdict(item) for item in cohort],
            }
            if want_json:
                print(json.dumps(payload))
            else:
                print(f'origin/main={origin_sha} baseline_pr={baseline.highest_certified_pr} cohort={len(cohort)}')
                for item in cohort:
                    print(f"#{item.number}\t{item.state}\t{item.disposition}\t{item.checks_summary.get('state')}\t{item.title}")
        elif args.subcommand == 'sync-plan':
            open_only, pr_range, explicit_prs, filters = _parse_filters(args)
            plan_writer.enforce_worktree_write_guard(
                args.root, dry_run=args.dry_run, allow_primary_checkout=args.allow_primary_checkout,
            )
            baseline = baseline_scanner.scan_baselines(args.root)
            origin_sha, cohort = gh_inventory.collect_cohort(
                args.root, baseline, open_only=open_only, pr_range=pr_range,
                explicit_prs=explicit_prs, fixture_prs=args.fixture_prs,
            )
            res = plan_writer.sync_plan_bundle(
                args.root, baseline, origin_sha, cohort, plan_dir=args.plan_dir, slug=args.slug,
                filters=filters, dry_run=args.dry_run, allow_primary_checkout=args.allow_primary_checkout,
                now_iso=args.now_iso,
            )
            print(json.dumps(res) if want_json else f"plan_dir={res['plan_dir']} dry_run={res['dry_run']} cohort={res['cohort_count']}")
        elif args.subcommand == 'next':
            if args.batch_size < 1:
                raise _UsageError('--batch-size must be >= 1')
            res = plan_writer.select_next_queue(args.root, args.plan_dir, phase=args.phase, batch_size=args.batch_size)
            print(json.dumps(res) if want_json else '\n'.join(f"#{i['number']}\t{i['state']}\t{i['disposition']}\t{i['verdict']}" for i in res['items']))
        elif args.subcommand == 'record':
            if args.pr < 1:
                raise _UsageError('--pr must be >= 1')
            if args.remediation_pr is not None and args.remediation_pr < 1:
                raise _UsageError('--remediation-pr must be >= 1')
            res = plan_writer.record_pr_outcome(
                args.root, args.plan_dir, pr_number=args.pr, verdict=args.verdict.strip().upper(),
                findings=_parse_findings(args), head_sha=args.head_sha, merge_sha=args.merge_sha,
                ci_run_id=args.ci_run_id, remediation_pr=args.remediation_pr, worktree=args.worktree,
                notes=args.notes, allow_primary_checkout=args.allow_primary_checkout, now_iso=args.now_iso,
            )
            print(json.dumps(res) if want_json else f"pr=#{res['pr']} verdict={res['verdict']} status={res['status']}")
        else:
            res = plan_writer.build_summary(args.root, args.plan_dir)
            print(json.dumps(res) if want_json else f"{res['markdown_table']}\n\nstatus={res['status']} total={res['total']} counts={json.dumps(res['counts'])}")
        return 0
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else (0 if exc.code is None else 2)
    except (_UsageError, plan_writer.PrimaryCheckoutError) as exc:
        _emit_error(exc, want_json)
        return 2
    except Exception as exc:
        _emit_error(exc, want_json)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
