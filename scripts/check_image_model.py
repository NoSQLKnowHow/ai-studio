#!/usr/bin/env python3
"""Check an image model before you download it, write its manifest, and check the models you already have. The upgrade path of the Images tab (DESIGN.md §52.8).

A new image model comes out. You want to know three things before you spend an hour on 30 GB of downloads: can this diffusers run it, does it have a licence you can live with, and what do I
write in the manifest for it? This script answers all three from the model's page on Hugging Face and from the diffusers installed here (the lesson of Stable Audio 3.0, §51.12: a repository
that is not in diffusers' format answers a bare "404", and nobody finds out until the first real try).

  # a new model: read its repository, say what is wrong or right, and write the manifest (a first draft, to check against the model's card)
  docker compose exec studio python /app/scripts/check_image_model.py Tongyi-MAI/Z-Image-Turbo --write

  # the models you have, against the diffusers you have: run it after a rebuild, or after a new diffusers was put in a STUDIO_IMAGE_LIBS folder
  docker compose exec studio python /app/scripts/check_image_model.py --installed

  # a newer diffusers than the image's, in a folder of its own (the manifest says "libs": "diffusers-0.43"), checked before any manifest depends on it
  docker compose exec studio python /app/scripts/check_image_model.py Some/New-Model --libs /models/image-libs/diffusers-0.43

`--write` puts `<id>.json` in the folder the studio reads manifests from (STUDIO_IMAGE_MODELS_DIR, else the data folder's `image-models`), never over a file that is there (use --force), and then
Look again on the Images tab (or a restart) offers the model. The sizes in the first draft are the common ones (a 16-pixel grid, up to about 4 megapixels): the model's card says what it was
trained on, and the draft says so in its "notes". Nothing is downloaded except the repository's small description files; the weights come on the model's first load.

Exit codes: 0 usable (or every installed model is), 1 unexpected error, 2 bad arguments, 3 this model cannot run here (not in diffusers' format, or the class is not in this diffusers), 4 Hugging
Face could not be reached or refused (gated, private, not found), 5 some installed model has a problem.
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent / "backend"  # the studio's package: next to scripts/ in the repository, and in the container at /app/backend
if (BACKEND / "studio" / "imagemodels.py").is_file():
    sys.path.insert(0, str(BACKEND))

from studio import imagemodels as IM  # noqa: E402  (after the path is set)

HUB = "https://huggingface.co"
GB = 1_000_000_000
# The arguments every text-to-image call has or the generic adapter sets itself: anything else in the signature that has a default is an option the manifest's "call" may fix.
STANDARD = frozenset({
    "self", "prompt", "prompt_2", "negative_prompt", "negative_prompt_2", "height", "width", "num_inference_steps", "timesteps", "sigmas", "guidance_scale", "true_cfg_scale",
    "num_images_per_prompt", "generator", "latents", "prompt_embeds", "negative_prompt_embeds", "pooled_prompt_embeds", "negative_pooled_prompt_embeds", "output_type", "return_dict",
    "callback_on_step_end", "callback_on_step_end_tensor_inputs", "max_sequence_length", "joint_attention_kwargs", "cross_attention_kwargs", "attention_kwargs", "clip_skip", "eta",
    "ip_adapter_image", "ip_adapter_image_embeds", "image", "mask_image", "control_image", "strength", "callback", "callback_steps", "guidance_rescale", "original_size",
    "crops_coords_top_left", "target_size", "negative_original_size", "negative_crops_coords_top_left", "negative_target_size", "cfg_normalization", "cfg_truncation",
})


class Problem(Exception):
    """Something that ends the check, with the exit code and the words (and what to do) it ends with."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


