from PIL import Image
import math

src = Image.open(r'C:\Users\Adm!n\Downloads\KP_Santa_Reindeer.png').convert('RGBA')
# Trim empty transparent margins while retaining a little breathing room.
bbox = src.getbbox()
src = src.crop(bbox)
W, H = 1200, 500
src.thumbnail((1120, 430), Image.Resampling.LANCZOS)
frames = []
N = 60  # 5 seconds at 12 fps; seamless loop
for i in range(N):
    phase = 2 * math.pi * i / N
    frame = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    # The team cycles through a running stride while the sleigh glides.
    x = int((W - src.width) / 2 + 10 * math.sin(phase))
    y = int((H - src.height) / 2 + 7 * math.sin(2 * phase))
    frame.alpha_composite(src, (x, y))
    frames.append(frame)
frames[0].save('Santa_Reindeer_Running.gif', save_all=True,
               append_images=frames[1:], duration=83, loop=0,
               disposal=2, optimize=True, transparency=0)
