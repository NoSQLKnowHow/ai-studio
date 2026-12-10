# Deploying 1.32 on the DGX Spark

Everything of 1.32 (and 1.30 and 1.31 under it) is on one branch: **`image-models-1.32`**. Nothing is merged and there is no pull request (your instruction). The branches `big-tiff-and-qwen4` (1.30) and `music-models-1.31` (1.31) are also on GitHub, and `image-models-1.32` contains both.

## Pull and run it

```bash
cd ~/ai-image-studio            # your checkout (the remote may say ai-studio now; the old name still works)
git fetch origin
git checkout image-models-1.32
git pull
docker compose build            # the usual long build (about as long as for 1.31)
docker compose up -d
curl -s localhost:8081/api/health      # should say 1.32
```

Open the page. **What is new**, in the order to try it (the long version, with what to write down, is `docs/SPARK_TEST.md` section 44):

1. **Options → Image model**: Qwen-Image 2.1 (still the default), **Z-Image** and **ERNIE-Image**. Choosing one downloads it on its first picture (20.5 GB and 31.6 GB; neither is gated). **Try every model** (under the prompt) makes the same words with the same seed on each, so you can compare with your own eyes.
2. **`docker compose exec studio python /app/scripts/check_image_model.py --installed`** first: it says whether the two new models fit the `diffusers` in the image, before you wait for a download. (The build prints the same answer as an `image models:` line among the `check_image:` lines; it is a note, so a model that does not fit shows greyed on the page, with the reason, and Qwen-Image 2.1 still works.)
3. **Options → Look → Manage looks…**: a look is a saved style and character added to every prompt; it can be written from pictures by the vision model.
4. **Director tab**: *Find the picture* (the studio tries several directions, a vision model judges them, the best go round again) and *Make a film* (an idea becomes a short film).
5. **Edit → Photo lab**: recipes for edits, and **Before / after** on an edit's card.
6. **Seeds of a batch**: ask for several images and their seeds are no longer one after the other (123, 124, 125, 126). The **first picture keeps the seed you asked for** and the others get seeds far from it and from each other (`123` ×4 is `123, 4151382141, 1432947684, 52196772`); the card says `seed 123 and 3 others`, and each picture's own seed is on its label and in the viewer. **Music versions and vector drawings follow the same rule** (the card says `seed 10 and 2 others`). Runs made before 1.32 keep their old seeds, and **Retry** and **Regenerate larger** of one still repeat it exactly. (DESIGN.md §57.)
7. **Make a film**: the slow push-in is smooth now. The first build of 1.32 moved the pictures in whole-pixel steps, which looked like a shake; it moves them in fractions of a pixel (DESIGN.md §56.6). If a film still shakes, tell me when.
8. **Several Prompt builder chats at once**: write in one chat and, while its reply is being written, open another chat and write in that too. The second waits its turn (*Waiting for another reply…*, with how many are ahead), and the list of chats says what each is doing. (DESIGN.md §58.)

## Settings you may want in `.env`

| Setting | What it does |
|---|---|
| `STUDIO_OLLAMA_VISION_MODEL` | **Set this to an Ollama model that can see** (for the Director's judge and for describing a look). Without it pictures are made but not judged, and the page says so. |
| `STUDIO_IMAGE_MODELS_DIR` | Where your own model manifests are (default `./data/image-models` on the host). |
| `STUDIO_IMAGE_LIBS` | Where a newer `diffusers` for a model that needs one would be (default `/models/image-libs`, in the Hugging Face cache folder). |

## What was **not** tried (be warned)

There is no GPU where this was built. **No picture from Z-Image or ERNIE-Image, no real vision model judging a picture, and no film of real pictures has been seen.** The code was tried with a fake image pipeline, a scripted language model and a real ffmpeg; the checks that the two models' calls fit the pinned `diffusers` were made against its source and run again at start-up on your machine (`check_image_model.py --installed`). If a model does not load, the page says why in words, and the others still work.

**On resolution:** I found no open model that you may use in the United States, that fits the Spark and that `diffusers` can load, which renders natively above 2048 px (the one that does, MiniMax-H3-Image, excludes the United States in its licence): `docs/DESIGN.md` §52.1 has the table and the reasons. Higher resolution stays Make 4K, Enlarge and the TIFF work.

## Going back

`git checkout music-models-1.31` (or `big-tiff-and-qwen4`) and `docker compose build && docker compose up -d`. 1.32 changes **no database schema**, so an older studio opens the same data folder (the new looks, sessions and stories are plain files in `data/looks`, `data/director`, `data/story`, `data/story-films`, which an older studio ignores).
