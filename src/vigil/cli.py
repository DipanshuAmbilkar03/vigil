"""Command line interface.

`vigil ingest`, `vigil search`, `vigil analyze`, `vigil detect`, `vigil serve`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from vigil.api.deps import build_services
from vigil.config import get_settings
from vigil.rag.ingest import ingest_files
from vigil.vision.detector import load_observations
from vigil.vision.events import generate_events


def _services(settings=None):
    return build_services(settings or get_settings())


def _analyze_events(svc, events):
    reports = []
    for event in events:
        report = svc.agent.analyze(event)
        svc.repo.save_event(event)
        svc.repo.save_report(report)
        reports.append(report)
    return reports


def cmd_ingest(args: argparse.Namespace) -> int:
    svc = _services()
    result = ingest_files(
        [Path(path) for path in args.paths],
        svc.store,
        svc.embedder,
        replace=args.replace,
    )
    svc.retriever.invalidate()
    print(json.dumps(result.model_dump(), indent=2))
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    svc = _services()
    hits = svc.retriever.search(args.query, k=args.k)
    if not hits:
        print("no results — is the policy corpus ingested?")
        return 1
    for hit in hits:
        print(f"[{hit.rank}] {hit.clause_id}  {hit.title}  score={hit.score:.4f}")
        print(f"    {hit.text[:180]}...")
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    svc = _services()
    observations = load_observations(args.path)
    events = generate_events(observations, ppe_iou_threshold=svc.settings.ppe_iou_threshold)
    if not events:
        print("no hazards detected in this frame")
        return 0
    reports = _analyze_events(svc, events)
    payload = [report.model_dump(mode="json") for report in reports]
    print(json.dumps(payload, indent=2))
    return 0


def cmd_detect(args: argparse.Namespace) -> int:
    """Run the configured YOLO model on one image, then the full agent."""
    svc = _services()
    from vigil.vision.detector import build_detector, load_zones

    detector = build_detector(svc.settings)
    zones = load_zones(args.zones) if args.zones else {}
    observations = detector.detect(args.image, camera_id=args.camera_id, zones=zones)

    if args.observations_out:
        Path(args.observations_out).write_text(
            observations.model_dump_json(indent=2), encoding="utf-8"
        )

    events = generate_events(observations, ppe_iou_threshold=svc.settings.ppe_iou_threshold)
    if not events:
        print(f"no hazards detected in {args.image} ({len(observations.detections)} detections)")
        return 0

    reports = _analyze_events(svc, events)
    print(json.dumps([report.model_dump(mode="json") for report in reports], indent=2))
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    print(json.dumps(_services().repo.stats(), indent=2))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run("vigil.api.main:app", host=args.host, port=args.port, reload=args.reload)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vigil", description="Vision-grounded compliance copilot")
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest", help="ingest policy documents")
    ingest.add_argument("paths", nargs="+")
    ingest.add_argument("--replace", action="store_true", help="clear the index first")
    ingest.set_defaults(func=cmd_ingest)

    search = sub.add_parser("search", help="query the policy index")
    search.add_argument("query")
    search.add_argument("-k", type=int, default=5)
    search.set_defaults(func=cmd_search)

    analyze = sub.add_parser("analyze", help="analyse a recorded observation JSON")
    analyze.add_argument("path")
    analyze.set_defaults(func=cmd_analyze)

    detect = sub.add_parser("detect", help="run the YOLO detector on one image")
    detect.add_argument("image")
    detect.add_argument("--zones", help="JSON file with named restrict-zone polygons")
    detect.add_argument("--camera-id", default="cam-01")
    detect.add_argument("--observations-out", help="write the raw observations JSON")
    detect.set_defaults(func=cmd_detect)

    stats = sub.add_parser("stats", help="report statistics")
    stats.set_defaults(func=cmd_stats)

    serve = sub.add_parser("serve", help="run the API")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--reload", action="store_true")
    serve.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
