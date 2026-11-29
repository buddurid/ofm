"""Read a .env file the way dotenv does.

Worth its own module because getting it subtly wrong is expensive. A driver
once split each line on `=` and kept the remainder, so

    FUZZ_MAX_SEED_SAMPLES=8        # top seeds fed to the LLM

became the literal string `8        # top seeds fed to the LLM`. The child
process would have parsed the file correctly itself, but a real environment
variable outranks the file, so the corrupted value won and every cycle died
on an int conversion before doing any work.
"""

from __future__ import annotations

from pathlib import Path


def parse_value(raw: str) -> str:
    """One .env right-hand side: quotes honoured, trailing comment stripped."""
    value = raw.strip()
    if value[:1] in ('"', "'"):
        quote = value[0]
        end = value.find(quote, 1)
        return value[1:end] if end > 0 else value[1:]
    # A '#' only starts a comment at the start or after whitespace, so a
    # value like `pass#word` survives intact.
    for index, char in enumerate(value):
        if char == "#" and (index == 0 or value[index - 1] in " \t"):
            value = value[:index]
            break
    return value.strip()


def load_env_file(path: str | Path) -> dict[str, str]:
    """Parse a .env into a dict. A missing file is an empty dict, not an error."""
    path = Path(path)
    out: dict[str, str] = {}
    try:
        text = path.read_text()
    except OSError:
        return out
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export "):]
        key, _, raw = stripped.partition("=")
        key = key.strip()
        if key:
            out[key] = parse_value(raw)
    return out