# ------------------------------------------------------------------------------------------------------------------------------------- the hub
def hub_get(url: str, token: Optional[str]) -> bytes:
    """One GET from Hugging Face (replaced in the tests). Raises Problem(4) in words that say what to do."""
    request = urllib.request.Request(url, headers={"User-Agent": "image-studio-check", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:  # noqa: S310 (a fixed https host)
            return reply.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise Problem(4, "Hugging Face says the repository is private or gated. Accept its terms on its page while logged in, make a read-only token (Settings, Access Tokens), "
                             "put it in .env as HF_TOKEN and recreate the container (docker compose up -d).") from exc
        if exc.code == 404:
            raise Problem(4, "Hugging Face does not have that (404). Check the name: it is owner/name, as in the address of the model's page.") from exc
        raise Problem(4, f"Hugging Face answered {exc.code} {exc.reason}.") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise Problem(4, f"Hugging Face could not be reached ({getattr(exc, 'reason', exc)}). Check the Spark's internet connection.") from exc


def read_repository(repo: str, token: Optional[str]) -> dict[str, Any]:
    """What the Hub says of a repository: licence, gating, size, and its file list. Raises Problem."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", repo):
        raise Problem(2, f"{repo!r} is not a repository name: it is owner/name, such as Tongyi-MAI/Z-Image.")
    info = json.loads(hub_get(f"{HUB}/api/models/{repo}?blobs=true", token))
    files = {item["rfilename"]: int(item.get("size") or 0) for item in info.get("siblings", [])}
    card = info.get("cardData") or {}
    return {"id": info.get("id", repo), "gated": bool(info.get("gated")), "licence": str(card.get("license") or "unknown"), "licence_name": str(card.get("license_name") or ""),
            "files": files, "size_gb": round(sum(files.values()) / GB, 1), "tags": info.get("tags") or []}


def read_json_file(repo: str, name: str, token: Optional[str]) -> Optional[dict[str, Any]]:
    """A small JSON file of the repository (`model_index.json`, `vae/config.json`), or None when it is not there."""
    try:
        return json.loads(hub_get(f"{HUB}/{repo}/raw/main/{name}", token))
    except Problem as problem:
        if problem.code == 4 and "404" in problem.message:
            return None
        raise
    except ValueError:
        return None


# ------------------------------------------------------------------------------------------------------------------------------------- diffusers
def find_class(class_name: str, libs: Optional[str]) -> tuple[Any, str]:
    """The diffusers pipeline class and the diffusers' version, or Problem(3) in words. `libs` is a folder with another diffusers, put first on the path (as the studio does for a model whose
    manifest names one)."""
    if libs:
        sys.path.insert(0, libs)
    try:
        import diffusers
    except ImportError as exc:
        raise Problem(3, f"diffusers cannot be imported here ({exc}).") from exc
    version = getattr(diffusers, "__version__", "?")
    try:
        found = getattr(diffusers, class_name)
    except AttributeError as exc:
        raise Problem(3, f"diffusers {version} does not have {class_name}, which this model needs. Put a newer diffusers in a folder under STUDIO_IMAGE_LIBS, name that folder in the "
                         f"manifest (\"libs\"), and check again with --libs.") from exc
    except Exception as exc:  # a missing dependency inside diffusers' lazy import
        raise Problem(3, f"{class_name} could not be loaded in diffusers {version}: {type(exc).__name__}: {exc}") from exc
    if type(found).__name__ == "DummyObject" or ".dummy_" in getattr(found, "__module__", ""):
        raise Problem(3, f"diffusers {version} lists {class_name}, but only as a placeholder: a library it needs (torch or transformers) did not import.")
    return found, version


def call_parameters(pipeline_cls: Any) -> dict[str, inspect.Parameter]:
    try:
        return dict(inspect.signature(pipeline_cls.__call__).parameters)
    except (TypeError, ValueError):
        return {}


def guess_guidance(params: dict[str, inspect.Parameter]) -> Optional[tuple[str, float]]:
    """(the guidance argument, its default in the pipeline) or None: `guidance_scale` for almost every pipeline, `true_cfg_scale` for Qwen's; the pipeline's own default is the first guess of ours."""
    for name in ("guidance_scale", "true_cfg_scale"):
        if name in params:
            default = params[name].default
            return name, float(default) if isinstance(default, (int, float)) and not isinstance(default, bool) else 4.0
    return None


def extra_options(params: dict[str, inspect.Parameter]) -> dict[str, Any]:
    """The options of the pipeline that are not the usual ones and have a plain default: what the manifest's "call" might fix (ERNIE-Image's `use_pe`, for one)."""
    out = {}
    for name, param in params.items():
        if name in STANDARD or param.kind in (inspect.Parameter.VAR_KEYWORD, inspect.Parameter.VAR_POSITIONAL) or param.default is inspect.Parameter.empty:
            continue
        if isinstance(param.default, (bool, int, float, str)):
            out[name] = param.default
    return out


# ------------------------------------------------------------------------------------------------------------------------------------- the manifest draft
def model_id_from(repo: str) -> str:
    name = re.sub(r"[^a-z0-9.]+", "-", repo.split("/")[-1].lower()).strip("-.")
    return name[:40] if len(name) >= 2 else "new-model"


def draft_manifest(repo: str, hub: dict[str, Any], class_name: str, params: dict[str, inspect.Parameter], *, model_id: Optional[str] = None, name: Optional[str] = None) -> dict[str, Any]:
    """A first draft of the manifest from what is known: the class, the guidance and negative prompt from its real signature, the licence and size from the Hub. The sizes and steps are the common
    ones and say so in "notes": the model's card is where the right ones are."""
    guidance = guess_guidance(params)
    licence = hub["licence"]
    manifest: dict[str, Any] = {
        "id": model_id or model_id_from(repo), "name": name or repo.split("/")[-1].replace("-", " ").replace("_", " "), "repo": repo, "pipeline": class_name, "dtype": "bfloat16",
        "licence": f"{repo.split('/')[-1]}: licence {licence}{' (' + hub['licence_name'] + ')' if hub['licence_name'] else ''}. READ IT before you use what it makes.",
        "licence_url": f"{HUB}/{repo}", "gated": hub["gated"], "size_gb": hub["size_gb"], "min_free_gb": round(hub["size_gb"] * 1.4 + 6),
        "sizes": {"multiple": 16, "min": 512, "max": 2048, "max_megapixels": 4.2, "default_aspect": "16:9",
                  "aspect_ratios": {"1:1": [1024, 1024], "4:3": [1152, 864], "3:4": [864, 1152], "3:2": [1216, 832], "2:3": [832, 1216], "16:9": [1344, 768], "9:16": [768, 1344]}},
        "steps": {"min": 4, "max": 100, "default": 30},
        "negative_prompt": "negative_prompt" in params,
        "notes": "A FIRST DRAFT, written by check_image_model.py. Check the sizes, the steps and the guidance against the model's card before you rely on them: they are the common ones, not this model's.",
    }
    if guidance is not None:
        manifest["guidance"] = {"param": guidance[0], "min": 0, "max": 20, "default": guidance[1]}
    return manifest


