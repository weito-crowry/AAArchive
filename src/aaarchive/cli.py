"""AAArchiveの最小CLI。"""

import argparse
from collections.abc import Sequence

from aaarchive import __version__


def main(argv: Sequence[str] | None = None) -> int:
    """ヘルプとバージョンを提供する。"""
    parser = argparse.ArgumentParser(prog="aaarchive", description="AAArchive")
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.parse_args(argv)
    return 0
