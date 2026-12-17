"""
vāk — Evaluation Suite (§12)

Runs the labelled test set (evals/transcripts_eval.json) against the extraction engine and checks:
1. Commitment extraction recall (target >= 85%)
2. False-commitment rate (target <= 5%)
3. Type classification accuracy (target >= 90%)
4. Due-date resolution accuracy including 'kal' (target >= 90%)
"""

import sys
import json
import asyncio
from pathlib import Path
from datetime import datetime
from typing import Any

# Add backend directory to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.llm.extraction import extract_commitments_from_text


async def run_evaluation(verbose: bool = True) -> dict[str, Any]:
    dataset_path = Path(__file__).resolve().parent / "transcripts_eval.json"
    with open(dataset_path, "r", encoding="utf-8") as f:
        cases = json.load(f)

    total_cases = len(cases)
    print(f"\n==================================================")
    print(f"  VĀK EVALUATION SUITE (§12)")
    print(f"  Total Labelled Test Cases: {total_cases}")
    print(f"==================================================\n")

    total_expected_commitments = 0
    recalled_commitments = 0
    total_extracted_commitments = 0
    false_commitments = 0

    total_type_evaluations = 0
    correct_types = 0

    total_due_evaluations = 0
    correct_due_evaluations = 0

    results_detail = []

    for i, case in enumerate(cases, 1):
        cid = case["id"]
        text = case["session_text"]
        ref_now = datetime.fromisoformat(case["reference_now"])
        expected_items = case["expected_items"]
        notes = case.get("notes", "")

        # Run extraction
        try:
            extraction = await extract_commitments_from_text(
                session_text=text,
                reference_now=ref_now
            )
            extracted_items = extraction.items
        except Exception as e:
            print(f"[{cid}] ERROR during extraction: {e}")
            extracted_items = []

        # 1. Commitment Recall & False Commitments
        exp_comms = [it for it in expected_items if it.get("is_commitment", False)]
        total_expected_commitments += len(exp_comms)

        ext_comms = [it for it in extracted_items if it.type == "commitment"]
        total_extracted_commitments += len(ext_comms)

        # Check recall
        case_recalled = 0
        for exp in exp_comms:
            # Check if any extracted commitment matches keywords
            match_found = False
            for ext in ext_comms:
                keywords = exp.get("text_en_keywords", [])
                if any(kw.lower() in ext.text_en.lower() or kw.lower() in ext.quote.lower() for kw in keywords):
                    match_found = True
                    break
            if match_found:
                case_recalled += 1
                recalled_commitments += 1

        # Check false commitments
        case_false = 0
        if not exp_comms:
            # Case expects zero commitments. Any extracted commitment is false!
            case_false = len(ext_comms)
            false_commitments += case_false
        else:
            # Check if more commitments extracted than expected or non-matching
            if len(ext_comms) > len(exp_comms):
                diff = len(ext_comms) - len(exp_comms)
                case_false += diff
                false_commitments += diff

        # 2. Type classification evaluation
        case_type_ok = True
        for exp in expected_items:
            total_type_evaluations += 1
            exp_type = exp["type"]
            keywords = exp.get("text_en_keywords", [])
            # Find corresponding extracted item
            matched_ext = None
            for ext in extracted_items:
                if any(kw.lower() in ext.text_en.lower() or kw.lower() in ext.quote.lower() for kw in keywords):
                    matched_ext = ext
                    break

            if matched_ext and matched_ext.type == exp_type:
                correct_types += 1
            else:
                case_type_ok = False

        # If expected is empty (e.g. negation), check if extracted is empty
        if not expected_items:
            total_type_evaluations += 1
            if not extracted_items or all(it.type != "commitment" for it in extracted_items):
                correct_types += 1
            else:
                case_type_ok = False

        # 3. Due Date Resolution
        case_due_ok = True
        for exp in expected_items:
            exp_due = exp.get("due")
            if not exp_due or not exp_due.get("raw_contains"):
                continue

            total_due_evaluations += 1
            # Find matching extracted item
            matched_ext = None
            keywords = exp.get("text_en_keywords", [])
            for ext in extracted_items:
                if any(kw.lower() in ext.text_en.lower() or kw.lower() in ext.quote.lower() for kw in keywords):
                    matched_ext = ext
                    break

            if not matched_ext or not matched_ext.due:
                case_due_ok = False
                continue

            due_correct = True
            # Check ambiguity match if expected
            if exp_due.get("ambiguous", False) and not matched_ext.due.ambiguous:
                due_correct = False

            # Check target date offset if expected
            expected_offset = exp_due.get("target_date_offset_days")
            if expected_offset is not None and matched_ext.due.resolved_iso:
                res_dt = datetime.fromisoformat(matched_ext.due.resolved_iso)
                actual_offset = (res_dt.date() - ref_now.date()).days
                if actual_offset != expected_offset:
                    due_correct = False

            if due_correct:
                correct_due_evaluations += 1
            else:
                case_due_ok = False

        status_flag = "PASS" if (case_recalled == len(exp_comms) and case_false == 0 and case_type_ok and case_due_ok) else "WARN"
        if verbose:
            print(f"[{status_flag}] Case {i:02d} ({cid}): '{text[:50]}...' — Notes: {notes}")
            if status_flag == "WARN":
                print(f"       Expected: {[e['type'] for e in expected_items]}, Extracted: {[e.type for e in extracted_items]}")

    # Final Metric Calculations
    recall_rate = (recalled_commitments / total_expected_commitments * 100) if total_expected_commitments else 100.0
    false_comm_rate = (false_commitments / max(total_extracted_commitments, 1) * 100)
    type_acc = (correct_types / total_type_evaluations * 100) if total_type_evaluations else 100.0
    due_acc = (correct_due_evaluations / total_due_evaluations * 100) if total_due_evaluations else 100.0

    print("\n==================================================")
    print("  FINAL EVALUATION RESULTS SUMMARY")
    print("==================================================")
    print(f"Commitment Recall:           {recall_rate:.1f}%  (Target: >= 85.0%)  {'✅ PASS' if recall_rate >= 85.0 else '❌ FAIL'}")
    print(f"False-Commitment Rate:       {false_comm_rate:.1f}%  (Target: <= 5.0%)   {'✅ PASS' if false_comm_rate <= 5.0 else '❌ FAIL'}")
    print(f"Type Classification Acc:     {type_acc:.1f}%  (Target: >= 90.0%)  {'✅ PASS' if type_acc >= 90.0 else '❌ FAIL'}")
    print(f"Due-Date Resolution Acc:     {due_acc:.1f}%  (Target: >= 90.0%)  {'✅ PASS' if due_acc >= 90.0 else '❌ FAIL'}")
    print("==================================================\n")

    return {
        "total_cases": total_cases,
        "commitment_recall": recall_rate,
        "false_commitment_rate": false_comm_rate,
        "type_classification_accuracy": type_acc,
        "due_date_accuracy": due_acc,
        "all_passed": (recall_rate >= 85.0 and false_comm_rate <= 5.0 and type_acc >= 90.0 and due_acc >= 90.0)
    }


if __name__ == "__main__":
    results = asyncio.run(run_evaluation(verbose=True))
    if not results["all_passed"]:
        print("One or more evaluation targets did not pass. Check tuning.")
        sys.exit(1)
    else:
        print("All §12 extraction targets passed successfully!")
        sys.exit(0)
