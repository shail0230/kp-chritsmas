from PIL import Image, ImageDraw, ImageFilter
import math

def make(source, output, kind):
    im = Image.open(source).convert('RGBA')
    im = im.crop(im.getbbox())
    im.thumbnail((850, 850), Image.Resampling.LANCZOS)
    W = H = 900
    frames = []
    n = 48
    for i in range(n):
        p = 2 * math.pi * i / n
        canvas = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        if kind == 'gifts':
            # A buoyant lift and settle, with small golden sparkles around the presents.
            scale = 1 + .012 * (0.5 - 0.5 * math.cos(p))
            obj = im.resize((int(im.width*scale), int(im.height*scale)), Image.Resampling.LANCZOS)
            x = (W-obj.width)//2
            y = (H-obj.height)//2 - round(8 * math.sin(p))
        else:
            # A restrained side-to-side sway around the bow's center knot.
            obj = im.rotate(2.2 * math.sin(p), resample=Image.Resampling.BICUBIC, expand=True)
            x = (W-obj.width)//2
            y = (H-obj.height)//2 + round(4 * math.sin(p))
        canvas.alpha_composite(obj, (x, y))
        if kind == 'gifts':
            d = ImageDraw.Draw(canvas, 'RGBA')
            for j in range(8):
                a = 2*math.pi*j/8 + p
                cx, cy = W/2 + 390*math.cos(a), H/2 + 365*math.sin(a)
                radius = 3 + 2*(.5+.5*math.sin(p+j))
                d.ellipse((cx-radius,cy-radius,cx+radius,cy+radius), fill=(255,220,130,170))
        frames.append(canvas)
    frames[0].save(output, save_all=True, append_images=frames[1:], duration=83,
                   loop=0, disposal=2, optimize=True)

make(r'C:\Users\Adm!n\Downloads\KP_Christmas_Gifts.png', 'KP_Christmas_Gifts_Animated.gif', 'gifts')
make(r'C:\Users\Adm!n\Downloads\KP_Christmas_Bow.png', 'KP_Christmas_Bow_Animated.gif', 'bow')