# ------------------------------------------------------------------------------------------------------------------------------------- the two jobs
def check_new(repo: str, args: argparse.Namespace, say: Any = print) -> int:
    """Check a repository that is not installed yet; write its manifest when asked. Returns the exit code."""
    token = os.environ.get("HF_TOKEN") or None
    hub = read_repository(repo, token)
    say(f"{hub['id']}: licence {hub['licence']}{' (' + hub['licence_name'] + ')' if hub['licence_name'] else ''}, {'GATED (needs HF_TOKEN and accepted terms)' if hub['gated'] else 'not gated'}, "
        f"{hub['size_gb']} GB in {len(hub['files'])} files.")
    if "model_index.json" not in hub["files"]:
        raise Problem(3, "This repository has no model_index.json, so it is not in diffusers' format and diffusers cannot load it by name (it would answer a bare 404, as Stable Audio 3.0 did). "
                         "It needs a converter or code of its own, which a manifest cannot give it.")
    index = read_json_file(repo, "model_index.json", token) or {}
    class_name = str(index.get("_class_name") or "")
    if not class_name:
        raise Problem(3, "model_index.json does not name a pipeline class (\"_class_name\").")
    say(f"it is a diffusers repository: {class_name}, written for diffusers {index.get('_diffusers_version', '?')}; components: {', '.join(k for k in index if not k.startswith('_'))}.")
    pipeline_cls, version = find_class(class_name, args.libs)
    say(f"diffusers {version} here has {class_name}: yes.")
    params = call_parameters(pipeline_cls)
    guidance, negative = guess_guidance(params), "negative_prompt" in params
    say(f"its call takes: guidance {guidance[0] if guidance else 'none'}, negative prompt {'yes' if negative else 'no'}, progress callback {'yes' if 'callback_on_step_end' in params else 'no'}.")
    extras = extra_options(params)
    if extras:
        say("other options it has (put one in the manifest's \"call\" to fix it): " + ", ".join(f"{k}={v!r}" for k, v in extras.items()))
    for needed in ("prompt", "height", "width", "num_inference_steps", "generator"):
        if params and needed not in params and not any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
            raise Problem(3, f"{class_name}'s call has no {needed!r}, which the studio's generic pipeline always sends: this model needs an adapter of its own.")
    manifest = draft_manifest(repo, hub, class_name, params, model_id=args.id, name=args.name)
    if args.libs:
        manifest["libs"] = Path(args.libs).name
    try:
        IM.parse_manifest(manifest, source="yours", file=f"{manifest['id']}.json")
    except IM.ManifestError as exc:
        raise Problem(1, f"The draft manifest does not pass the studio's own check ({exc}). That is a bug in this script.") from exc
    say("\nthe draft manifest:\n" + json.dumps(manifest, indent=2))
    if args.write:
        folder = Path(args.out or os.environ.get("STUDIO_IMAGE_MODELS_DIR") or "/data/image-models")
        path = folder / f"{manifest['id']}.json"
        if path.exists() and not args.force:
            raise Problem(2, f"{path} is already there. Give --id for another name, or --force to replace it.")
        folder.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        say(f"\nwritten to {path}. Open the Images tab and press Look again (or restart the studio): {manifest['name']} is offered. Check its sizes against the model's card first.")
    else:
        say("\n(nothing written: add --write to save it as the manifest)")
    return 0


