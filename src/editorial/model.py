"""Gemini multimodal JSON requests, cached locally by actual inputs and model."""

import hashlib
import io
import json
import os
import time
from pathlib import Path
from PIL import Image
from google import genai
from google.genai import types
from pydantic import ValidationError


def write_json(path, value):
    pending = path.with_suffix(".tmp")
    pending.write_text(
        json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    pending.replace(path)


class Gemini:
    def __init__(self, model, directory):
        self.model = model
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.client = genai.Client(
            api_key=os.environ["GEMINI_API_KEY"],
            http_options=types.HttpOptions(timeout=180000),
        )

    def ask(self, stage, prompt, context, images, schema):
        system = (Path(__file__).parent / "prompts/v1" / prompt).read_text()
        message = system + "\n输入：\n" + json.dumps(context, ensure_ascii=False)
        message += "\n响应格式：\n" + json.dumps(
            schema.model_json_schema(), ensure_ascii=False
        )
        parts = [types.Part.from_text(text=message)]
        manifest = []
        for label, path in images:
            raw = Path(path).read_bytes()
            with Image.open(io.BytesIO(raw)) as im:
                if label.startswith(("reference/", "asset/")):
                    im.thumbnail((1400, 1400))
                    buf = io.BytesIO()
                    im.save(buf, format="PNG")
                    data = buf.getvalue()
                else:
                    if im.format != "PNG":
                        raise ValueError(f"Expected rendered PNG for {label}")
                    data = raw
                width, height = im.size
            parts.extend(
                [
                    types.Part.from_text(text=label),
                    types.Part.from_bytes(data=data, mime_type="image/png"),
                ]
            )
            manifest.append(
                {
                    "label": label,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "original_sha256": hashlib.sha256(raw).hexdigest(),
                    "width": width,
                    "height": height,
                    "bytes": len(data),
                }
            )
        key = hashlib.sha256(
            json.dumps([self.model, message, manifest], ensure_ascii=False).encode()
        ).hexdigest()
        record = self.directory / f"{stage}-{key}.json"
        if record.exists():
            return schema.model_validate(record_value(record)["response"])
        print(f"Gemini {stage} ({len(images)} images)", flush=True)
        for attempt in range(3):
            try:
                reply = self.client.models.generate_content(
                    model=self.model,
                    contents=parts,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json", max_output_tokens=32768
                    ),
                )
                value = schema.model_validate_json(reply.text or "")
                break
            except ValidationError as exc:
                if attempt == 2:
                    raise
                parts.append(
                    types.Part.from_text(
                        text="重新完整输出。结构错误：" + str(exc)[:2200]
                    )
                )
            except Exception as exc:
                if attempt == 2 or getattr(exc, "code", None) in (400, 401, 403, 404):
                    raise
                time.sleep(2**attempt)
        write_json(
            record,
            {
                "stage": stage,
                "model": self.model,
                "response_id": getattr(reply, "response_id", None),
                "request_sha256": key,
                "images": manifest,
                "response": value.model_dump(mode="json"),
            },
        )
        return value


def record_value(path):
    return json.loads(path.read_text(encoding="utf-8"))
