#!/usr/bin/env python3
"""bundle.py — regenerate modelnet95.html (single-file build).
Inlines style.css, config.js, fs1071.js, app.js into index.html. No external refs.
Usage: python3 bundle.py   (run from frontend/)
"""
import re, sys

html = open("index.html", encoding="utf-8").read()
css = open("style.css", encoding="utf-8").read()
cfg = open("config.js", encoding="utf-8").read()
fs = open("fs1071.js", encoding="utf-8").read()
app = open("app.js", encoding="utf-8").read()
pwa = open("pwa.js", encoding="utf-8").read()
bbs = open("bbs.js", encoding="utf-8").read()
ctx = open("ctxmenu.js", encoding="utf-8").read()
cp = open("controlpanel.js", encoding="utf-8").read()
sh = open("shell95.js", encoding="utf-8").read()
fc = open("files-content.js", encoding="utf-8").read()
fl = open("files.js", encoding="utf-8").read()
dex = open("dex.js", encoding="utf-8").read()
# no </script> or </style> may appear inside inlined sources (they don't — verify)
for name, src in [("style.css", css), ("config.js", cfg), ("fs1071.js", fs), ("app.js", app), ("pwa.js", pwa), ("ctxmenu.js", ctx), ("controlpanel.js", cp), ("shell95.js", sh), ("files-content.js", fc), ("files.js", fl), ("bbs.js", bbs), ("dex.js", dex)]:
    tag = "</style>" if name.endswith("css") else "</script>"
    if tag in src.lower():
        sys.exit(f"error: {name} contains {tag} — cannot inline safely")

html = html.replace('<link rel="stylesheet" href="style.css">',
                    "<style>\n" + css + "\n</style>")
html = html.replace('<script src="config.js"></script>',
                    "<script>\n" + cfg + "\n</script>")
html = html.replace('<script src="fs1071.js"></script>',
                   "<script>\n" + fs + "\n</script>")
html = html.replace('<script src="app.js"></script>',
                   "<script>\n" + app + "\n</script>")
html = html.replace('<script src="ctxmenu.js"></script>',
                    "<script>\n" + ctx + "\n</script>")
html = html.replace('<script src="controlpanel.js"></script>',
                    "<script>\n" + cp + "\n</script>")
html = html.replace('<script src="shell95.js"></script>',
                    "<script>\n" + sh + "\n</script>")
html = html.replace('<script src="files-content.js"></script>',
                    "<script>\n" + fc + "\n</script>")
html = html.replace('<script src="files.js"></script>',
                    "<script>\n" + fl + "\n</script>")
html = html.replace('<script src="bbs.js"></script>',
                    "<script>\n" + bbs + "\n</script>")
html = html.replace('<script src="dex.js"></script>',
                    "<script>\n" + dex + "\n</script>")
html = html.replace('<script src="pwa.js"></script>',
                    "<script>\n" + pwa + "\n</script>")
# PWA-only external refs don't belong in the single-file bundle
html = re.sub(r'<link rel="(?:manifest|apple-touch-icon|icon)"[^>]*>\n?', '', html)
html = re.sub(r'<meta property="og:image"[^>]*>\n?', '', html)

markup = re.sub(r'<script>.*?</script>', '', html, flags=re.S)
leftover = re.findall(r'(?:src|href)="(?!#|https?://|data:)[^"]+"', markup)
if leftover:
    sys.exit("error: external refs remain: " + str(leftover))

open("modelnet95.html", "w", encoding="utf-8").write(html)
print(f"modelnet95.html written: {len(html.encode('utf-8'))} bytes")