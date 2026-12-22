#!/usr/bin/env python3
"""Scan container images that are ALREADY released or pinned for known vulnerabilities.

A release build scans each image once, when it is built. A flaw published after that day is
not seen again until the next build. .github/workflows/image-scan.yml runs this weekly so the
images in use are looked at again.

    scan_images.py --release-json release.json            # every image a release map lists
    scan_images.py --compose docker-compose.yml           # every digest-pinned compose image
    scan_images.py --built kms                            # one image this repository builds
    scan_images.py --names                                # the names of BUILT (release workflow)
    scan_images.py --dockerfile kms                       # its Dockerfile and build target

``--platform linux/arm64`` reads that architecture from a registry image; Trivy reads
linux/amd64 otherwise, and an image pushed for one architecture has no other.

``--built`` builds one image of ``BUILT`` from the checkout, saves it to an archive and scans
the archive: the images a Compose install builds itself are never pulled, so a scan by
reference would not see them. One image per run, because the largest needs a runner's disk.

Per image, the pinned Trivy container runs twice over one shared cache: a REPORT of HIGH and
CRITICAL findings that have a fix (it fails only for a base system past its end of support),
then the GATE a release build applies (CRITICAL with a fix available, less the reviewed
exceptions in scripts/trivy/image-exceptions.yaml). Exit 1
when any image has a gated finding or an unsupported base system, when any scan could not run,
or when there was nothing to scan: a run never passes without having scanned.

The image list is data, not authority, and its signature is NOT checked here (whoever
publishes the map does that): each reference must be repository@sha256 in an expected
registry, and is passed to docker as one argument (no shell). Registry credentials, where
given, are mounted only for the expected registry namespace. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

_TRIVY_DIR = Path(__file__).resolve().parent / "trivy"
# The same pinned scanner security.yml runs: both read this Dockerfile's FROM line.
TRIVY = re.findall(r"^FROM (\S+)$", (_TRIVY_DIR / "Dockerfile").read_text(), re.MULTILINE)[0]
# Reviewed findings the gate lets through, each with its reason.
EXCEPTIONS = _TRIVY_DIR / "image-exceptions.yaml"
# Released images are published under the repository owner on GHCR (the Actions variable), as
# ghcr.io/<owner>/dossiermd-<name>. "example" is a placeholder outside Actions.
_OWNER = os.environ.get("GITHUB_REPOSITORY_OWNER", "example").lower()
OWN_NAMESPACE = f"ghcr.io/{_OWNER}/"
_DIGEST = r"@sha256:[0-9a-f]{64}"
# A release map names our own images and reviewed upstream pins on Docker Hub. The check is
# on the SHAPE only: any docker.io/<name>/<name>@sha256 passes, not only the reviewed pins.
_RELEASE_REF = re.compile(
    rf"(?:ghcr\.io/{re.escape(_OWNER)}/dossiermd-[a-z0-9-]+|docker\.io/[a-z0-9-]+/[a-z0-9-]+){_DIGEST}"
)
# Compose pins keep their readable tag: name[:tag]@sha256.
_COMPOSE_REF = re.compile(rf"[a-z0-9][a-z0-9./-]*(?::[A-Za-z0-9._-]+)?{_DIGEST}")
# `image` as a key anywhere on a line (block or flow style, quoted or not), and its value.
_COMPOSE_IMAGE = re.compile(r"""(?<![\w.-])["']?image["']?\s*:\s*([^\s,}]*)""")
_COMPOSE_COMMENT = re.compile(r"(?:^|\s)#.*$")
_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
# The images this repository builds: name → (Dockerfile, build target or None). Built from the
# repository root. A test keeps this in step with the public Dockerfiles.
BUILT: dict[str, tuple[str, str | None]] = {
    "api": ("Dockerfile", None),
    "ai": ("ai/Dockerfile", None),
    "kms": ("kms/Dockerfile", None),
    "recovery-hsm": ("recovery_hsm/Dockerfile", None),
    "restore-runner": ("restore_runner/Dockerfile", None),
    "parser-runner": ("deploy/parser-runner/Dockerfile", "runtime"),
    "parser-broker": ("deploy/parser-runner/Dockerfile", "broker"),
    "parser-sidecar": ("deploy/parser-runner/Dockerfile", "sidecar"),
    "edge": ("Dockerfile", "edge"),
    "server": ("Dockerfile", "server"),
}
ARCHIVE_PREFIX = "archive:"
MAX_INPUT_BYTES = 1024 * 1024
TRIVY_TIMEOUT = "25m"
EOL_EXIT = 4
SCAN_TIMEOUT_SECONDS = 1800  # the outer backstop, above Trivy's own limit


class ScanInputError(Exception):
    pass


def release_refs(raw: bytes) -> list[tuple[str, str]]:
    """release.json → [(component, repository@sha256)], refusing anything unexpected."""
    try:
        components = json.loads(raw)["components"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ScanInputError("release.json has no component map") from exc
    if not isinstance(components, dict) or not components:
        raise ScanInputError("release.json names no image")
    refs = []
    for name, ref in sorted(components.items()):
        if not (isinstance(name, str) and _NAME.fullmatch(name)):
            raise ScanInputError("unexpected component name")
        if not (isinstance(ref, str) and _RELEASE_REF.fullmatch(ref)):
            raise ScanInputError(f"{name}: not a digest reference in an expected registry")
        refs.append((name, ref))
    return refs


def compose_refs(text: str) -> list[tuple[str, str]]:
    """Every image a compose file runs as it is. An image without a digest is an error."""
    refs: dict[str, str] = {}
    for line in text.splitlines():
        # Every line that has `image` as a key must yield a pinned reference: a line this
        # reader does not understand is refused, never skipped.
        for ref in _COMPOSE_IMAGE.findall(_COMPOSE_COMMENT.sub("", line)):
            ref = ref.strip("\"'")
            if not _COMPOSE_REF.fullmatch(ref):
                raise ScanInputError(f"compose image {ref or '(empty)'} is not pinned by digest")
            refs.setdefault(ref, ref.split("@", 1)[0])
    if not refs:
        raise ScanInputError("the compose file names no image")
    return [(name, ref) for ref, name in refs.items()]


def build_archive(root: Path, out: Path, name: str) -> tuple[str, str]:
    """Build the image ``BUILT[name]`` names and save it to ``out/<name>.tar``.

    A build that fails is a ScanInputError: a run never passes without having scanned."""
    dockerfile, target = BUILT[name]
    out.mkdir(parents=True, exist_ok=True)
    tag = f"dossiermd-scan-{name}:local"
    argv = ["docker", "build", "--pull", "-f", str(root / dockerfile), "-t", tag]
    if target:
        argv += ["--target", target]
    print(f"::group::build {name}", flush=True)
    built = subprocess.run([*argv, str(root)], check=False).returncode  # noqa: S603
    print("::endgroup::", flush=True)
    archive = out / f"{name}.tar"
    if (
        built != 0
        or subprocess.run(  # noqa: S603 — fixed argv, never a shell
            ["docker", "save", "-o", str(archive), tag],  # noqa: S607 — the runner's docker
            check=False,
        ).returncode
    ):
        raise ScanInputError(f"{name}: the image did not build ({dockerfile})")
    return name, ARCHIVE_PREFIX + str(archive)


def _trivy(ref: str, cache: Path, *flags: str, platform: str | None = None) -> int:
    name = f"image-scan-{uuid.uuid4().hex}"
    argv = ["docker", "run", "--rm", "--name", name, "-v", f"{cache}:/root/.cache/trivy"]
    argv += ["-v", f"{EXCEPTIONS}:/exceptions.yaml:ro"]
    target = [ref]
    if ref.startswith(ARCHIVE_PREFIX):
        # A saved image: mounted read-only beside the cache and read with --input.
        archive = Path(ref.removeprefix(ARCHIVE_PREFIX))
        argv += ["-v", f"{archive.parent}:/scan:ro"]
        target = ["--input", f"/scan/{archive.name}"]
    elif ref.startswith(OWN_NAMESPACE):
        # The job's `docker login` wrote this file for the project's own namespace. Never mounted
        # for an image from anywhere else.
        argv += ["-v", f"{Path.home() / '.docker'}:/root/.docker:ro"]
    if platform and not ref.startswith(ARCHIVE_PREFIX):
        # Trivy reads a registry index as linux/amd64 unless told otherwise, and a pushed
        # single-architecture image has no other child: an arm64 leg must name its own.
        target = ["--platform", platform, *target]
    # Trivy stops itself after 5 minutes unless told otherwise; the large images need longer.
    argv += [TRIVY, "image", "--ignore-unfixed", "--scanners", "vuln"]
    argv += ["--timeout", TRIVY_TIMEOUT, *flags, *target]
    try:
        return subprocess.run(  # noqa: S603 — fixed argv, never a shell
            argv, check=False, timeout=SCAN_TIMEOUT_SECONDS
        ).returncode
    except subprocess.TimeoutExpired:
        # The timeout stopped only the docker client; stop the container too, so it does not
        # keep the shared cache while the next image is scanned.
        subprocess.run(  # noqa: S603 — fixed argv, never a shell
            ["docker", "kill", name],  # noqa: S607 — the runner's docker
            check=False,
            capture_output=True,
            timeout=60,
        )
        return 124


def scan(refs: list[tuple[str, str]], cache: Path, platform: str | None = None) -> int:
    cache.mkdir(parents=True, exist_ok=True)
    findings: list[str] = []
    errors: list[str] = []
    unsupported: list[str] = []
    for name, ref in refs:
        print(f"::group::{name}  {ref}", flush=True)
        # Exit code 0 here means "the scan ran", whatever it found. Exit code 4 means the
        # image's base system is past its end of support: it gets no more fixes, so the gate
        # below ("a fix is available") could never trip for it. Trivy only warns by default.
        report = _trivy(
            ref,
            cache,
            "--severity",
            "HIGH,CRITICAL",
            "--exit-code",
            "0",
            "--exit-on-eol",
            "4",
            platform=platform,
        )
        ran = report in (0, EOL_EXIT)
        # Exit code 3 marks a gated finding, so it cannot be mistaken for a scan that failed.
        gate = (
            _trivy(
                ref,
                cache,
                "--severity",
                "CRITICAL",
                "--exit-code",
                "3",
                "--ignorefile",
                "/exceptions.yaml",
                platform=platform,
            )
            if ran
            else 2
        )
        print("::endgroup::", flush=True)
        if report == EOL_EXIT:
            unsupported.append(name)
            print(f"::error::{name}: base system past end of support: move the pin ({ref})")
        if gate == 3:
            findings.append(name)
            print(f"::error::{name}: a CRITICAL vulnerability with a fix available ({ref})")
        elif gate != 0:
            errors.append(name)
            print(f"::error::{name}: the scan did not run to the end ({ref})")
        elif report == 0:
            print(f"  clean at CRITICAL  {name}")
    summary = [
        f"Images scanned: {len(refs)}",
        f"With a CRITICAL finding that has a fix: {', '.join(findings) or 'none'}",
        f"Base system past end of support: {', '.join(unsupported) or 'none'}",
        f"Scan could not run: {', '.join(errors) or 'none'}",
        "HIGH findings that have a fix are listed in each image's log; they do not fail the run.",
    ]
    print("\n".join(summary))
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write("\n".join(f"- {line}" for line in summary) + "\n")
    return 1 if findings or errors or unsupported else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--release-json")
    source.add_argument("--compose")
    source.add_argument("--built", choices=sorted(BUILT), help="build and scan this image")
    # For the release workflow, which builds the images itself: no scan, no cache.
    source.add_argument("--names", action="store_true", help="print the names of BUILT")
    source.add_argument("--dockerfile", choices=sorted(BUILT), help="print its file and target")
    parser.add_argument("--cache", help="a directory for Trivy's database")
    parser.add_argument(
        "--platform",
        choices=["linux/amd64", "linux/arm64"],
        help="the architecture to read from a registry image (default: Trivy's, linux/amd64)",
    )
    args = parser.parse_args(argv)
    if args.names:
        print("\n".join(sorted(BUILT)))
        return 0
    if args.dockerfile:
        dockerfile, target = BUILT[args.dockerfile]
        print(f"dockerfile={dockerfile}\ntarget={target or ''}")
        return 0
    if not args.cache:
        parser.error("--cache is required to scan")
    cache = Path(args.cache).resolve()
    if args.built:
        try:
            refs = [
                build_archive(
                    Path(__file__).resolve().parents[1], cache.parent / "images", args.built
                )
            ]
        except ScanInputError as exc:
            print(f"::error::image scan: {exc}")
            return 1
        return scan(refs, cache)
    try:
        path = Path(args.release_json or args.compose)
        if path.stat().st_size > MAX_INPUT_BYTES:
            raise ScanInputError("input too large")
        raw = path.read_bytes()
        refs = release_refs(raw) if args.release_json else compose_refs(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ScanInputError) as exc:
        print(f"::error::image scan: {exc}")
        return 1
    return scan(refs, cache, args.platform)


if __name__ == "__main__":
    sys.exit(main())
