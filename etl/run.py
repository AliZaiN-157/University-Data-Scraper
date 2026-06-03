#!/usr/bin/env python3
"""
CLI entry point for the refactored ETL Pipeline.

Usage:
    python etl/run.py --domain bucknell.edu
    python etl/run.py --domain bucknell.edu --domain udc.edu --domain salisbury.edu
    python etl/run.py --domain bucknell.edu --output ./results
    python -m etl.run --domain bucknell.edu
"""

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

import logfire
import structlog
from dotenv import load_dotenv

# Load .env before anything else
load_dotenv()


def setup_observability(verbose: bool = False):
    """Configure logfire tracing and structlog structured logging."""
    has_logfire_token = bool(os.getenv("LOGFIRE_TOKEN"))

    # Logfire setup (traces + dashboard)
    if has_logfire_token:
        logfire.configure(
            service_name="etl-pipeline",
            service_version="0.2.0",
        )
        logfire.instrument_pydantic()
        print(f"  → Logfire dashboard enabled\n", file=sys.stderr)
    else:
        print("  → Logfire disabled (set LOGFIRE_TOKEN env var to enable the dashboard)", file=sys.stderr)

    # --- Structlog setup ---
    timestamper = structlog.processors.TimeStamper(fmt="iso")

    structlog_processors = [
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        timestamper,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    if has_logfire_token:
        structlog_processors.append(logfire.StructlogProcessor())

    structlog_processors.append(structlog.stdlib.ProcessorFormatter.wrap_for_formatter)

    structlog.configure(
        processors=structlog_processors,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    level = logging.DEBUG if verbose else logging.INFO
    renderer = structlog.dev.ConsoleRenderer() if verbose else structlog.processors.JSONRenderer()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[
                structlog.stdlib.add_log_level,
                timestamper,
            ],
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                renderer,
            ],
        )
    )

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(level)

    if has_logfire_token:
        logging.getLogger().addHandler(logfire.LogfireLoggingHandler())

    # Suppress noisy library logs
    logging.getLogger("crawl4ai").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="ETL Pipeline — Extract university admissions and tuition data.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python etl/run.py --domain bucknell.edu
  python etl/run.py --domain bucknell.edu --domain udc.edu --domain salisbury.edu
  python etl/run.py --domain bucknell.edu --output ./results
        """,
    )
    parser.add_argument(
        "--domain",
        action="append",
        required=True,
        dest="domains",
        help="University domain to process (can be specified multiple times)",
    )
    parser.add_argument(
        "-o", "--output",
        type=Path,
        dest="output_dir",
        default=None,
        help="Output directory for JSON results (default: ./output/)",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable verbose/debug logging",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    setup_observability(verbose=args.verbose)

    logger = structlog.get_logger("etl_pipeline")
    logger.info("pipeline_start", domains=args.domains, output_dir=str(args.output_dir or "default"))

    from etl.pipeline import run_pipeline

    results = asyncio.run(run_pipeline(args.domains, output_dir=args.output_dir))

    success = sum(1 for r in results if r is not None)
    failed = len(args.domains) - success
    logger.info("pipeline_complete", domains=len(args.domains), succeeded=success, failed=failed)

    print(f"\n{'=' * 50}")
    print(f"Pipeline complete: {success} succeeded, {failed} failed")
    if args.output_dir:
        print(f"Output directory: {args.output_dir.resolve()}")
    else:
        print(f"Output directory: {Path(__file__).parent.parent / 'output'}")
    if os.getenv("LOGFIRE_TOKEN"):
        print(f"Dashboard: https://logfire.pydantic.dev/etl-pipeline")
    print(f"{'=' * 50}")

    if os.getenv("LOGFIRE_TOKEN"):
        logfire.force_flush()


if __name__ == "__main__":
    main()
