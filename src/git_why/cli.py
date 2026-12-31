"""Command-line interface."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__
from .analyze import analyze, symbols_for
from . import discussions
from .github import enrich
from .gitio import WhyError
from .render import render


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="git-why",
        description="Collect evidence from Git history explaining why code looks the way it does. Offline by default.",
        epilog="Examples: git-why src/client.py | git-why src/client.py:10-40 | git-why src/client.py --symbol Client.fetch --format prompt",
    )
    p.add_argument("target", help="file, FILE:START-END, FILE:LINE, or FILE::SYMBOL")
    p.add_argument("-C", "--directory", metavar="DIR", help="run as if started in DIR; relative paths are resolved there")
    p.add_argument("-s", "--symbol", help="function, method, class or module-level variable")
    p.add_argument("-L", "--lines", metavar="START-END", help="select a 1-based inclusive line range")
    p.add_argument("--rev", default="HEAD", metavar="REV", help="analyze this commit, branch or tag (default: HEAD)")
    p.add_argument("-f", "--format", choices=("markdown", "json", "prompt"), default="markdown", help="output format (default: markdown)")
    p.add_argument("-o", "--output", metavar="FILE", help="write the dossier to FILE instead of stdout")
    p.add_argument("--max-chars", type=int, metavar="N", help="maximum output characters; 0 disables the limit (default: 24000 for prompt, unlimited otherwise)")
    p.add_argument("-n", "--limit", type=int, default=100, metavar="N", help="maximum number of recent changes to collect; 0 means all (default: 100)")
    p.add_argument("-U", "--context", type=int, default=3, metavar="N", help="diff context lines, 0-20 (default: 3)")
    p.add_argument("--order", choices=("newest", "oldest", "priority"), help="commit order (default: newest; prompt: oldest)")
    p.add_argument("-w", "--ignore-whitespace", action="store_true", help="ignore whitespace changes in history and blame")
    p.add_argument("--no-diff", action="store_true", help="omit diff hunks")
    p.add_argument("--include-code", action="store_true", help="include current code in Markdown or JSON (always included in prompt)")
    p.add_argument("--max-cochanged", type=int, default=15, metavar="N", help="maximum co-changing files to show (default: 15)")
    p.add_argument("--max-cochange-files", type=int, default=50, metavar="N", help="exclude commits touching more than N files from co-change counts (default: 50)")
    p.add_argument("--as-of", metavar="DATE", help="calculate line ages relative to DATE, e.g. 2026-12-30")
    p.add_argument("--github", action="store_true", help="fetch referenced GitHub issues and pull requests; uses GITHUB_TOKEN if set")
    p.add_argument("--github-repo", metavar="OWNER/REPO", help="GitHub repository for local references; overrides remote detection")
    p.add_argument("--github-limit", type=int, default=20, metavar="N", help="maximum GitHub references to fetch (default: 20)")
    p.add_argument("--github-comments", action="store_true", help="also fetch conversation comments; requires --github")
    p.add_argument("--discussions", action="append", default=[], metavar="FILE",
                   help="read issue discussions from a local JSON archive or saved JSON dossier (repeatable)")
    p.add_argument("--save-discussions", metavar="FILE",
                   help="save and merge discussions into a local JSON archive for offline reuse")
    p.add_argument("--list-symbols", action="store_true", help="list symbols detected in the file and exit")
    p.add_argument("-q", "--quiet", action="store_true", help="suppress warnings on stderr (warnings remain in the dossier)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def same_path(a: Path, b: Path) -> bool:
    return a.resolve() == b.resolve() or (a.exists() and b.exists() and a.samefile(b))


def check_archive_paths(args) -> None:
    destination = Path(args.save_discussions).expanduser()
    raw_target = args.target.split("::", 1)[0]
    candidates = [args.target, raw_target]
    if ":" in raw_target:
        candidates.append(raw_target.rsplit(":", 1)[0])
    base = Path(args.directory).expanduser() if args.directory else Path.cwd()
    for candidate in candidates:
        source = Path(candidate).expanduser()
        if not source.is_absolute():
            source = base / source
        if same_path(destination, source):
            raise WhyError("Discussion archive would overwrite the target source file.")
    if destination.exists() or destination.is_symlink():
        discussions.load(args.save_discussions, archive_only=True)


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.github_comments and not args.github:
        parser.error("--github-comments requires --github")
    if args.save_discussions and not (args.github or args.discussions):
        parser.error("--save-discussions requires --github or --discussions")
    if args.max_cochanged < 0:
        parser.error("--max-cochanged must be zero or greater")
    try:
        if args.list_symbols:
            symbols = symbols_for(args.target, directory=args.directory, rev=args.rev)
            if args.format == "json":
                text = json.dumps(symbols, ensure_ascii=False, indent=2) + "\n"
            else:
                text = "".join(f'{s["start"]:>5}-{s["end"]:<5} {s["kind"]:<9} {s["name"]}\n' for s in symbols)
                if not text:
                    text = "No symbols found.\n"
            warnings = []
        else:
            # Validate rendering options before doing network requests.
            if args.max_chars is not None:
                from .render import MIN_CHARS
                if args.max_chars != 0 and args.max_chars < MIN_CHARS:
                    raise WhyError(f"--max-chars must be 0 (unlimited) or at least {MIN_CHARS}.")
            archived = []
            archive_warnings = []
            if args.discussions:
                groups = []
                for path in args.discussions:
                    entries, notes = discussions.load(path)
                    groups.append(entries)
                    archive_warnings.extend(notes)
                archived = discussions.merge(groups)
            if args.save_discussions:
                check_archive_paths(args)
            dossier = analyze(
                args.target,
                directory=args.directory,
                symbol=args.symbol,
                lines=args.lines,
                rev=args.rev,
                limit=args.limit,
                context=args.context,
                ignore_whitespace=args.ignore_whitespace,
                as_of=args.as_of,
                max_cochange_files=args.max_cochange_files,
                github_repo=args.github_repo,
            )
            covered = []
            if args.discussions:
                dossier["warnings"].extend(archive_warnings)
                covered = discussions.apply(dossier, archived)
            if args.github:
                if covered:
                    enrich(dossier, limit=args.github_limit, comments=args.github_comments, skip=covered)
                else:
                    enrich(dossier, limit=args.github_limit, comments=args.github_comments)
            if args.save_discussions:
                discussions.save(args.save_discussions, dossier)
            text = render(
                dossier,
                format=args.format,
                max_chars=args.max_chars,
                order=args.order,
                include_diffs=not args.no_diff,
                include_code=args.include_code,
                max_cochanged=args.max_cochanged,
            )
            warnings = dossier["warnings"]

        if args.output and args.output != "-":
            output_path = Path(args.output).expanduser()
            for path in [*args.discussions, *([args.save_discussions] if args.save_discussions else [])]:
                if same_path(output_path, Path(path).expanduser()):
                    raise WhyError("Output file would overwrite a discussion archive.")
            # Avoid accidentally overwriting the source file being investigated.
            raw_target = args.target.split("::", 1)[0]
            candidates = [args.target, raw_target]
            if ":" in raw_target:
                candidates.append(raw_target.rsplit(":", 1)[0])
            base = Path(args.directory).expanduser() if args.directory else Path.cwd()
            for candidate in candidates:
                source = Path(candidate).expanduser()
                if not source.is_absolute():
                    source = base / source
                if output_path.resolve() == source.resolve():
                    raise WhyError("Output file would overwrite the target source file.")
            output_path.write_text(text, encoding="utf-8")
        else:
            sys.stdout.write(text)
        if warnings and not args.quiet:
            for warning in warnings:
                print(f"git-why: warning: {warning}", file=sys.stderr)
        return 0
    except WhyError as exc:
        print(f"git-why: error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        try:
            sys.stdout = open("/dev/null", "w")
        except OSError:
            pass
        return 0
    except OSError as exc:
        print(f"git-why: error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
