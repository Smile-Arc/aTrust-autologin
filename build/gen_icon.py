# -*- coding: utf-8 -*-
"""Generate the original suite mark and matching Windows icons (Pillow only)."""
from pathlib import Path
from PIL import Image, ImageDraw

BUILD = Path(__file__).resolve().parent
SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)


def cubic(start, a, b, end):
    return [tuple((1-t)**3*start[i] + 3*(1-t)**2*t*a[i]
                  + 3*(1-t)*t*t*b[i] + t**3*end[i] for i in (0, 1))
            for t in (index / 24 for index in range(25))]


def draw_mark(kind="app"):
    scale = 4
    size = 256 * scale
    image = Image.new("RGBA", (size, size))
    background = Image.new("RGBA", image.size)
    draw = ImageDraw.Draw(background)
    for y in range(size):
        t = y / (size - 1)
        color = tuple(round(a + (b-a)*t) for a, b in zip((17, 158, 139), (5, 93, 88)))
        draw.line((0, y, size, y), fill=(*color, 255))
    mask = Image.new("L", image.size)
    ImageDraw.Draw(mask).rounded_rectangle((8*scale, 8*scale, 248*scale, 248*scale),
                                           radius=56*scale, fill=255)
    image.paste(background, (0, 0), mask)
    draw = ImageDraw.Draw(image)
    def stroke(points, color="white", width=11):
        points = [(round(x*scale), round(y*scale)) for x, y in points]
        draw.line(points, fill=color, width=width*scale, joint="curve")
        radius = width*scale / 2
        for x, y in (points[0], points[-1]):
            draw.ellipse((x-radius, y-radius, x+radius, y+radius), fill=color)
    shield = [(128, 48), (189, 70), (189, 124)]
    shield += cubic((189, 124), (189, 166), (160, 190), (128, 210))
    shield += cubic((128, 210), (96, 190), (67, 166), (67, 124))
    shield += [(67, 70), (128, 48)]
    stroke(shield)
    stroke([(99, 125), (119, 145), (158, 103)], width=13)
    draw.ellipse((188*scale, 43*scale, 210*scale, 65*scale), fill="#E4C882")
    if kind != "app":
        draw.rounded_rectangle((157*scale, 157*scale, 245*scale, 245*scale),
                               radius=25*scale, fill="#FFFFFF")
        if kind == "setup":
            stroke([(201, 178), (201, 217)], "#087F72", 8)
            stroke([(185, 202), (201, 218), (217, 202)], "#087F72", 8)
        else:
            stroke([(183, 201), (219, 201)], "#B84743", 9)
    return image.resize((256, 256), Image.Resampling.LANCZOS)


def main():
    for kind in ("app", "setup", "uninstall"):
        image = draw_mark(kind)
        image.save(BUILD / (kind + "_icon.ico"), sizes=[(n, n) for n in SIZES])
        if kind == "app":
            for size in (64, 96, 128, 256):
                image.resize((size, size), Image.Resampling.LANCZOS).save(
                    BUILD / ("app_icon_%d.png" % size))
    svg = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
<defs><linearGradient id="teal" x2="0" y2="1"><stop stop-color="#119E8B"/>
<stop offset="1" stop-color="#055D58"/></linearGradient></defs>
<rect x="8" y="8" width="240" height="240" rx="56" fill="url(#teal)"/>
<path d="M128 48 189 70V124C189 166 160 190 128 210C96 190 67 166 67 124V70Z"
fill="none" stroke="white" stroke-width="11" stroke-linejoin="round"/>
<path d="m99 125 20 20 39-42" fill="none" stroke="white" stroke-width="13"
stroke-linecap="round" stroke-linejoin="round"/>
<circle cx="199" cy="54" r="11" fill="#E4C882"/></svg>'''
    (BUILD / "app_mark.svg").write_text(svg, encoding="utf-8")
    print("Generated original app, setup and uninstall icons at %s" % BUILD)


if __name__ == "__main__":
    main()
