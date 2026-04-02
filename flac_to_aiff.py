#!/usr/bin/env python3
import argparse
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from shutil import which

AUDIO_CODECS = {
    16: "pcm_s16be",
    24: "pcm_s24be",
    32: "pcm_s32be",
}

SKIP_UP_TO_DATE = "up-to-date"
SKIP_LINKED = "linked"
SKIP_EXISTS = "exists"
SKIP_NON_FLAC_IN_PLACE = "non-flac with --in-place"


@dataclass(frozen=True)
class Options:
    root: Path
    out_dir: Path | None
    in_place: bool
    bit_depth: int
    overwrite: bool
    extract_cover: bool
    dry_run: bool


@dataclass(frozen=True)
class ConversionPlan:
    source_path: Path
    output_path: Path
    needs_work: bool
    skip_reason: str | None = None


@dataclass(frozen=True)
class LinkPlan:
    source_path: Path
    output_path: Path
    needs_work: bool
    skip_reason: str | None = None


@dataclass
class Summary:
    converted: int = 0
    linked: int = 0
    skipped: int = 0
    failed: int = 0


def have_tool(name: str) -> bool:
    return which(name) is not None


def run_command(cmd: list[str], dry_run: bool = False) -> int:
    if dry_run:
        print("DRY-RUN:", " ".join(cmd))
        return 0
    return subprocess.run(cmd).returncode


def safe_mkdir(path: Path, dry_run: bool = False) -> None:
    if dry_run:
        print(f"DRY-RUN: mkdir -p {path}")
        return
    path.mkdir(parents=True, exist_ok=True)


def remove_path(path: Path, dry_run: bool = False) -> None:
    if dry_run:
        print(f"DRY-RUN: rm -f {path}")
        return
    path.unlink()


def iter_source_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        filenames.sort()
        base = Path(dirpath)
        files.extend(base / name for name in filenames)
    return files


def is_flac(path: Path) -> bool:
    return path.suffix.lower() == ".flac"


def build_output_path(source_path: Path, options: Options, suffix: str | None = None) -> Path:
    if options.in_place:
        assert suffix is not None
        return source_path.with_suffix(suffix)

    assert options.out_dir is not None
    relative_path = source_path.relative_to(options.root)
    if suffix is None:
        return options.out_dir / relative_path
    return options.out_dir / relative_path.with_suffix(suffix)


def plan_conversion(source_path: Path, output_path: Path, overwrite: bool) -> ConversionPlan:
    if overwrite or not output_path.exists():
        return ConversionPlan(source_path, output_path, needs_work=True)

    source_stat = source_path.stat()
    output_stat = output_path.stat()

    # Successful conversions copy the source timestamps to the AIFF, so a newer
    # FLAC reliably marks the output stale.
    if source_stat.st_mtime > output_stat.st_mtime:
        return ConversionPlan(source_path, output_path, needs_work=True)

    if output_stat.st_size == 0:
        return ConversionPlan(source_path, output_path, needs_work=True)

    return ConversionPlan(source_path, output_path, needs_work=False, skip_reason=SKIP_UP_TO_DATE)


def relative_link_target(source_path: Path, output_path: Path) -> str:
    return os.path.relpath(source_path, start=output_path.parent)


def plan_link(source_path: Path, output_path: Path, overwrite: bool) -> LinkPlan:
    if overwrite:
        return LinkPlan(source_path, output_path, needs_work=True)

    if not output_path.exists() and not output_path.is_symlink():
        return LinkPlan(source_path, output_path, needs_work=True)

    if output_path.is_symlink():
        if os.readlink(output_path) == relative_link_target(source_path, output_path):
            return LinkPlan(source_path, output_path, needs_work=False, skip_reason=SKIP_LINKED)
        return LinkPlan(source_path, output_path, needs_work=True)

    return LinkPlan(source_path, output_path, needs_work=False, skip_reason=SKIP_EXISTS)


def build_convert_command(plan: ConversionPlan, bit_depth: int) -> list[str]:
    codec = AUDIO_CODECS[bit_depth]

    # AIFF has uneven support for non-audio streams. The conservative approach is:
    # copy container metadata, copy audio-stream metadata, write ID3 tags for the
    # muxer, and keep only the first audio stream in the output file.
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(plan.source_path),
        "-map",
        "0:a:0",
        "-map_metadata",
        "0",
        "-map_metadata:s:a:0",
        "0:s:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-c:a",
        codec,
        "-write_id3v2",
        "1",
        "-id3v2_version",
        "3",
        str(plan.output_path),
    ]


def copy_timestamps(source_path: Path, output_path: Path, dry_run: bool) -> None:
    if dry_run:
        return
    shutil.copystat(source_path, output_path, follow_symlinks=True)


def extract_cover_art(source_path: Path, cover_path: Path, dry_run: bool) -> None:
    safe_mkdir(cover_path.parent, dry_run=dry_run)
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source_path),
        "-an",
        "-map",
        "0:v:0?",
        "-c",
        "copy",
        str(cover_path),
    ]
    run_command(cmd, dry_run=dry_run)


def maybe_extract_cover_art(source_path: Path, output_path: Path, dry_run: bool) -> None:
    png_cover = output_path.with_suffix(".cover.png")
    jpg_cover = output_path.with_suffix(".cover.jpg")
    extract_cover_art(source_path, png_cover, dry_run=dry_run)
    if not dry_run and not png_cover.exists():
        extract_cover_art(source_path, jpg_cover, dry_run=dry_run)


