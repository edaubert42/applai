"""Record the README's GIF on `applai demo`, so that it can be made again (#264).

Usage: uv run --with pillow python tools/demo_gif.py [OUT]   (default: docs/demo.gif)

Needs the built frontend (`npm run build` in frontend/) and Chrome. It starts `applai demo` on a
free port, drives it with Playwright on the fictional candidate (the offers triaged, one
offer's + and -, the applications, Review's check of a filled form, final validation), and
assembles the screenshots with Pillow, which is not an applAI dependency. A GIF over 30 s or 5 MB
is refused and OUT is left as it was.
"""

import importlib
import io
import json
import os
import re
import socket
import struct
import subprocess
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx2
from playwright.sync_api import Locator, Page, ViewportSize, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "demo.gif"
MAX_SECONDS = 30
MAX_BYTES = 5 * 1024 * 1024
VIEWPORT = ViewportSize(width=1200, height=960)
START_WITHIN = 30  # seconds the demo has to answer


def ui_labels(tool: str) -> dict[str, re.Pattern[str]]:
    """The texts `tool` looks up on screen (tools/ui_labels.json); a frontend test checks them."""
    labels = json.loads((ROOT / "tools" / "ui_labels.json").read_text(encoding="utf-8"))[tool]
    return {name: re.compile(label, re.I) for name, label in labels.items()}


LABELS = ui_labels("demo_gif")


class GifError(Exception):
    pass


def gif_seconds(data: bytes) -> float:
    """How long a GIF plays once: the sum of its frames' delays."""
    if data[:6] not in (b"GIF87a", b"GIF89a"):
        raise GifError("not a GIF")
    position = 13
    if data[10] & 0x80:  # a global color table follows the screen descriptor
        position += 3 * 2 ** ((data[10] & 7) + 1)
    hundredths = 0
    while position < len(data) and data[position] != 0x3B:
        block = data[position]
        if block == 0x21:  # extension: label, then sub-blocks
            if data[position + 1] == 0xF9:
                hundredths += struct.unpack_from("<H", data, position + 4)[0]
            position += 2
        elif block == 0x2C:  # image: descriptor, optional color table, code size, sub-blocks
            flags = data[position + 9]
            position += 10
            if flags & 0x80:
                position += 3 * 2 ** ((flags & 7) + 1)
            position += 1
        else:
            raise GifError(f"not a GIF: unknown block at byte {position}")
        while data[position]:  # sub-blocks end with a block of length 0
            position += data[position] + 1
        position += 1
    return hundredths / 100


def check_gif(data: bytes) -> None:
    seconds = gif_seconds(data)
    if seconds > MAX_SECONDS:
        raise GifError(f"the GIF plays {seconds:.1f} s: at most {MAX_SECONDS} s")
    if len(data) >= MAX_BYTES:
        raise GifError(f"the GIF weighs {len(data) / 2**20:.1f} MB: under 5 MB")


def save_gif(data: bytes, out: Path) -> None:
    """Write the GIF if it is within the limits; otherwise raise and leave `out` as it was."""
    check_gif(data)
    out.write_bytes(data)


def _assemble(frames: list[tuple[bytes, float]]) -> bytes:
    # Pillow is not a dependency (uv run --with pillow), so it is not typed here.
    Image: Any = importlib.import_module("PIL.Image")

    images = [Image.open(io.BytesIO(png)).convert("RGB") for png, _ in frames]
    palette = [image.quantize(colors=128, method=Image.Quantize.MEDIANCUT) for image in images]
    buffer = io.BytesIO()
    palette[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=palette[1:],
        duration=[round(seconds * 1000) for _, seconds in frames],
        loop=0,
        optimize=True,
    )
    return buffer.getvalue()


CAPTION = """(text) => {
  let bar = document.getElementById("gif-caption");
  if (!bar) {
    bar = document.createElement("div");
    bar.id = "gif-caption";
    bar.style.cssText = "position:fixed;left:50%;bottom:14px;z-index:9999;" +
      "transform:translateX(-50%);max-width:1000px;padding:10px 22px;border-radius:999px;" +
      "background:#1f6feb;color:#fff;" +
      "font:600 17px system-ui,sans-serif;box-shadow:0 6px 24px #0008;text-align:center";
    document.body.append(bar);
  }
  bar.textContent = text;
}"""


