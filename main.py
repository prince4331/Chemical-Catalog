"""B2B Product & Chemical Catalog Auto-Factory.

Run the desktop app:          python main.py
Run a batch without the GUI:  python main.py --cli products.csv [--video] [--no-image] [--no-excel]
                                              [--website] [--facebook]
"""
from __future__ import annotations

import argparse
import queue
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def run_cli(args: argparse.Namespace) -> int:
    from core.config import PROJECT_ROOT, Settings
    from core.input_loader import load_file, parse_txt
    from core.models import JobOptions
    from core.pipeline import BatchRunner
    from core.utils import setup_logging

    setup_logging(PROJECT_ROOT / "logs")
    settings = Settings()
    src = Path(args.cli)
    items = load_file(src) if src.exists() else parse_txt(args.cli)
    if not items:
        print("No products found.")
        return 1
    opts = JobOptions(generate_ad_image=not args.no_image, generate_video=args.video,
                      export_excel=not args.no_excel, upload_website=args.website, post_facebook=args.facebook)
    if (opts.upload_website or opts.post_facebook) and not args.yes:
        answer = input(f"This will publish {len(items)} product(s) to "
                       f"{'website ' if opts.upload_website else ''}{'Facebook' if opts.post_facebook else ''}. "
                       "Continue? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            return 1
    events: "queue.Queue" = queue.Queue()
    runner = BatchRunner(settings, events)
    runner.start(items, opts)
    try:
        runner.join()
    except KeyboardInterrupt:
        runner.stop()
        runner.join()
    failed = 0
    for job in runner.jobs:
        print(f"- {job.name}: {job.status}" + (f"  ({'; '.join(job.errors)})" if job.errors else ""))
        failed += job.status == "failed"
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="B2B Product & Chemical Catalog Auto-Factory")
    parser.add_argument("--cli", metavar="FILE_OR_NAME", help="run headless on a .txt/.csv file or one product name")
    parser.add_argument("--video", action="store_true", help="also make the promo video")
    parser.add_argument("--no-image", action="store_true", help="skip the ad image")
    parser.add_argument("--no-excel", action="store_true", help="skip the Excel export")
    parser.add_argument("--website", action="store_true", help="upload to the website")
    parser.add_argument("--facebook", action="store_true", help="post to the Facebook Page")
    parser.add_argument("--yes", action="store_true", help="don't ask before publishing")
    args = parser.parse_args()
    if args.cli:
        return run_cli(args)
    try:
        from ui.app import run
    except ImportError as exc:
        print(f"Could not start the GUI ({exc}).\nInstall the requirements: pip install -r requirements.txt\n"
              "On Ubuntu also: sudo apt install python3-tk")
        return 1
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
