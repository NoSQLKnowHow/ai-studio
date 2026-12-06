#!/usr/bin/env python3
"""Make the diffusers copy of Stable Audio 3.0 that the Music tab loads. Run it once.

Why it exists: Stability AI does not publish Stable Audio 3.0 in the format the studio's music worker loads (diffusers'). Its Hugging Face repository holds `model.safetensors` and
`model_config.json`, and no `model_index.json`, so `from_pretrained("stabilityai/stable-audio-3-medium")` answers "404 Entry Not Found". diffusers' own documentation says the checkpoints
"are not published in diffusers format, so convert them locally", and ships the converter. This script is the whole of that, for the studio's container:

  1. downloads `model.safetensors` (9.2 GB), `model_config.json` and the text encoder Stability bundles in the same repository (`t5gemma-b-b-ul2/`, 1.2 GB), with your HF_TOKEN. It uses
     that bundled copy because the converter's own default (`google/t5gemma-b-b-ul2`) is gated separately, by Google, and a person who accepted Stability's licence has not been through it;
  2. fetches diffusers' converter, from the release that matches the diffusers installed here (so the converter and the pipeline agree), unless you give one with --converter-file;
  3. runs it, on the CPU, into `<out>.converting`, and only when it has finished and made a `model_index.json` moves it to `<out>`, so a run that is interrupted never leaves a folder
     that looks finished.

It takes a while (the download, then the conversion, then the converter's own check that the result loads and runs) and needs about 25 GB of free disk. Nothing leaves your computer but the
downloads. The Stability AI Community License applies to the files you download and to the converted copy.

Run it in the studio's container (it has everything installed, and keeps the result where the studio looks):

  docker compose exec studio python /app/scripts/convert_stable_audio_3.py

then reload the page: the Music tab offers Stable Audio 3.0 as soon as the folder is there, with nothing to restart. Other examples:

  # see what it would do, without downloading or writing anything
  docker compose exec studio python /app/scripts/convert_stable_audio_3.py --dry-run

  # half the disk for the result (the studio loads it as 16-bit anyway), and skip the converter's own check
  docker compose exec studio python /app/scripts/convert_stable_audio_3.py --dtype float16 --skip-check

By default the result goes to /models/stable-audio-3-diffusers: inside the container /models is your Hugging Face cache folder (HF_CACHE_DIR in .env, else ~/.cache/huggingface), so it is
kept when the container is replaced. That is also the folder the studio looks in, so there is nothing to put in .env. (If your .env still has the line STUDIO_MUSIC_MODEL_STABLE_AUDIO=
stabilityai/stable-audio-3-medium, copied from an earlier .env.example, delete it: that repository cannot be loaded by name.)

Exit codes: 0 done (or already done), 1 unexpected error, 2 bad arguments, 3 environment problem (no token, no diffusers, not enough disk), 4 download failed, 5 conversion failed,
130 interrupted.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Callable, Optional

# The music worker's libraries (diffusers 0.40.0 and its transformers) live in a folder of their own in the image, ahead of everything else; the converter has to see the same ones the pipeline
# will load with. (Outside the image this variable is not set and the packages are simply the ones installed.)
LIBS = os.environ.get("STUDIO_MUSIC_LIBS", "").strip()
if LIBS:
    sys.path.insert(0, LIBS)

SOURCE = "stabilityai/stable-audio-3-medium"  # the repository with the checkpoint (Stability's own format; gated)
ENCODER_DIR = "t5gemma-b-b-ul2"  # the text encoder Stability bundles in that repository
CONVERTER_FILE = "scripts/convert_stable_audio_3_to_diffusers.py"  # where diffusers keeps the converter, in its repository
CONVERTER_URL = "https://raw.githubusercontent.com/huggingface/diffusers/{ref}/" + CONVERTER_FILE
DEFAULT_OUT = "/models/stable-audio-3-diffusers"  # must be the same as musicmodels.CONVERTED_STABLE_AUDIO (a test holds them together)
NEEDED_GB = 25  # the download (10.4 GB) plus the converted copy (about 10 GB as float32) plus some room: refused below this
GB = 1_000_000_000

# the exit codes, named
OK, UNEXPECTED, BAD_ARGUMENTS, ENVIRONMENT, DOWNLOAD_FAILED, CONVERSION_FAILED = 0, 1, 2, 3, 4, 5


class Stop(Exception):
    """A run that has to end, with the words to say and the exit code to give."""

    def __init__(self, message: str, code: int):
        super().__init__(message)
        self.message = message
        self.code = code


# ------------------------------------------------------------------------------------------------ small rules, each one alone so a test can hold it
def default_out(models_dir: str = "/models") -> Path:
    """Where the converted copy goes when none is named: the studio's own folder when this is its container (/models exists), else a folder here."""
    return Path(DEFAULT_OUT) if Path(models_dir).is_dir() else Path("stable-audio-3-diffusers")


