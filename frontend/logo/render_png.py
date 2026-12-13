#!/usr/bin/env python3
"""Render SVG masters to PNG via headless Chromium (pw-venv python).
Transparent where SVG has no background. Also builds proof sheet."""
import os, sys
from playwright.sync_api import sync_playwright
HERE = os.path.dirname(os.path.abspath(__file__))

JOBS = [  # (svg, png, width, height)
    ("modelnet-logo.svg", "modelnet-logo-1024.png", 1024, 328),
    ("modelnet-logo.svg", "modelnet-logo-512.png", 512, 164),
    ("modelnet-logo.svg", "modelnet-logo-256.png", 256, 82),
    ("modelnet-flag.svg", "modelnet-flag-1024.png", 1024, 1024),
    ("modelnet-flag.svg", "modelnet-flag-512.png", 512, 512),
    ("modelnet-flag.svg", "modelnet-flag-256.png", 256, 256),
    ("modelnet-flag.svg", "favicon-64.png", 64, 64),
    ("modelnet-flag.svg", "favicon-32.png", 32, 32),
    ("modelnet-flag.svg", "favicon-16.png", 16, 16),
    ("modelnet-mono.svg", "modelnet-mono-512.png", 512, 512),
    ("modelnet-on-purple.svg", "modelnet-on-purple-1024.png", 1024, 328),
    ("modelnet-flag-on-purple.svg", "modelnet-flag-on-purple-512.png", 512, 512),
]

with sync_playwright() as p:
    b = p.chromium.launch()
    for svg_name, png_name, w, h in JOBS:
        svg = open(os.path.join(HERE, svg_name)).read()
        # scale svg to exact viewport
        html = (f'<html><head><style>*{{margin:0;padding:0}}'
                f'svg{{width:{w}px;height:{h}px;display:block}}</style></head>'
                f'<body>{svg}</body></html>')
        page = b.new_page(viewport={"width": w, "height": h})
        page.set_content(html)
        page.screenshot(path=os.path.join(HERE, png_name), omit_background=True)
        page.close()
        print(png_name, w, h)
    b.close()
print("done")
