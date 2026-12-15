import os
import base64
from pathlib import Path
from workspace_utils import validate_path


def generate_image_asset(workspace_dir: Path, relative_path: str, prompt: str, mode: str = "free_local") -> str:
    target = validate_path(workspace_dir, relative_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    if mode == "full_paid" and os.getenv("OPENAI_API_KEY"):
        try:
            from openai import OpenAI
            client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
            res = client.images.generate(
                model="gpt-image-1",
                prompt=prompt,
                size="1024x1024",
                n=1
            )
            img_bytes = base64.b64decode(res.data[0].b64_json)
            target.write_bytes(img_bytes)
            return f"Generated via OpenAI Image -> {relative_path}"
        except Exception as e:
            return f"OpenAI Image failed ({e}), skipped {relative_path}"

    try:
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (512, 512), (26, 54, 93, 255))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([48, 48, 464, 464], radius=64, fill=(43, 108, 176, 255))
        draw.ellipse([156, 156, 356, 356], fill=(255, 255, 255, 255))
        img.save(target, format="PNG")
        return f"Generated local PNG asset -> {relative_path}"
    except ImportError:
        minimal_png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
        )
        target.write_bytes(minimal_png)
        return f"Generated fallback PNG -> {relative_path}"