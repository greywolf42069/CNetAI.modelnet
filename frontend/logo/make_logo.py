#!/usr/bin/env python3
"""ModelNet logo generator — Win95 homage, our own mark.
Four waving purple panes + eclipse disc at the cross (the ModelNet element).
Writes SVG masters; PNGs rendered via headless Chromium (render_png.py).
"""
import os
HERE = os.path.dirname(os.path.abspath(__file__))

# Brand palette (matches frontend/style.css)
DEEP = "#2a0850"; PURPLE = "#4b0082"; BRIGHT = "#8a2be2"
PANE_TL = "#8a2be2"   # violet
PANE_TR = "#d633ff"   # magenta
PANE_BL = "#4b0082"   # deep purple
PANE_BR = "#b388ff"   # lavender

# Flag mesh: waving, slight perspective (right edge shorter).
# Corners per pane (TL, TR, BR, BL), gaps between panes.
PANES = [
    ((32,54),(119,39),(119,107),(26,125)),    # TL
    ((129,40),(230,68),(234,125),(129,109)),  # TR
    ((26,135),(119,118),(119,183),(32,206)),  # BL
    ((129,119),(234,135),(230,192),(129,185)),# BR
]
ECLIPSE_C = (124,113); ECLIPSE_R = 25

def pane_path(c, bulge=-4):
    """Quad with curved top/bottom edges (wave). bulge<0 crests up."""
    (x1,y1),(x2,y2),(x3,y3),(x4,y4) = c
    mt = ((x1+x2)/2, (y1+y2)/2 + bulge)
    mb = ((x4+x3)/2, (y4+y3)/2 + bulge)
    return (f"M{x1},{y1} Q{mt[0]:.1f},{mt[1]:.1f} {x2},{y2} "
            f"L{x3},{y3} Q{mb[0]:.1f},{mb[1]:.1f} {x4},{y4} Z")

def flag(mono=False, uid=""):
    colors = [PURPLE]*4 if mono else [PANE_TL,PANE_TR,PANE_BL,PANE_BR]
    parts = []
    if mono:
        # eclipse as negative space: mask cuts disc, ring drawn in purple
        parts.append(f'<defs><mask id="ecut{uid}">'
                     f'<rect x="0" y="0" width="256" height="256" fill="#fff"/>'
                     f'<circle cx="{ECLIPSE_C[0]}" cy="{ECLIPSE_C[1]}" r="{ECLIPSE_R}" fill="#000"/>'
                     f'</mask></defs>')
        parts.append(f'<g mask="url(#ecut{uid})">')
    for c,col in zip(PANES,colors):
        parts.append(f'<path d="{pane_path(c)}" fill="{col}"/>')
    if mono:
        parts.append('</g>')
        parts.append(f'<circle cx="{ECLIPSE_C[0]}" cy="{ECLIPSE_C[1]}" r="{ECLIPSE_R-3}" '
                     f'fill="none" stroke="{PURPLE}" stroke-width="5"/>')
        # shard diamond in the cut
        cx,cy = ECLIPSE_C
        parts.append(f'<path d="M{cx},{cy-13} L{cx+8},{cy} L{cx},{cy+13} L{cx-8},{cy} Z" fill="{PURPLE}"/>')
    else:
        cx,cy = ECLIPSE_C
        # corona ring + black disc + lavender shard
        parts.append(f'<circle cx="{cx}" cy="{cy}" r="{ECLIPSE_R+3}" fill="#f3e8ff"/>')
        parts.append(f'<circle cx="{cx}" cy="{cy}" r="{ECLIPSE_R}" fill="#0a0018"/>')
        parts.append(f'<path d="M{cx},{cy-14} L{cx+9},{cy} L{cx},{cy+14} L{cx-9},{cy} Z" fill="#b388ff"/>')
        parts.append(f'<path d="M{cx},{cy-14} L{cx+9},{cy} L{cx},{cy} Z" fill="#e9d5ff"/>')
    return "\n".join(parts)

FONT = "font-family=\"'Arial Black',Arial,'Liberation Sans',sans-serif\" font-weight=\"900\" font-style=\"italic\""

def wordmark(dark=True):
    m = "#1e1033" if dark else "#ffffff"
    n = BRIGHT if dark else "#d633ff"
    s = PURPLE if dark else "#b388ff"
    return f'''<text x="262" y="126" font-size="94" letter-spacing="-3" {FONT}><tspan fill="{m}">Model</tspan><tspan fill="{n}">Net</tspan></text>
<rect x="268" y="146" width="330" height="5" fill="{s}"/>
<text x="268" y="190" font-size="36" letter-spacing="22" font-family="Arial,'Liberation Sans',sans-serif" font-weight="700" fill="{s}">STATE</text>'''

def svg(w,h,body):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
            f'width="{w}" height="{h}">\n{body}\n</svg>\n')

files = {
 "modelnet-logo.svg":        svg(800,256, flag()+wordmark(True)),
 "modelnet-flag.svg":        svg(256,256, flag()),
 "modelnet-mono.svg":        svg(256,256, flag(mono=True)),
 "modelnet-on-purple.svg":   svg(800,256, f'<rect width="800" height="256" fill="{DEEP}"/>\n'+flag()+wordmark(False)),
 "modelnet-flag-on-purple.svg": svg(256,256, f'<rect width="256" height="256" fill="{DEEP}"/>\n'+flag()),
}
for name,content in files.items():
    open(os.path.join(HERE,name),"w").write(content)
    print(name, len(content))
