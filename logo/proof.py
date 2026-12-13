#!/usr/bin/env python3
from PIL import Image, ImageDraw, ImageFont
import os
os.chdir(os.path.dirname(os.path.abspath(__file__)))
F=ImageFont.truetype("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",22)
sheet=Image.new("RGB",(1100,980),"white"); d=ImageDraw.Draw(sheet)
def paste(name,x,y,w=None):
    im=Image.open(name).convert("RGBA")
    if w: im=im.resize((w,int(im.height*w/im.width)),Image.LANCZOS)
    sheet.paste(im,(x,y),im); return im
d.text((30,15),"1 FULL LOGO",fill="#2a0850",font=F); paste("modelnet-logo-1024.png",30,50,760)
paste("modelnet-on-purple-1024.png",30,310,760)
d.text((30,585),"2 FLAG",fill="#2a0850",font=F); paste("modelnet-flag-512.png",30,615,220)
d.text((280,585),"3 MONO",fill="#2a0850",font=F); paste("modelnet-mono-512.png",280,615,220)
d.text((530,585),"SIZES 64/32/16 + 32x6",fill="#2a0850",font=F)
paste("favicon-64.png",530,615); paste("favicon-32.png",620,615); paste("favicon-16.png",675,615)
im=Image.open("favicon-32.png").convert("RGBA").resize((192,192),Image.NEAREST)
sheet.paste(im,(760,615),im)
sheet.save("proof-sheet.png"); print(sheet.size)
