#!/usr/bin/env python3
"""CLI entry point for the ETL Pipeline.

Usage:
    uv run python -m etl_pipeline.main bucknell.edu
    uv run python -m etl_pipeline.main udc.edu salisbury.edu
    uv run python -m etl_pipeline.main --help
"""

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

import logfire
import structlog

# Load .env before anything else — needed for LOGFIRE_TOKEN
load_dotenv()


def setup_observability(verbose: bool = False):
    """Configure logfire tracing and structlog structured logging."""
    has_logfire_token = bool(os.getenv("LOGFIRE_TOKEN"))

    # --- Logfire setup (traces + dashboard) ---
    if has_logfire_token:
        logfire.configure(
            service_name="etl-pipeline",
            service_version="0.1.0",
        )
        # Instrument Pydantic for automatic validation tracing
        logfire.instrument_pydantic()
        print(f"  → Logfire dashboard: https://logfire.pydantic.dev/etl-pipeline\n", file=sys.stderr)
    else:
        print("  → Logfire disabled (set LOGFIRE_TOKEN env var to enable the dashboard)", file=sys.stderr)

    # --- Structlog setup (structured JSON logs) ---
    timestamper = structlog.processors.TimeStamper(fmt="iso")

    # Build the structlog processor chain
    # wrap_for_formatter must be the LAST processor — it hands the event dict to stdlib
    # The renderer lives in ProcessorFormatter, NOT in the structlog chain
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
        # Wire structlog events into logfire spans (before wrap_for_formatter)
        structlog_processors.append(logfire.StructlogProcessor())

    # wrap_for_formatter: the bridge between structlog and stdlib
    structlog_processors.append(structlog.stdlib.ProcessorFormatter.wrap_for_formatter)

    structlog.configure(
        processors=structlog_processors,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    # Wire standard library logging into structlog
    level = logging.DEBUG if verbose else logging.INFO

    # The renderer lives ONLY in ProcessorFormatter — used for BOTH structlog and stdlib loggers
    renderer = structlog.dev.ConsoleRenderer() if verbose else structlog.processors.JSONRenderer()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[
                # Process stdlib-native log records before they enter the main chain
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

    # Also send stdlib logging to logfire
    if has_logfire_token:
        logging.getLogger().addHandler(logfire.LogfireLoggingHandler())

    # Suppress noisy library logs
    logging.getLogger("crawl4ai").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="ETL Pipeline — Extract university admissions and tuition data from university domains.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  uv run python -m etl_pipeline.main bucknell.edu
  uv run python -m etl_pipeline.main udc.edu salisbury.edu -o ./my_output
  uv run python -m etl_pipeline.main bucknell.edu --verbose
        """,
    )
    parser.add_argument(
        "domains",
        nargs="+",
        help="One or more university domain names (e.g., bucknell.edu)",
    )
    parser.add_argument(
        "-o", "--output-dir",
        type=Path,
        default=Path(__file__).parent.parent / "output",
        help="Output directory for JSON results (default: output/)",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable verbose/debug logging",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Disable LLM extraction (rules-based only)",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    setup_observability(verbose=args.verbose)

    logger = structlog.get_logger("etl_pipeline")

    if args.no_llm:
        os.environ["GEMINI_API_KEY"] = ""
        logger.info("llm_extraction_disabled", reason="--no-llm flag set")

    logger.info("pipeline_start", domains=args.domains, output_dir=str(args.output_dir.resolve()))

    from etl_pipeline.pipeline.orchestrator import run_pipeline

    results = asyncio.run(run_pipeline(args.domains, output_dir=args.output_dir))

    # Summary
    success = sum(1 for r in results if r is not None)
    failed = len(args.domains) - success
    logger.info("pipeline_complete", domains=len(args.domains), succeeded=success, failed=failed)

    print(f"\n{'='*50}")
    print(f"Pipeline complete: {success} succeeded, {failed} failed")
    print(f"Output directory: {args.output_dir.resolve()}")
    if os.getenv("LOGFIRE_TOKEN"):
        print(f"Dashboard: https://logfire.pydantic.dev/etl-pipeline")
    print(f"{'='*50}")

    # Ensure logfire flushes all pending spans before exit
    if os.getenv("LOGFIRE_TOKEN"):
        logfire.force_flush()


if __name__ == "__main__":
    main()
