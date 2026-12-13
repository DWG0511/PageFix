"""生成应用图标：assets/icon.png / icon.ico / icon_64 / icon_256

「正页」的意象：一张被自动识别边界的纸——四角裁切标记表示边缘检测与摆正，
中间是文字行。裁切标记是扫描/印刷领域的通用符号，比「歪纸」在小尺寸下更清晰。
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "assets"
OUT.mkdir(parents=True, exist_ok=True)

BLUE = (47, 107, 255, 255)
BLUE_DEEP = (26, 70, 200, 255)
WHITE = (255, 255, 255, 255)


def draw_icon(size: int = 1024) -> Image.Image:
    s = size
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 底：圆角方块，上亮下暗的轻微渐变
    for i in range(s):
        t = i / s
        c = tuple(int(BLUE[k] * (1 - t * 0.30) + BLUE_DEEP[k] * (t * 0.30)) for k in range(3)) + (255,)
        d.line([(0, i), (s, i)], fill=c)

    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, s - 1, s - 1], radius=int(s * 0.235), fill=255)
    bg = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    bg.paste(img, (0, 0), mask)
    img = bg
    d = ImageDraw.Draw(img)

    # 纸
    left, top = int(s * 0.245), int(s * 0.185)
    right, bottom = int(s * 0.755), int(s * 0.815)
    d.rounded_rectangle([left, top, right, bottom], radius=int(s * 0.045), fill=WHITE)

    # 四角裁切标记：L 形，画在纸张内沿（表示取景/裁边）
    arm = int(s * 0.075)
    gap = int(s * 0.045)
    thick = max(3, int(s * 0.026))
    x0, y0 = left + gap, top + gap
    x1, y1 = right - gap, bottom - gap
    segs = [
        [((x0, y0 + arm), (x0, y0)), ((x0, y0), (x0 + arm, y0))],
        [((x1 - arm, y0), (x1, y0)), ((x1, y0), (x1, y0 + arm))],
        [((x0, y1 - arm), (x0, y1)), ((x0, y1), (x0 + arm, y1))],
        [((x1 - arm, y1), (x1, y1)), ((x1, y1), (x1, y1 - arm))],
    ]
    for pair in segs:
        for (ax, ay), (bx, by) in pair:
            d.line([(ax, ay), (bx, by)], fill=BLUE, width=thick)

    # 中央文字行
    lw = max(3, int(s * 0.028))
    tx0, tx1 = int(s * 0.355), int(s * 0.645)
    for y, scale in [(0.395, 1.0), (0.485, 1.0), (0.575, 0.66)]:
        d.rounded_rectangle(
            [tx0, int(s * y), tx0 + int((tx1 - tx0) * scale), int(s * y) + lw],
            radius=lw // 2, fill=BLUE,
        )
    return img


def main() -> None:
    base = draw_icon(1024)
    base.resize((256, 256), Image.LANCZOS).save(OUT / "icon.png")
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    base.save(OUT / "icon.ico", format="ICO", sizes=sizes)
    for sz in (64, 256):
        base.resize((sz, sz), Image.LANCZOS).save(OUT / f"icon_{sz}.png")
    print("icons ->", OUT)


if __name__ == "__main__":
    main()
