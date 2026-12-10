"""Readable Korean guidance and mouse controls for OpenCV camera windows."""
from functools import lru_cache
from pathlib import Path
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFont


@lru_cache(maxsize=16)
def ui_font(size=18):
    candidates = [Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts' / 'malgun.ttf',
                  Path('/usr/share/fonts/truetype/nanum/NanumGothic.ttf'),
                  Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')]
    for path in candidates:
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size=size)


class KoreanCanvas:
    def __init__(self, canvas):
        self.canvas = canvas
        self.image = Image.fromarray(canvas[..., ::-1])
        self.draw = ImageDraw.Draw(self.image)

    def text(self, x, y, text, size=18, color=(228, 233, 240), max_width=None):
        font = ui_font(size)
        for paragraph in str(text).split('\n'):
            lines, line = [], ''
            for char in paragraph:
                if max_width and line and self.draw.textlength(line + char, font=font) > max_width:
                    lines.append(line)
                    line = ''
                line += char
            lines.append(line)
            for line in lines:
                self.draw.text((x, y), line, fill=color, font=font)
                y += size + 8
        return y

    def button(self, rect, label, enabled=True, accent=False):
        fill = ((32, 116, 151) if accent else (57, 66, 82)) if enabled else (38, 42, 50)
        self.draw.rounded_rectangle(rect, radius=7, fill=fill,
                                    outline=(100, 140, 160) if enabled else (65, 69, 77))
        font = ui_font(18)
        left, top, right, bottom = rect
        width = self.draw.textlength(label, font=font)
        self.draw.text((left + (right - left - width) / 2, top + (bottom - top - 24) / 2),
                       label, font=font, fill=(245, 247, 250) if enabled else (116, 123, 133))

    def finish(self):
        self.canvas[:] = np.asarray(self.image)[..., ::-1]
        return self.canvas
