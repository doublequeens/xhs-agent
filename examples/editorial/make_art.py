"""Generate one standalone source illustration for the commute article."""

import argparse
import hashlib
from io import BytesIO
from pathlib import Path
import os

from dotenv import load_dotenv
from google import genai
from google.genai import types
from PIL import Image
from src.editorial.model import write_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model", default="gemini-3.1-flash-image")
    args = parser.parse_args()
    load_dotenv(args.env_file)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.out.exists():
        raise SystemExit("Choose a new asset path.")
    prompt = (
        "Create a standalone editorial still-life illustration for a beauty magazine. A small open "
        "compact mirror, a warm berry lipstick, a clean cotton swab on a pale peach surface. "
        "Three-quarter view, gentle afternoon shadows, tactile gouache with crisp edges. Objects fill "
        "the central two-thirds. Landscape 4:3 crop. No text, letters, labels, logos or watermarks. "
        "Just the illustration, no page design, no captions."
    )
    with genai.Client(
        api_key=os.environ["GEMINI_API_KEY"],
        http_options=types.HttpOptions(timeout=180000),
    ) as client:
        r = client.models.generate_content(
            model=args.model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_modalities=["IMAGE"],
                image_config=types.ImageConfig(aspect_ratio="4:3", image_size="1K"),
            ),
        )
    blob = next(
        p.inline_data.data
        for c in r.candidates
        for p in c.content.parts
        if p.inline_data
    )
    with Image.open(BytesIO(blob)) as im:
        im.convert("RGB").save(args.out, format="PNG")
    write_json(
        args.out.with_suffix(".json"),
        {
            "prompt": prompt,
            "model": args.model,
            "response_id": r.response_id,
            "sha256": hashlib.sha256(args.out.read_bytes()).hexdigest(),
        },
    )


if __name__ == "__main__":
    main()