def check_installed(args: argparse.Namespace, say: Any = print) -> int:
    """Check every model the studio has (its manifests and the folder of the person) against the diffusers installed here: is its class there, and does its call fit? With the network, is its
    repository still reachable? Returns 0 when every model passes and 5 when any does not."""
    folder = Path(args.out or os.environ.get("STUDIO_IMAGE_MODELS_DIR") or "/data/image-models")
    registry = IM.load(folder)
    bad = 0
    for file, message in registry.problems:
        say(f"PROBLEM  {message}")
        bad += 1
    from studio.pipelines.diffusers_image import signature_problem

    for model in registry.models.values():
        if model.is_default:
            continue
        try:
            pipeline_cls, version = find_class(model.pipeline_class, str(Path(os.environ.get("STUDIO_IMAGE_LIBS", "")) / model.libs) if model.libs and os.environ.get("STUDIO_IMAGE_LIBS") else None)
        except Problem as problem:
            say(f"PROBLEM  {model.name} ({model.id}): {problem.message}")
            bad += 1
            continue
        fit = signature_problem(model, pipeline_cls)
        if fit:
            say(f"PROBLEM  {model.name} ({model.id}): {fit}")
            bad += 1
            continue
        reachable = "not looked at (--no-network)"
        if not args.no_network:
            try:
                if read_json_file(model.repo, "model_index.json", os.environ.get("HF_TOKEN") or None) is None:  # (a 404: the repository was renamed, moved or taken down)
                    raise Problem(4, f"{model.repo} has no model_index.json any more: it may have been renamed, moved or taken down. Check its page, then the \"repo\" of {model.file}.")
                reachable = "its repository answers"
            except Problem as problem:
                say(f"PROBLEM  {model.name} ({model.id}): {problem.message}")
                bad += 1
                continue
        say(f"ok       {model.name} ({model.id}): {model.pipeline_class} is in diffusers {version} and its call fits; {reachable}.")
    say(f"\n{'every installed model passes.' if not bad else str(bad) + ' problem(s).'}")
    return 5 if bad else 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Check an image model before downloading it, write its manifest, and check the models you have.")
    parser.add_argument("repo", nargs="?", help="the model's repository on Hugging Face, owner/name")
    parser.add_argument("--installed", action="store_true", help="check every model the studio has against the diffusers installed here")
    parser.add_argument("--write", action="store_true", help="save the draft manifest in the studio's manifest folder")
    parser.add_argument("--force", action="store_true", help="replace a manifest of the same name")
    parser.add_argument("--id", help="the id for the manifest (default: made from the repository's name)")
    parser.add_argument("--name", help="the name the page shows (default: made from the repository's name)")
    parser.add_argument("--out", help="the folder for manifests (default: STUDIO_IMAGE_MODELS_DIR, else /data/image-models)")
    parser.add_argument("--libs", help="a folder with another diffusers, to check against and to name in the manifest")
    parser.add_argument("--no-network", action="store_true", help="with --installed: do not ask Hugging Face whether the repositories answer")
    args = parser.parse_args(argv)
    if args.installed == bool(args.repo):
        parser.error("give a repository to check, or --installed (not both)")
    try:
        return check_installed(args) if args.installed else check_new(args.repo, args)
    except Problem as problem:
        print(f"\n{problem.message}", file=sys.stderr)
        return problem.code
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
