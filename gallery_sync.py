"""Refresh or resume the Isha image gallery on this computer."""
import argparse
import fcntl
import platform
import subprocess
import sys
from pathlib import Path

from gallery import DATA, connect, catalog_stats
from gallery_crawl import run as crawl
from gallery_media import main as verify, media_schema

ROOT = Path(__file__).resolve().parent


def build_labeler():
    if platform.system() != "Darwin":
        return False
    source = ROOT / "gallery_tools" / "label.m"
    binary = DATA / "labeler"
    if binary.exists() and binary.stat().st_mtime >= source.stat().st_mtime:
        return True
    # A macOS upgrade can leave older command line tools paired with a newer SDK.
    sdks = sorted(Path("/Library/Developer/CommandLineTools/SDKs").glob("MacOSX*.*.sdk"), reverse=True)
    for sdk in [None, *sdks]:
        command = ["clang", "-O2", "-fobjc-arc", "-framework", "Foundation", "-framework", "Vision"]
        if sdk:
            command.extend(["-isysroot", str(sdk)])
        try:
            result = subprocess.run([*command, str(source), "-o", str(binary)],capture_output=True)
        except FileNotFoundError:
            break
        if result.returncode == 0:
            return True
    print("Visual tagging requires the macOS Command Line Tools. Caption and article search are available.",flush=True)
    return False


def synchronize(refresh):
    DATA.mkdir(exist_ok=True)
    with (DATA / "sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if refresh:
            with connect() as db:
                media_schema(db)
                db.execute("DELETE FROM files WHERE state='failed'")
        crawl(refresh)
        verify()
        if build_labeler():
            subprocess.run([sys.executable, str(ROOT / "gallery_tools/label_images.py")], check=True)
        with connect() as db:
            print(catalog_stats(db),flush=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh",action="store_true",help="Revisit previously indexed pages and retry unavailable image links.")
    opts=parser.parse_args()
    try:
        synchronize(opts.refresh)
    except BlockingIOError:
        parser.exit(1,"A gallery import is already running.\n")