def is_converted(folder: Path) -> bool:
    """Whether a folder is a finished diffusers model: `model_index.json` is what diffusers reads first, and the converter writes the pipeline last."""
    return (folder / "model_index.json").is_file()


def converter_ref(version: str) -> str:
    """The diffusers tag whose converter matches the installed diffusers: "0.40.0" is "v0.40.0". A development build ("0.41.0.dev0") has no tag of its own: the main branch."""
    version = (version or "").strip()
    return "main" if not version or "dev" in version else f"v{version}"


def converter_url(ref: str) -> str:
    return CONVERTER_URL.format(ref=ref)


def converter_command(python: str, script: Path, checkpoint: Path, config: Path, encoder: Path, out: Path, dtype: str, skip_check: bool) -> list[str]:
    """The converter's command line. The text encoder is the LOCAL bundled copy (see the top of this file), the config the one that came with the checkpoint."""
    command = [python, str(script), "--checkpoint_path", str(checkpoint), "--model_config_path", str(config), "--text_encoder_repo", str(encoder),
               "--output_dir", str(out), "--dtype", dtype]
    if skip_check:
        command.append("--skip_sanity_check")
    return command


def token_from(env: "os._Environ[str] | dict[str, str]") -> str:
    """The Hugging Face token, by the names the libraries accept; empty when there is none."""
    return (env.get("HF_TOKEN") or env.get("HUGGING_FACE_HUB_TOKEN") or "").strip()


def check_disk(folder: Path, free_bytes: Optional[int] = None) -> None:
    """Refuse to start without room: a conversion that runs out of disk half way wastes the long download. `free_bytes` is for a test."""
    if free_bytes is None:
        probe = folder
        while not probe.exists() and probe != probe.parent:  # the folder may not exist yet: the disk it will be on is the nearest parent's
            probe = probe.parent
        free_bytes = shutil.disk_usage(probe).free
    if free_bytes < NEEDED_GB * GB:
        raise Stop(f"Not enough free disk: {free_bytes / GB:.0f} GB free where {folder} goes, and this needs about {NEEDED_GB} GB (a 10 GB download and a 10 GB result). "
                   "Free some space, or name another folder with --out.", ENVIRONMENT)


def plan_words(source: str, out: Path, ref: str, dtype: str, skip_check: bool, converter_file: Optional[Path]) -> list[str]:
    """What a run will do, for --dry-run and for the top of a real one."""
    where = f"the file {converter_file}" if converter_file else converter_url(ref)
    checking = " (without the converter's own check)" if skip_check else " (the converter then checks that the result loads and runs)"
    return [
        f"1. Download from {source}: model.safetensors (9.2 GB), model_config.json and {ENCODER_DIR}/ (1.2 GB). It needs your HF_TOKEN and the licence accepted on that page.",
        f"2. Get diffusers' converter from {where}.",
        f"3. Convert on the CPU to {dtype} into {out}.converting{checking}.",
        f"4. Move it to {out} once it is finished. The Music tab offers Stable Audio 3.0 as soon as that folder is there.",
    ]


