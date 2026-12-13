"""生成应用图标：assets/icon.png (256) 与 assets/icon.ico（多尺寸）。"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "assets"
OUT.mkdir(parents=True, exist_ok=True)

BLUE = (47, 107, 255, 255)
BLUE_DARK = (27, 74, 216, 255)
WHITE = (255, 255, 255, 255)
FOLD = (201, 217, 255, 255)


def draw_icon(size: int = 1024) -> Image.Image:
    s = size
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 背景圆角方块（轻微渐变：上亮下暗）
    r = int(s * 0.24)
    for i in range(s):
        t = i / s
        c = tuple(int(BLUE[k] * (1 - t * 0.28) + BLUE_DARK[k] * (t * 0.28)) for k in range(3)) + (255,)
        d.line([(0, i), (s, i)], fill=c)

    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, s - 1, s - 1], radius=r, fill=255)
    bg = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    bg.paste(img, (0, 0), mask)
    img = bg
    d = ImageDraw.Draw(img)

    # 纸张
    left, top, right, bottom = int(s * 0.27), int(s * 0.20), int(s * 0.73), int(s * 0.80)
    paper_r = int(s * 0.045)
    d.rounded_rectangle([left, top, right, bottom], radius=paper_r, fill=WHITE)

    # 文字线：长度递减，模拟文档段落
    lw = max(3, int(s * 0.030))
    x0 = int(s * 0.355)
    x_end = int(s * 0.645)
    rows = [(0.335, 1.0), (0.435, 1.0), (0.535, 1.0), (0.635, 0.62)]
    for y, scale in rows:
        d.rounded_rectangle(
            [x0, int(s * y), x0 + int((x_end - x0) * scale), int(s * y) + lw],
            radius=lw // 2,
            fill=BLUE,
        )
    return img


def main() -> None:
    base = draw_icon(1024)
    base.resize((256, 256), Image.LANCZOS).save(OUT / "icon.png")
    # ICO 需包含多尺寸，Windows 各场景才清晰
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    base.save(OUT / "icon.ico", format="ICO", sizes=sizes)
    # UI 目录用图（fpk 桌面入口）
    for sz in (64, 256):
        base.resize((sz, sz), Image.LANCZOS).save(OUT / f"icon_{sz}.png")
    print("icons ->", OUT)
    for p in sorted(OUT.iterdir()):
        print("  ", p.name, f"{p.stat().st_size/1024:.1f} KB")


if __name__ == "__main__":
    main()
