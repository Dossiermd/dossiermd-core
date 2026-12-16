"""End-to-end voice accuracy: speech → the Whisper sidecar → the grammar → expected action.

The text corpus (``tests/voice_corpus.py``) pins the PARSER. This pins the whole pipe, where
the residual errors live ("vitamin D" heard as "written indeed"). Manual / nightly — it needs a
running ai sidecar and a TTS engine, so it is not a per-PR test.

Audio is SYNTHESISED from the corpus (espeak-ng, or piper when ``--piper MODEL`` is given), so
no real patient recording is ever needed or stored. Synthetic speech is cleaner than a phone
mic, so treat the score as an upper bound; add consented human clips under
``tests/fixtures/voice/`` as ``<slug>.wav`` + ``<slug>.txt`` (the utterance) to widen it.

    python scripts/voice_eval.py --ai http://localhost:8001 [--limit 60] [--hints]

Reports word error rate and intent accuracy (the parse of the transcript matches the corpus
expectation), and prints every miss. Target: intent accuracy ≥ 95 %.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.voice_intent import parse_intent  # noqa: E402
from tests.voice_corpus import CASES, REGIMEN, build_context, mismatches  # noqa: E402


def _words(s: str) -> list[str]:
    # Case and punctuation aren't recognition errors ("Systolic 128," == "systolic 128").
    return re.sub(r"[^\w\s%/']", " ", s.lower()).split()


def _wer(ref: str, hyp: str) -> float:
    r, h = _words(ref), _words(hyp)
    d = [[0] * (len(h) + 1) for _ in range(len(r) + 1)]
    for i in range(len(r) + 1):
        d[i][0] = i
    for j in range(len(h) + 1):
        d[0][j] = j
    for i in range(1, len(r) + 1):
        for j in range(1, len(h) + 1):
            d[i][j] = min(
                d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (r[i - 1] != h[j - 1])
            )
    return d[-1][-1] / max(1, len(r))


def _synth(text: str, out: Path, piper: str | None) -> None:
    if piper:
        # A local operator tool with a fixed argv (the text goes to stdin): S603/S607 are moot.
        argv = ["piper", "--model", piper, "--output_file", str(out)]
        subprocess.run(argv, input=text.encode(), check=True, capture_output=True)  # noqa: S603
        return
    if not shutil.which("espeak-ng"):
        sys.exit("needs espeak-ng (apt install espeak-ng) or --piper MODEL")
    argv = ["espeak-ng", "-s", "150", "-w", str(out), text]
    subprocess.run(argv, check=True)  # noqa: S603


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ai", default="http://localhost:8001", help="ai sidecar base URL")
    ap.add_argument("--limit", type=int, default=0, help="only the first N corpus cases")
    ap.add_argument("--piper", default=None, help="a piper voice model (.onnx) instead of espeak")
    ap.add_argument("--hints", action="store_true", help="send the regimen names as hints")
    args = ap.parse_args()

    _vocab, _members, kwargs, names = build_context()
    hints = ", ".join(n for n, _k in REGIMEN) if args.hints else ""
    cases = [(say, want, opts) for say, want, opts in CASES]
    fixtures = ROOT / "tests" / "fixtures" / "voice"
    human = sorted(fixtures.glob("*.wav")) if fixtures.exists() else []
    if args.limit:
        cases = cases[: args.limit]

    total = ok = 0
    wer_sum = 0.0
    with tempfile.TemporaryDirectory() as tmp, httpx.Client(timeout=120) as client:
        jobs: list[tuple[str, Path, dict | None, dict]] = []
        for i, (say, want, opts) in enumerate(cases):
            wav = Path(tmp) / f"{i}.wav"
            _synth(say, wav, args.piper)
            jobs.append((say, wav, want, opts))
        for wav in human:
            jobs.append((wav.with_suffix(".txt").read_text().strip(), wav, None, {}))
        for say, wav, want, opts in jobs:
            with wav.open("rb") as fh:
                resp = client.post(
                    f"{args.ai.rstrip('/')}/transcribe",
                    files={"file": (wav.name, fh, "audio/wav")},
                    data={"prompt": hints} if hints else None,
                )
            resp.raise_for_status()
            heard = resp.json().get("text", "")
            wer_sum += _wer(say, heard)
            total += 1
            if want is None:
                print(f"  (human clip, WER only) {say!r} -> {heard!r}")
                continue
            got = parse_intent(heard, **kwargs, **opts)
            bad = mismatches(got, want, names)
            if bad:
                print(f"MISS {say!r}\n     heard {heard!r} -> {got.kind} {got.summary!r}: {bad}")
            else:
                ok += 1
    scored = total - len(human)
    print(f"\n{total} clips · mean WER {wer_sum / max(1, total):.1%}")
    print(f"intent accuracy {ok}/{scored} = {ok / max(1, scored):.1%} (target ≥ 95%)")
    return 0 if scored and ok / scored >= 0.95 else 1


if __name__ == "__main__":
    raise SystemExit(main())