# ------------------------------------------------------------------------------------------------ the three things that touch the network or run a program
def download_source(source: str, token: str) -> tuple[Path, Path, Path]:
    """Fetch the three things the converter needs from Stability's repository (into the Hugging Face cache, so a second run does not download again): the checkpoint, its config and the
    bundled text encoder's folder. Returns their paths. Raises Stop with the words for a repository the token cannot open."""
    try:
        from huggingface_hub import snapshot_download

        folder = Path(snapshot_download(repo_id=source, allow_patterns=["model.safetensors", "model_config.json", f"{ENCODER_DIR}/*"], token=token or None))
    except ImportError as exc:
        raise Stop(f"huggingface_hub is not installed here ({exc}). Run this inside the studio's container.", ENVIRONMENT) from exc
    except Exception as exc:  # noqa: BLE001 - every failure of the download is told in words
        text = f"{type(exc).__name__}: {exc}"
        if any(word in text.lower() for word in ("401", "403", "gated", "restricted", "unauthorized", "access to model")):
            raise Stop(f"Hugging Face would not give this token the files of {source}: {text}\nOpen https://huggingface.co/{source} while signed in, accept the terms, and make sure "
                       "HF_TOKEN in .env is a token of that account (read access is enough). Then run `docker compose up -d` and this again.", DOWNLOAD_FAILED) from exc
        raise Stop(f"The download of {source} failed: {text}\nNothing is lost: the files already fetched are kept, and running this again carries on.", DOWNLOAD_FAILED) from exc
    checkpoint, config, encoder = folder / "model.safetensors", folder / "model_config.json", folder / ENCODER_DIR
    missing = [str(path.relative_to(folder)) for path in (checkpoint, config, encoder / "config.json") if not path.exists()]  # (named by where they should be: "config.json" alone could be either one)
    if missing:
        raise Stop(f"The download of {source} is missing {', '.join(missing)}: it is not laid out as this script expects (Stability may have changed the repository). "
                   "Send the output of this run to whoever looks after the studio.", DOWNLOAD_FAILED)
    return checkpoint, config, encoder


def fetch_converter(ref: str, dest: Path, opener: Callable[..., object] = urllib.request.urlopen) -> Path:
    """Fetch diffusers' converter at the tag `ref` into `dest`. It is checked to be what it should be (a program with a `convert` function), so that an error page saved by mistake is not run."""
    url = converter_url(ref)
    try:
        with opener(url, timeout=60) as response:  # type: ignore[attr-defined]
            body = response.read().decode("utf-8")
    except Exception as exc:  # noqa: BLE001
        raise Stop(f"Could not fetch diffusers' converter from {url}: {type(exc).__name__}: {exc}\nGet that file another way and run this again with --converter-file PATH.", DOWNLOAD_FAILED) from exc
    if "def convert(" not in body or "--checkpoint_path" not in body:
        raise Stop(f"{url} did not give diffusers' converter (it has no convert function). Use --converter-file with a copy you have checked.", DOWNLOAD_FAILED)
    dest.write_text(body, encoding="utf-8")
    return dest


def run_converter(command: list[str], env: dict[str, str]) -> int:
    """Run the converter, showing what it says as it goes (it takes a while); returns its exit code."""
    return subprocess.run(command, env=env, check=False).returncode


# ------------------------------------------------------------------------------------------------ the run
def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Make the diffusers copy of Stable Audio 3.0 that the studio's Music tab loads (once).")
    parser.add_argument("--out", type=Path, default=None, help=f"where the converted copy goes (default {DEFAULT_OUT}, the folder the studio looks in)")
    parser.add_argument("--source", default=SOURCE, help=f"the Hugging Face repository of the checkpoint (default {SOURCE})")
    parser.add_argument("--dtype", default="float32", choices=["float32", "float16", "bfloat16"], help="the precision the converted weights are saved in (default float32, as diffusers documents; "
                        "the studio loads them as 16-bit either way, so float16 halves the disk)")
    parser.add_argument("--skip-check", action="store_true", help="skip the converter's own check that the result loads and runs (faster, and no proof)")
    parser.add_argument("--converter-file", type=Path, default=None, help="use this copy of diffusers' converter instead of fetching one")
    parser.add_argument("--force", action="store_true", help="convert again even if the folder is already converted (the old one is renamed, never deleted)")
    parser.add_argument("--dry-run", action="store_true", help="say what would be done, and download and write nothing")
    return parser.parse_args(argv)


