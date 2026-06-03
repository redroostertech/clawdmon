"""clawdmon command-line interface.

    clawdmon serve                      # run the HTTP ingest server
    clawdmon watch -- node server.js    # wrap a process, capture errors live
    clawdmon diagnose event.json        # diagnose a single event from a file/stdin
    clawdmon report                     # list known errors / reports
    clawdmon version
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import List, Optional

from . import __version__
from .config import Config
from .engine import Engine
from .ingest import normalize
from .schema import SchemaError


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = _build_parser()

    # `watch` takes a trailing command after `--`; split it out first so argparse
    # doesn't try to interpret the child command's flags. Global options may
    # precede the subcommand, so split on the first `--` wherever it appears.
    watch_cmd: List[str] = []
    if "--" in argv:
        idx = argv.index("--")
        watch_cmd = argv[idx + 1:]
        argv = argv[:idx]

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.command == "version" or args.version:
        print(f"clawdmon {__version__}")
        return 0

    cfg = _config_from_args(args)

    if args.command == "serve":
        return _cmd_serve(cfg)
    if args.command == "watch":
        return _cmd_watch(cfg, watch_cmd, args)
    if args.command == "diagnose":
        return _cmd_diagnose(cfg, args)
    if args.command == "report":
        return _cmd_report(cfg)
    if args.command == "init":
        return _cmd_init(cfg, args)
    if args.command == "run":
        return _cmd_run(args)

    parser.print_help()
    return 1


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="clawdmon", description="AI-native debugging.")
    p.add_argument("--version", action="store_true", help="print version and exit")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--config", help="path to JSON config file")
    p.add_argument("--tier", choices=["free", "pro"])
    p.add_argument("--llm-backend",
                   choices=["mock", "openai", "anthropic", "claude_code",
                            "codex", "cli"])
    p.add_argument("--repo", help="path to the source repo (for context + fixes)")

    sub = p.add_subparsers(dest="command")
    sub.add_parser("version")
    s = sub.add_parser("serve", help="run the HTTP ingest server")
    s.add_argument("--host")
    s.add_argument("--port", type=int)

    w = sub.add_parser("watch", help="wrap a process and capture its errors")
    w.add_argument("--language", help="language hint for parsing (python/node/...)")

    d = sub.add_parser("diagnose", help="diagnose a single event (file or '-')")
    d.add_argument("event", help="path to a JSON event, or '-' for stdin")
    d.add_argument("--source", default="auto",
                   choices=["auto", "native", "sentry", "otel", "ios"])

    sub.add_parser("report", help="list known errors and report paths")

    i = sub.add_parser("init",
                       help="detect this project and write clawdmon.json")
    i.add_argument("path", nargs="?", default=".",
                   help="project path (default: current dir)")
    i.add_argument("--no-ai", action="store_true",
                   help="skip the AI profiling pass (deterministic only)")
    i.add_argument("--force", action="store_true",
                   help="overwrite an existing clawdmon.json")

    r = sub.add_parser("run",
                       help="hands-free: capture this project per clawdmon.json")
    r.add_argument("path", nargs="?", default=".",
                   help="project path (default: current dir)")
    return p


def _config_from_args(args) -> Config:
    cfg = Config.load(path=getattr(args, "config", None))
    if getattr(args, "tier", None):
        cfg.tier = args.tier
    if getattr(args, "llm_backend", None):
        cfg.llm_backend = args.llm_backend
    if getattr(args, "repo", None):
        cfg.repo_path = args.repo
    if getattr(args, "host", None):
        cfg.host = args.host
    if getattr(args, "port", None):
        cfg.port = args.port
    cfg.validate()
    return cfg


def _cmd_serve(cfg: Config) -> int:
    from .server import serve

    serve(cfg)
    return 0


def _cmd_watch(cfg: Config, cmd: List[str], args) -> int:
    from .watch import run_watch

    if not cmd:
        print("usage: clawdmon watch -- <command> [args...]", file=sys.stderr)
        return 2
    engine = Engine(cfg)

    def on_event(event):
        if args.language:
            event.language = args.language
        try:
            result = engine.process(event)
            tag = "NEW" if result.is_new else "seen"
            if result.suppressed:
                tag = "suppressed"
            print(f"\n[clawdmon] {tag} {result.fingerprint} {result.title}",
                  file=sys.stderr)
            if result.report_path:
                print(f"[clawdmon] report: {result.report_path}", file=sys.stderr)
        except Exception as exc:  # never let clawdmon crash the watched app
            print(f"[clawdmon] error handling event: {exc}", file=sys.stderr)

    print(f"[clawdmon] watching: {' '.join(cmd)}", file=sys.stderr)
    return run_watch(cmd, on_event, language=args.language)


def _cmd_diagnose(cfg: Config, args) -> int:
    raw = sys.stdin.read() if args.event == "-" else _read_file(args.event)
    if raw is None:
        return 1
    try:
        if args.source in ("ios", "ips"):
            # .ips files are a header JSON line followed by a body JSON object,
            # so they need dedicated splitting rather than a single json.loads.
            from .ingest import parse_ips_text

            payload = parse_ips_text(raw)
            event = normalize(payload, source="ios")
        else:
            payload = json.loads(raw)
            event = normalize(payload, source=args.source)
    except (json.JSONDecodeError, SchemaError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    engine = Engine(cfg)
    result = engine.process(event)
    print(json.dumps({
        "fingerprint": result.fingerprint,
        "title": result.title,
        "diagnosed": result.diagnosed,
        "report": result.report_path,
        "occurrences": result.occurrences,
        "pipeline": result.pipeline_result,
    }, indent=2))
    if result.report_path:
        print(f"\nReport written to {result.report_path}", file=sys.stderr)
    return 0


def _cmd_report(cfg: Config) -> int:
    engine = Engine(cfg)
    occ = engine.store.all()
    if not occ:
        print("No errors recorded yet.")
        return 0
    print(f"{'COUNT':>6}  {'FINGERPRINT':<16}  TITLE")
    for o in sorted(occ.values(), key=lambda x: -x.count):
        print(f"{o.count:>6}  {o.fingerprint:<16}  {o.title}")
        if o.report_path:
            print(f"        -> {o.report_path}")
    return 0


def _cmd_init(cfg: Config, args) -> int:
    from .project_init import init_project

    repo = args.path
    # args.llm_backend is None unless the user explicitly passed --llm-backend,
    # so an explicit "mock" is honored rather than auto-upgraded.
    result = init_project(repo, cfg, use_ai=not args.no_ai, force=args.force,
                          explicit_backend=getattr(args, "llm_backend", None))

    if result.detection is None:
        print(f"No known project type detected in {repo!r}.", file=sys.stderr)
        print("Add a clawdmon.json manually, or set a run_command and re-run.",
              file=sys.stderr)
        return 1

    d = result.detection
    print(f"Detected: {d.plugin} ({d.language}, confidence {d.confidence:.0%}) "
          f"via {', '.join(d.signals[:3])}")
    print(f"Diagnosis backend: {result.resolved_backend}")

    if result.skipped_existing:
        print("clawdmon.json already exists — re-run with --force to overwrite.",
              file=sys.stderr)
        return 0

    cr = result.configure
    for a in cr.actions:
        print(f"  • {a}")
    print(f"\nWrote {result.wrote_path}")
    if cr.manual_steps:
        print("\nNext steps:")
        for step in cr.manual_steps:
            print(f"  {step}")
    else:
        print(f"\nRun it hands-free:  clawdmon run {repo if repo != '.' else ''}".rstrip())
    return 0


def _cmd_run(args) -> int:
    from .project_run import run_project

    try:
        return run_project(args.path)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: invalid clawdmon.json: {exc}", file=sys.stderr)
        return 1


def _read_file(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError as exc:
        print(f"error: cannot read {path}: {exc}", file=sys.stderr)
        return None


if __name__ == "__main__":
    sys.exit(main())
