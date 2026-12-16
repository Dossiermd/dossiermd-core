"""Fixed synthetic inputs shared by host and restricted-runtime regressions."""

import json


def candidate_input(case, size):
    payload = None
    mode = "extract"
    if case == "extract_repeated_line":
        text = "Weight 82 kg " * size
    elif case == "extract_numeric_line":
        text = "Temperature 37" + " " * size + "!"
    elif case == "extract_respiratory_suffix":
        text = "respirat" * size
    elif case == "extract_many_lines":
        text = ("header\n" * (size // 7)) + "x" * (size % 7)
    elif case in ("extract_candidate_flood", "extract_merge_flood"):
        text = "\n".join(
            f"Weight 82 kg 2025-01-{i // 1440 + 1:02} {i % 1440 // 60:02}:{i % 60:02}"
            for i in range(size)
        )
        if case == "extract_merge_flood":
            payload = json.dumps(
                {
                    "labs": [
                        {
                            "analyte": "sodium",
                            "analyte_label": "Sodium",
                            "value": 142,
                            "unit": "mmol/L",
                        }
                    ]
                }
            ).encode()
            mode = "review"
    elif case in ("extract_second_reader_rows", "extract_legacy_rows"):
        text = "Weight 82 kg"
        payload = json.dumps({"measurements": [{}] * size}).encode()
        mode = "second_read" if "second_reader" in case else "review"
    elif case in ("extract_second_reader_bytes", "extract_legacy_bytes"):
        text = "Weight 82 kg"
        payload = b" " * (200001 if "second_reader" in case else 200002)
        mode = "second_read" if "second_reader" in case else "review"
    elif case == "extract_second_reader_absent_context":
        text = "heart rate\n" * (size // 11)
        payload = json.dumps(
            {"measurements": [{"metric_type": "heart_rate", "value": i + 1} for i in range(2000)]}
        ).encode()
        mode = "second_read"
    elif case == "extract_second_reader_context":
        text = "\n".join(f"heart rate {i}" for i in range(size))
        payload = json.dumps(
            {"measurements": [{"metric_type": "heart_rate", "value": i} for i in range(size)]}
        ).encode()
        mode = "second_read"
    else:
        raise ValueError("unknown_case")
    return text, payload, mode


def voice_input(case, size):
    return {
        "voice_journal_suffix": lambda: "journal: felt well" + "." * size,
        "voice_numeric_flood": lambda: "weight " + ("9 " * (size // 2)),
        "voice_long_digits": lambda: "weight " + "9" * size + " kg",
        "voice_nonfinite": lambda: "weight 1e999 kg",
        "voice_spoken_overflow": lambda: "weight one point " + "nine " * size,
    }[case]()
