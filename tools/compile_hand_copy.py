#!/usr/bin/env python3
"""Compile the Rt56 fork's hand-kept copy of the vanilla TTBE Romanian tree.

Rt56 does not ship romania_ttbe.txt and the HSL compiler takes one source
root, so the fork cannot hold a plain .include for it. Its source is
romania_ttbe.include.vanilla (ignored by the compiler). This tool stages that
source and the mod's macro libraries in a temporary directory, runs the HSL
compiler there with the vanilla game as the root, and copies the result to
the tracked romania_ttbe.txt.

Usage (from the core repo root):
  python tools/compile_hand_copy.py <mod_dir> "<Hearts of Iron IV>" [--check]

--check writes nothing and fails when the tracked .txt differs from a fresh
compile. Run it after a source, macro or vanilla change.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
DEFAULT_HSL = CORE.parent / "hsl"
TREE_DIR = Path("common/national_focus")
STEM = "romania_ttbe"
HEADER = (f"# Compiled from {STEM}.include.vanilla by tools/compile_hand_copy.py of the core.\n"
          "# Do not edit by hand.\n")


def compile_copy(mod_dir: Path, vanilla_root: Path, hsl_dir: Path) -> str:
    """Return the text the tracked copy should hold."""
    source = mod_dir / TREE_DIR / f"{STEM}.include.vanilla"
    if not source.is_file():
        raise SystemExit(f"error: no source {source}")
    python = hsl_dir / "venv" / "Scripts" / "python.exe"
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        (stage / TREE_DIR).mkdir(parents=True)
        shutil.copy(source, stage / TREE_DIR / f"{STEM}.include")
        for library in (mod_dir / "common").glob("*.hml"):
            shutil.copy(library, stage / "common" / library.name)
        run = subprocess.run(
            [str(python if python.is_file() else sys.executable), "-B",
             str(hsl_dir / "compiler.py"), str(stage), str(vanilla_root)],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        out = stage / TREE_DIR / f"{STEM}.txt"
        if run.returncode != 0 or not out.is_file():
            raise SystemExit(f"error: HSL compile failed\n{run.stdout}{run.stderr}")
        # The compiler's first line marks a generated file, and its orphan
        # pruning deletes a marked .txt that has no sibling source.
        body = out.read_text(encoding="utf-8").split("\n", 1)[1]
    return HEADER + body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compile the hand-kept romania_ttbe.txt copy.")
    parser.add_argument("mod_dir", type=Path)
    parser.add_argument("vanilla_root", type=Path)
    parser.add_argument("--hsl", type=Path, default=DEFAULT_HSL, help="HSL compiler directory")
    parser.add_argument("--check", action="store_true", help="compare only; write nothing")
    args = parser.parse_args(argv)
    want = compile_copy(args.mod_dir.resolve(), args.vanilla_root.resolve(), args.hsl.resolve())
    target = args.mod_dir / TREE_DIR / f"{STEM}.txt"
    if args.check:
        if not target.is_file() or target.read_text(encoding="utf-8-sig") != want:
            print(f"error: {target.name} differs from a fresh compile; run without --check")
            return 1
        print(f"{target.name} matches its source")
        return 0
    target.write_text(want, encoding="utf-8")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