def convert_one(plan: ConversionPlan, options: Options) -> bool:
    if not plan.needs_work:
        return False

    safe_mkdir(plan.output_path.parent, dry_run=options.dry_run)
    if run_command(build_convert_command(plan, options.bit_depth), dry_run=options.dry_run) != 0:
        return False

    copy_timestamps(plan.source_path, plan.output_path, dry_run=options.dry_run)
    if options.extract_cover:
        maybe_extract_cover_art(plan.source_path, plan.output_path, dry_run=options.dry_run)
    return True


def link_one(plan: LinkPlan, dry_run: bool) -> bool:
    if not plan.needs_work:
        return False

    safe_mkdir(plan.output_path.parent, dry_run=dry_run)
    if plan.output_path.exists() or plan.output_path.is_symlink():
        remove_path(plan.output_path, dry_run=dry_run)

    target = relative_link_target(plan.source_path, plan.output_path)
    if dry_run:
        print(f"DRY-RUN: ln -s {target} {plan.output_path}")
        return True

    plan.output_path.symlink_to(target)
    return True


def fail(message: str) -> None:
    print(f"Error: {message}", file=sys.stderr)
    raise SystemExit(2)


def report_skip(reason: str, output_path: Path) -> None:
    print(f"SKIP ({reason}): {output_path}")


def process_flac(source_path: Path, options: Options, summary: Summary) -> None:
    output_path = build_output_path(source_path, options, suffix=".aiff")
    plan = plan_conversion(source_path, output_path, overwrite=options.overwrite)
    if convert_one(plan, options):
        summary.converted += 1
        print(f"OK: {source_path} -> {output_path}")
        return

    if plan.needs_work:
        summary.failed += 1
        print(f"FAIL: {source_path}", file=sys.stderr)
        return

    summary.skipped += 1
    report_skip(plan.skip_reason or SKIP_UP_TO_DATE, output_path)


def process_non_flac(source_path: Path, options: Options, summary: Summary) -> None:
    if options.in_place:
        summary.skipped += 1
        report_skip(SKIP_NON_FLAC_IN_PLACE, source_path)
        return

    output_path = build_output_path(source_path, options)
    plan = plan_link(source_path, output_path, overwrite=options.overwrite)
    if link_one(plan, dry_run=options.dry_run):
        summary.linked += 1
        print(f"LINK: {source_path} -> {output_path}")
        return

    if plan.needs_work:
        summary.failed += 1
        print(f"FAIL: {source_path}", file=sys.stderr)
        return

    summary.skipped += 1
    report_skip(plan.skip_reason or SKIP_EXISTS, output_path)


def process_file(source_path: Path, options: Options, summary: Summary) -> None:
    if is_flac(source_path):
        process_flac(source_path, options, summary)
        return
    process_non_flac(source_path, options, summary)


def parse_args() -> Options:
    parser = argparse.ArgumentParser(
        description="Recursively convert FLAC to AIFF and mirror non-FLAC files into an output tree."
    )
    parser.add_argument("root", help="Root directory containing source audio files.")
    parser.add_argument("dest", nargs="?", help="Optional output root. Equivalent to --out-dir.")
    parser.add_argument("--out-dir", help="Write outputs under this directory (mirrors tree).")
    parser.add_argument("--in-place", action="store_true", help="Write .aiff next to each .flac.")
    parser.add_argument(
        "--bit-depth",
        type=int,
        choices=sorted(AUDIO_CODECS),
        default=16,
        help="PCM bit depth for AIFF output.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Force reconversion or relinking even when outputs already look current.",
    )
    parser.add_argument(
        "--extract-cover",
        action="store_true",
        help="Extract embedded cover art to sidecar .cover.(png|jpg) files.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print commands without executing.")
    args = parser.parse_args()

    if args.dest and args.out_dir:
        fail("provide destination either positionally or with --out-dir, not both")

    out_dir_arg = args.out_dir or args.dest
    if args.in_place and out_dir_arg:
        fail("choose either --in-place or an output directory, not both")
    if not args.in_place and not out_dir_arg:
        fail("specify DEST, --out-dir, or --in-place")

    root = Path(args.root).expanduser().resolve()
    if not root.exists():
        fail(f"root path does not exist: {root}")
    if not root.is_dir():
        fail(f"root path is not a directory: {root}")

    out_dir = Path(out_dir_arg).expanduser().resolve() if out_dir_arg else None
    return Options(
        root=root,
        out_dir=out_dir,
        in_place=args.in_place,
        bit_depth=args.bit_depth,
        overwrite=args.overwrite,
        extract_cover=args.extract_cover,
        dry_run=args.dry_run,
    )


def main() -> int:
    options = parse_args()

    if not have_tool("ffmpeg"):
        fail("ffmpeg not found on PATH. Install it first (for example: brew install ffmpeg)")

    if options.out_dir is not None:
        safe_mkdir(options.out_dir, dry_run=options.dry_run)

    summary = Summary()
    for source_path in iter_source_files(options.root):
        process_file(source_path, options, summary)

    print(
        f"\nDone. converted={summary.converted} linked={summary.linked} "
        f"skipped={summary.skipped} failed={summary.failed}"
    )
    return 0 if summary.failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
