from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess

from PIL import Image, ImageDraw, ImageFont, ImageOps


def make_card(day, words):
    canvas = Image.new("RGB", (1024, 1024), "#f7efe2")
    pen = ImageDraw.Draw(canvas)
    font_path = "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc"
    small = ImageFont.truetype(font_path, 34)
    pen.text((512, 150), day, font=small, anchor="mm", fill="#725d4e")
    for size in range(70, 17, -4):
        font = ImageFont.truetype(font_path, size)
        lines, line = [], ""
        for char in words:
            if char == "\n" or pen.textlength(line + char, font=font) > 840:
                lines.append(line)
                line = ""
            if char != "\n":
                line += char
        lines.append(line)
        if len(lines) * (size + 16) <= 580:
            break
    pen.multiline_text((512, 505), "\n".join(lines), font=font, anchor="mm",
                       align="center", spacing=14, fill="#443a32")
    pen.text((512, 890), "日めくり一言開運", font=small, anchor="mm", fill="#725d4e")
    out = BytesIO()
    canvas.save(out, "PNG")
    return out.getvalue()


def render_reel(picture, sound):
    with TemporaryDirectory() as work:
        folder = Path(work)
        canvas = Image.new("RGB", (720, 1280), "#f7efe2")
        with Image.open(BytesIO(picture)) as source:
            poster = ImageOps.contain(source.convert("RGB"), canvas.size)
            canvas.paste(poster, ((720 - poster.width) // 2, (1280 - poster.height) // 2))
        canvas.save(folder / "frame.jpg")
        (folder / "voice").write_bytes(sound)
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-loop", "1", "-framerate", "24",
            "-i", "frame.jpg", "-i", "voice", "-map", "0:v", "-map", "1:a",
            "-af", "apad=whole_dur=4", "-shortest", "-c:v", "libx264", "-threads", "2",
            "-preset", "veryfast", "-tune", "stillimage", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-b:a", "128k", "-movflags", "+faststart",
            "reel.mp4"
        ], cwd=folder, check=True, capture_output=True, timeout=180)
        return (folder / "reel.mp4").read_bytes()
