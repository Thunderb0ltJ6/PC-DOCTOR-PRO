"""Generates the original PC Doctor Pro logo (shield + heartbeat line + check) and window icons."""
from pathlib import Path
from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "assets"
OUT.mkdir(exist_ok=True)
S = 2048  # supersampled canvas


def make():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for y in range(S):  # navy rounded-square background with vertical gradient
        t = y / S
        d.line([(0, y), (S, y)], fill=(int(11 + 8 * t), int(18 + 14 * t), int(40 + 30 * t), 255))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S, S], 460, fill=255)
    img.putalpha(mask)
    d = ImageDraw.Draw(img)
    cx = S // 2
    shield = [(cx, 250), (1640, 520), (1640, 1050), (cx + 330, 1500), (cx, 1800), (cx - 330, 1500), (408, 1050), (408, 520)]
    d.polygon(shield, fill=(37, 99, 235, 255))
    inner = [(cx, 360), (1530, 585), (1530, 1030), (cx + 290, 1420), (cx, 1670), (cx - 290, 1420), (518, 1030), (518, 585)]
    d.polygon(inner, fill=(15, 28, 58, 255))
    pulse = [(560, 1000), (780, 1000), (880, 760), (1030, 1250), (1150, 880), (1230, 1000), (1490, 1000)]  # heartbeat
    d.line(pulse, fill=(34, 197, 94, 255), width=70, joint="curve")
    for x, y in (pulse[0], pulse[-1]):
        d.ellipse([x - 35, y - 35, x + 35, y + 35], fill=(34, 197, 94, 255))
    d.ellipse([cx + 330, 1330, cx + 610, 1610], fill=(34, 197, 94, 255))  # check badge
    d.line([(cx + 395, 1475), (cx + 455, 1535), (cx + 560, 1415)], fill=(11, 18, 32, 255), width=46, joint="curve")
    return img


logo = make()
logo.resize((512, 512), Image.LANCZOS).save(OUT / "logo.png")
logo.resize((64, 64), Image.LANCZOS).save(OUT / "logo_64.png")
logo.resize((256, 256), Image.LANCZOS).save(OUT / "pcdoctor.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("assets written:", sorted(p.name for p in OUT.iterdir()))
