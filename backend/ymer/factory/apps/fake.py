"""A stand-in app host for development and tests: nothing is built or run.

A "build" passes when the Dockerfile is there, a tool's "run" prints what would run, and
a started app has no upstream, so the preview proxy shows a page saying it is a demo.
"""

from __future__ import annotations

from ymer.factory.apps import BuildResult, Deploy, Limits, Started


class FakeAppHost:
    name = "fake"

    def __init__(self) -> None:
        self.images: set[str] = set()
        self.apps: dict[str, str] = {}
        self.stopped: list[str] = []
        self.deployed: dict[str, Deploy] = {}

    def has_image(self, image: str) -> bool:
        return image in self.images

    def build(
        self, files: dict[str, str], *, image: str, dockerfile: str, timeout: int
    ) -> BuildResult:
        if dockerfile not in files:
            return BuildResult(False, f"The app has no {dockerfile}.", image, simulated=True)
        self.images.add(image)
        lines = [
            ln for ln in files[dockerfile].splitlines() if ln.strip() and not ln.startswith("#")
        ]
        return BuildResult(
            True,
            f"Demo app host: {image} was not really built ({len(lines)} Dockerfile lines).",
            image,
            simulated=True,
        )

    def run_once(self, image: str, args: list[str], *, timeout: int) -> tuple[int, str]:
        return 0, f"Demo app host: would run {image} {' '.join(args)}."

    def start(
        self, image: str, *, name: str, port: int, limits: Limits, deploy: Deploy | None = None
    ) -> Started:
        self.apps[name] = image
        if deploy is not None:
            self.deployed[name] = deploy
        return Started(handle=name, upstream=None, simulated=True)

    def stop(self, handle: str) -> None:
        self.apps.pop(handle, None)
        self.stopped.append(handle)

    def alive(self, handle: str) -> bool:
        return handle in self.apps

    def logs(self, handle: str, tail: int = 200) -> str:
        return "Demo app host: nothing runs, so there are no logs."

    def running(self) -> list[str]:
        return [n for n in self.apps if n not in self.deployed]
