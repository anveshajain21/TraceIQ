
"""Run TraceIQ against the public sample incident benchmark.

Ground truth is loaded only after each investigation has completed.
It is never passed to TraceIQ.
"""

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from agent.investigator import TraceIQInvestigator
from evaluations.metrics import aggregate_results, score_investigation


ROOT = Path(__file__).resolve().parents[1]

PUBLIC_INCIDENTS = ROOT / "sample_app" / "sample_data" / "incidents_public.json"
GROUND_TRUTH = ROOT / "evaluations" / "ground_truth" / "incidents_ground_truth.json"


def load_public_incidents() -> list[dict]:
    """Load only publicly available incident descriptions."""

    with PUBLIC_INCIDENTS.open("r", encoding="utf-8") as file:
        return json.load(file)["incidents"]


def load_ground_truth_for(incident_id: str) -> dict:
    """Load the isolated label for scoring after an investigation."""

    with GROUND_TRUTH.open("r", encoding="utf-8") as file:
        data = json.load(file)

    for item in data["incidents"]:
        if item["incident_id"] == incident_id:
            return item

    raise ValueError(f"No ground truth found for {incident_id}")


def run_benchmark(
    incident_id: str | None = None,
    max_iterations: int | None = None,
    output: Path | None = None,
) -> dict:
    """Run one or all public incidents and save benchmark results."""

    incidents = load_public_incidents()

    if incident_id:
        incidents = [
            item for item in incidents
            if item["incident_id"] == incident_id
        ]

        if not incidents:
            raise ValueError(f"Unknown incident ID: {incident_id}")

    investigator = TraceIQInvestigator(
        max_iterations=max_iterations
    )

    results = []

    for incident in incidents:
        current_id = incident["incident_id"]

        print(f"\n{'=' * 55}")
        print(f"Investigating {current_id}: {incident['title']}")
        print("=" * 55)

        start = time.perf_counter()

        # Only public incident information reaches the investigator.
        state = investigator.investigate(
    incident_id=current_id,
    incident_description=incident["description"],
    incident_context={
        "title": incident.get("title", ""),
        "reproduction_steps": incident.get("reproduction_steps", []),
    },
)

        elapsed = round(time.perf_counter() - start, 2)

        # Ground truth is loaded only after investigate() returns.
        ground_truth = load_ground_truth_for(current_id)

        result = score_investigation(state, ground_truth)
        result["investigation_status"] = state.investigation_status
        result["unresolved_questions"] = state.unresolved_questions
        result["selected_tools"] = state.selected_tools
        result["hypothesis_count"] = len(state.hypotheses)
        result["trace_events"] = [
          {
              "stage": event.stage,
              "summary": event.summary,
          }
          for event in state.investigation_trace
       ]
        result["elapsed_seconds"] = elapsed

        results.append(result)

        print(f"Expected status: {result['expected_status']}")
        print(f"Actual status:   {result['actual_status']}")
        print(f"Status correct:  {result['status_correct']}")
        print(f"Evidence recall: {result['evidence_source_recall']}")
        print(f"Tool calls:      {result['tool_calls']}")
        print(f"Iterations:      {result['iterations']}")
        print(f"Elapsed:         {elapsed}s")

    report = {
        "benchmark": "TraceIQ Sample Incident Benchmark",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "results": results,
        "aggregate": aggregate_results(results),
        "evaluation_notes": [
            "Ground truth is used only after investigation completion.",
            "Root-cause correctness requires manual review.",
            "Contradiction handling requires manual review.",
            "Results reflect the configured local LLM and runtime environment.",
        ],
    }

    output_path = output or ROOT / "evaluations" / "results.json"
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", encoding="utf-8") as file:
        json.dump(report, file, indent=2)

    print(f"\n{'=' * 55}")
    print("BENCHMARK SUMMARY")
    print("=" * 55)
    print(json.dumps(report["aggregate"], indent=2))
    print(f"\nResults saved to: {output_path}")

    return report


def main():
    parser = argparse.ArgumentParser(
        description="Run the TraceIQ incident benchmark."
    )

    parser.add_argument(
        "--incident-id",
        help="Run a single incident, e.g. INC-001. Default: all seven.",
    )
    parser.add_argument(
        "--max-iterations",
        type=int,
        help="Override the investigation iteration limit.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Optional output JSON path.",
    )

    args = parser.parse_args()

    run_benchmark(
        incident_id=args.incident_id,
        max_iterations=args.max_iterations,
        output=args.output,
    )


if __name__ == "__main__":
    main()
