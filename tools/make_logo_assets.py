"""把根目录的 logo.png 处理成各场景可用的小尺寸资源。

为什么要处理而不是直接用：
1. 原图 2048×2048 / 1.5 MB，且四周留白很大——直接放进页面/PPT 会既占带宽又显得图标过小；
2. 网页 header、favicon、PPT 封面、README 需要的尺寸各不相同。

产物：
    webapp/static/logo.png      256×256  网页 header
    webapp/static/favicon.png    64×64   浏览器标签页图标
    docs/assets/logo.png        512×512  README / PPT 封面
"""
from __future__ import annotations

import pathlib

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "logo.png"


def trim_white(img: Image.Image, threshold: int = 244) -> Image.Image:
    """裁掉四周近白留白，让图标在页面里占满视觉框。"""
    rgb = img.convert("RGB")
    # 用极坐标化的差分图找非白区域
    mask = rgb.point(lambda v: 0 if v >= threshold else 255).convert("L")
    box = mask.getbbox()
    if not box:
        return img
    left, top, right, bottom = box
    pad = max(4, int(min(img.size) * 0.02))
    left = max(0, left - pad)
    top = max(0, top - pad)
    right = min(img.size[0], right + pad)
    bottom = min(img.size[1], bottom + pad)
    return img.crop((left, top, right, bottom))


def pad_to_square(img: Image.Image) -> Image.Image:
    """补成正方形（居中，透明填充）。

    注意：这里必须**补边**而不是**裁剪**——logo 裁白后是 1298×1034（横向更长），
    若按短边裁成正方形会左右各切掉 132px，把 C 和 R 的边缘切掉。
    """
    width, height = img.size
    side = max(width, height)
    canvas = Image.new("RGBA", (side, side), (255, 255, 255, 0))
    canvas.paste(img, ((side - width) // 2, (side - height) // 2), img)
    return canvas


def main() -> int:
    if not SRC.exists():
        print(f"[logo] 未找到 {SRC}")
        return 1
    with Image.open(SRC) as raw:
        print(f"[logo] 原图：format={raw.format} size={raw.size} mode={raw.mode} "
              f"bytes={SRC.stat().st_size}")
        base = trim_white(raw.convert("RGBA"))
        print(f"[logo] 裁白后：size={base.size}")
        base = pad_to_square(base)

        targets = [
            (ROOT / "webapp" / "static" / "logo.png", 256),
            (ROOT / "webapp" / "static" / "favicon.png", 64),
            (ROOT / "docs" / "assets" / "logo.png", 384),
        ]
        for path, size in targets:
            path.parent.mkdir(parents=True, exist_ok=True)
            resized = base.resize((size, size), Image.LANCZOS)
            # 量化到 256 色调色板：logo 是扁平配色 + 少量渐变，视觉无差但体积显著下降。
            # RGBA 图只能用 FASTOCTREE / libimagequant（MEDIANCUT 仅支持 RGB）。
            quantized = resized.quantize(colors=256, method=Image.FASTOCTREE)
            quantized.save(path, format="PNG", optimize=True)
            print(f"[logo] 写出 {path.relative_to(ROOT)} {size}×{size} "
                  f"{path.stat().st_size} 字节")

    # 校验产物可被重新打开
    for path, size in targets:
        with Image.open(path) as check:
            assert check.size == (size, size), f"{path} 尺寸不符：{check.size}"
    print("[logo] 校验通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