def convert(args: argparse.Namespace, env: Optional[dict[str, str]] = None) -> int:
    """The whole run. Raises Stop for anything that ends it early."""
    env = dict(os.environ if env is None else env)
    out: Path = (args.out or default_out()).expanduser()
    try:
        import diffusers

        version = getattr(diffusers, "__version__", "")
    except Exception as exc:  # noqa: BLE001
        if args.dry_run:
            version = ""
        else:
            raise Stop(f"diffusers cannot be imported here ({type(exc).__name__}: {exc}). Run this inside the studio's container, which has the version the music worker uses.", ENVIRONMENT) from exc
    ref = converter_ref(version)
    print("\n".join(plan_words(args.source, out, ref, args.dtype, args.skip_check, args.converter_file)))
    if is_converted(out) and not args.force:
        print(f"\n{out} is already converted: nothing to do. (--force makes it again; the old folder is kept under another name.)")
        return OK
    if args.dry_run:
        print("\n--dry-run: nothing was downloaded or written.")
        return OK
    token = token_from(env)
    if not token:
        raise Stop("There is no HF_TOKEN: Stability AI's files are gated, so the download needs one. Put it in .env as HF_TOKEN=... (a read token of an account that accepted the terms on "
                   f"https://huggingface.co/{args.source}) and run `docker compose up -d`, then this again.", ENVIRONMENT)
    check_disk(out)
    partial = out.with_name(out.name + ".converting")
    if partial.exists():  # what an earlier run that was interrupted left: only ever this script's own half-made folder
        shutil.rmtree(partial)
    out.parent.mkdir(parents=True, exist_ok=True)

    print("\nDownloading (this is the long part the first time)...")
    checkpoint, config, encoder = download_source(args.source, token)
    if args.converter_file:
        script = args.converter_file
        if not script.is_file():
            raise Stop(f"--converter-file {script} does not exist.", BAD_ARGUMENTS)
    else:
        print(f"Fetching diffusers' converter ({ref})...")
        script = fetch_converter(ref, out.parent / ".convert_stable_audio_3_to_diffusers.py")
    child_env = dict(env, PYTHONPATH=os.pathsep.join(part for part in (LIBS, env.get("PYTHONPATH", "")) if part), HF_TOKEN=token)
    print(f"Converting into {partial} (on the CPU; it can sit quiet for minutes)...")
    code = run_converter(converter_command(sys.executable, script, checkpoint, config, encoder, partial, args.dtype, args.skip_check), child_env)
    if code != 0 or not is_converted(partial):
        raise Stop(f"The converter {'failed (exit code ' + str(code) + ')' if code else 'ended without making a model_index.json'}. What it printed above says why; the half-made folder "
                   f"{partial} is kept for looking at and is removed by the next run.", CONVERSION_FAILED)
    if out.exists():  # --force on a folder that is there: kept, under a name that says when
        kept = out.with_name(f"{out.name}.old-{time.strftime('%Y%m%d-%H%M%S')}")
        out.rename(kept)
        print(f"The earlier {out.name} is kept as {kept.name}; delete it when you are happy with the new one.")
    partial.rename(out)
    elsewhere = "" if out == Path(DEFAULT_OUT) else f" (except STUDIO_MUSIC_MODEL_STABLE_AUDIO={out}, because you chose another folder)"
    print(f"\nDone: {out}\nThe Music tab offers Stable Audio 3.0 now: reload the page. Nothing in .env needs to change{elsewhere}.")
    return OK


def main(argv: Optional[list[str]] = None) -> int:
    try:
        return convert(parse_args(argv))
    except Stop as stop:
        print(f"\n{stop.message}", file=sys.stderr)
        return stop.code
    except KeyboardInterrupt:
        print("\nInterrupted. Running it again carries on (the downloads are kept).", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - a program of its own: any other failure is a line, not a traceback to read
        print(f"\nUnexpected error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return UNEXPECTED


if __name__ == "__main__":
    sys.exit(main())