def _scroll_to(page: Page, top: Locator, margin: int = 90) -> None:
    """Scroll so that top sits margin pixels under the window's top."""
    box = top.bounding_box()
    if box is None:
        raise GifError("an element to scroll to is not on the page")
    page.evaluate("y => window.scrollBy(0, y)", box["y"] - margin)


def _record(base: str) -> list[tuple[bytes, float]]:
    frames: list[tuple[bytes, float]] = []

    def shot(page: Page, caption: str, seconds: float) -> None:
        page.evaluate(CAPTION, caption)
        time.sleep(0.4)  # the screen settles
        frames.append((page.screenshot(), seconds))

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        try:
            page = browser.new_page(viewport=VIEWPORT, color_scheme="dark", locale="fr-FR")
            page.goto(base)
            page.get_by_role("note").evaluate("banner => banner.remove()")  # no « Démo » banner
            page.get_by_role("button", name=LABELS["offers_tab"]).click()
            page.get_by_role("button", name=LABELS["search"]).click()
            page.get_by_text(LABELS["searching"]).first.wait_for()
            time.sleep(2)  # a few sites outlined
            shot(
                page,
                "1 · La recherche parcourt les sites d\u2019offres, Haiku note chaque offre",
                5,
            )
            page.get_by_text("Tilleul Transports").first.click()
            decide = page.get_by_role("button", name=LABELS["already_applied"])  # other decisions
            decide.wait_for()
            _scroll_to(page, decide, 845)
            shot(page, "2 · L\u2019offre en bref, ses + et ses \u2212, puis vous décidez", 6)
            page.get_by_role("button", name=LABELS["applications_tab"]).click()
            back = page.get_by_role("button", name=LABELS["back"])
            board = page.get_by_role("button", name=LABELS["to_finalize"])
            board.or_(back).first.wait_for()
            if back.is_visible():  # the demo may land on a trace
                back.click()
            board.wait_for()
            _scroll_to(page, board)
            shot(page, "3 · Chaque candidature montre son étape, de l\u2019offre à l\u2019envoi", 5)
            card = page.get_by_role("listitem").filter(has_text="Glycine Réseaux")
            card.get_by_label(LABELS["more"]).click()
            card.get_by_role("button", name=LABELS["check"]).click()
            page.get_by_text(LABELS["problems"]).wait_for()
            shot(page, "4 · Sonnet relit le formulaire rempli, avec un regard neuf", 4.5)
            # The demo hides « Tout est bon, envoyer »: it authorizes no send (ADR 0003).
            resume = page.get_by_role("button", name=LABELS["resume"])
            resume.evaluate("button => button.scrollIntoView({block: 'center'})")
            shot(
                page,
                "5 · Vous vérifiez le formulaire tel que l\u2019extension l\u2019a rempli",
                4.5,
            )
            page.get_by_role("button", name=LABELS["back"]).click()
            board.wait_for()
            _scroll_to(page, board)
            shot(
                page,
                "6 · Vous seul autorisez l\u2019envoi : aucun agent ne peut envoyer",
                4.5,
            )
        finally:
            browser.close()
    return frames


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def running_demo(root: Path = ROOT, start_within: float = START_WITHIN) -> Generator[str]:
    """Start `applai demo` on a free port, wait until it answers, and always stop it on exit."""
    port = _free_port()
    env = {name: value for name, value in os.environ.items() if not name.startswith("APPLAI_")}
    env["PORT"] = str(port)
    demo = subprocess.Popen(
        [sys.executable, "-m", "applai", "demo"],
        env=env,
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        started = time.monotonic()
        with httpx2.Client() as http:
            while True:
                if demo.poll() is not None:
                    raise RuntimeError("applai demo stopped before it answered")
                try:
                    http.get(f"{base}/api/applications").raise_for_status()
                    break
                except httpx2.HTTPError as error:
                    if time.monotonic() - started > start_within:
                        raise RuntimeError(
                            f"applai demo did not answer in {start_within} s"
                        ) from error
                    time.sleep(0.2)
        yield base
    finally:
        demo.terminate()
        try:
            demo.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            demo.kill()
            demo.communicate()


def main(out: Path = OUT) -> int:
    try:
        with running_demo() as base:
            save_gif(_assemble(_record(base)), out)
    except (GifError, RuntimeError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    print(f"{out}: {gif_seconds(out.read_bytes()):.0f} s, {out.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else OUT))
