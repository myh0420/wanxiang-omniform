"""万象 OmniForm 品牌标识：应用图标 / 独立符号 / 横向组合。

概念：万般格式（四枚小色块）汇入一个窗口，窗口内是一对双向交换箭头，
表达“多种格式在本地互转、一个窗口收口”。配色取自 web/app.css。
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# 输出固定在脚本旁边，不写死某台机器上的仓库绝对路径
OUT = Path(__file__).resolve().parent

TEAL_900 = "#04342c"
TEAL_800 = "#085041"
TEAL_600 = "#0f6e56"
TEAL_500 = "#1d9e75"
TEAL_100 = "#9fe1cb"
PAPER = "#faf9f6"
INK = "#1a1a19"
MUTED = "#5f5e5a"

BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
REG = r"C:\Windows\Fonts\msyh.ttc"
XINGKAI = r"C:\Windows\Fonts\STXINGKA.TTF"   # 定版：华文行楷字标


def swap_arrows(d, cx, cy, color, width=18, head=20):
    """两条平行对向斜箭：交换 / 互转，法线方向留足间距避免叠成一根。"""
    s2 = math.sqrt(2) / 2
    dx, dy = s2, -s2          # 对角方向
    nx, ny = s2, s2           # 法线
    off = 14
    half = 46

    def arrow(p, q):
        d.line([p, q], fill=color, width=width)
        ang = math.atan2(q[1] - p[1], q[0] - p[0])
        tx, ty = math.cos(ang), math.sin(ang)
        nx2, ny2 = -ty, tx
        bx = q[0] - tx * head
        by = q[1] - ty * head
        d.polygon([q, (bx + nx2 * head * 0.62, by + ny2 * head * 0.62),
                   (bx - nx2 * head * 0.62, by - ny2 * head * 0.62)], fill=color)

    a = ((cx - half * dx - off * nx, cy - half * dy - off * ny),
         (cx + half * dx - off * nx, cy + half * dy - off * ny))
    b = ((cx - half * dx + off * nx, cy - half * dy + off * ny),
         (cx + half * dx + off * nx, cy + half * dy + off * ny))
    arrow(*a)   # 左下 → 右上
    arrow(*b)   # 右上 → 左下


def draw_window(d, s, outline=None):
    """中央窗口 + 互转箭头。s 为画布尺寸。"""
    cx = cy = s / 2
    win = int(s * 0.422)
    d.rounded_rectangle(
        [cx - win / 2, cy - win / 2, cx + win / 2, cy + win / 2],
        radius=int(s * 0.086), fill=PAPER, outline=outline)
    swap_arrows(d, cx, cy, TEAL_600,
                width=int(s * 0.043), head=int(s * 0.045))


def corner_chips(d, s, bg_light=False):
    neutral = TEAL_100 if bg_light else PAPER
    mint = TEAL_500 if bg_light else TEAL_100
    chips = [
        (int(s * 0.195), int(s * 0.195), neutral),
        (int(s * 0.735), int(s * 0.195), mint),
        (int(s * 0.195), int(s * 0.735), mint),
        (int(s * 0.735), int(s * 0.735), neutral),
    ]
    c = int(s * 0.07)
    for x, y, col in chips:
        d.rounded_rectangle([x, y, x + c, y + c], radius=int(c * 0.28), fill=col)


# ---------- 1. 应用图标（512，深绿底） ----------
S = 512
icon = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(icon)
d.rounded_rectangle([0, 0, S, S], radius=112, fill=TEAL_800)
corner_chips(d, S)
draw_window(d, S)
icon.save(OUT + r"\logo-icon-512.png")

# ---------- 2. 独立符号（透明底，窗口+循环） ----------
sym = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(sym)
# 符号白底窗口，循环箭头用深绿
draw_window(d, S)
sym.save(OUT + r"\logo-symbol-transparent.png")

# ---------- 3. 横向组合（1200×400，白底） ----------
W, H = 1200, 400
lock = Image.new("RGB", (W, H), "#ffffff")
# 左侧图标缩放到 240
icon_small = icon.resize((240, 240), Image.LANCZOS)
lock.paste(icon_small, (96, 80), icon_small)

d = ImageDraw.Draw(lock)
f_zh = ImageFont.truetype(BOLD, 86)
f_en = ImageFont.truetype(REG, 34)
x = 396
d.text((x, 96), "万象", font=f_zh, fill=INK)
en = "OmniForm"
d.text((x + 6, 216), en, font=f_en, fill=TEAL_600, spacing=4)
lock.save(OUT + r"\logo-lockup-horizontal.png")

# ---------- 4. 浅色图标（白底深绿符号，备用） ----------
light = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(light)
d.rounded_rectangle([0, 0, S, S], radius=112, fill="#ffffff",
                    outline=TEAL_100, width=4)
corner_chips(d, S, bg_light=True)
draw_window(d, S, outline=TEAL_100)
light.save(OUT + r"\logo-icon-light-512.png")

def exchange_glyph(d, cx, cy, s):
    """左右两个文件方块 + 上下对向双箭，突出“格式互换”。"""
    cs = int(s * 0.082)          # 文件方块边长
    dx = int(s * 0.105)          # 方块中心到中线的水平距离
    # 左右文件方块
    left = [cx - cs - dx, cy - cs / 2, cx - dx, cy + cs / 2]
    right = [cx + dx, cy - cs / 2, cx + dx + cs, cy + cs / 2]
    for box in (left, right):
        d.rounded_rectangle(box, radius=int(cs * 0.24), fill=TEAL_100,
                            outline=TEAL_600, width=int(s * 0.012))
    # 上下两条水平对向箭
    w = int(s * 0.022)
    head = int(s * 0.03)
    y_up = cy - int(s * 0.028)
    y_dn = cy + int(s * 0.028)
    x0 = cx - int(s * 0.075)
    x1 = cx + int(s * 0.075)
    d.line([(x0, y_up), (x1, y_up)], fill=TEAL_600, width=w)
    d.polygon([(x1 + head * 0.7, y_up), (x1, y_up - head * 0.62),
               (x1, y_up + head * 0.62)], fill=TEAL_600)
    d.line([(x1, y_dn), (x0, y_dn)], fill=TEAL_600, width=w)
    d.polygon([(x0 - head * 0.7, y_dn), (x0, y_dn - head * 0.62),
               (x0, y_dn + head * 0.62)], fill=TEAL_600)


def draw_window_v2(d, s, outline=None):
    """v2 窗口：白窗 + 互换文件双箭。"""
    cx = cy = s / 2
    win = int(s * 0.422)
    d.rounded_rectangle(
        [cx - win / 2, cy - win / 2, cx + win / 2, cy + win / 2],
        radius=int(s * 0.086), fill=PAPER, outline=outline)
    exchange_glyph(d, cx, cy, s)


# ---------- v2：突出格式互换 ----------
icon2 = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(icon2)
d.rounded_rectangle([0, 0, S, S], radius=112, fill=TEAL_800)
corner_chips(d, S)
draw_window_v2(d, S)
icon2.save(OUT + r"\logo-v2-icon-512.png")

light2 = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(light2)
d.rounded_rectangle([0, 0, S, S], radius=112, fill="#ffffff",
                    outline=TEAL_100, width=4)
corner_chips(d, S, bg_light=True)
draw_window_v2(d, S, outline=TEAL_100)
light2.save(OUT + r"\logo-v2-icon-light-512.png")

lock2 = Image.new("RGB", (W, H), "#ffffff")
icon2_small = icon2.resize((240, 240), Image.LANCZOS)
lock2.paste(icon2_small, (96, 80), icon2_small)
d = ImageDraw.Draw(lock2)
d.text((x, 96), "万象", font=f_zh, fill=INK)
d.text((x + 6, 216), en, font=f_en, fill=TEAL_600, spacing=4)
lock2.save(OUT + r"\logo-v2-lockup-horizontal.png")

def exchange_glyph_text(d, cx, cy, s, left="PDF", right="MP4"):
    """左右格式字样 + 上下对向双箭，突出格式互换。"""
    dx = int(s * 0.125)
    f = ImageFont.truetype(BOLD, int(s * 0.046))
    d.text((cx - dx, cy), left, font=f, fill=TEAL_600, anchor="mm")
    d.text((cx + dx, cy), right, font=f, fill=TEAL_600, anchor="mm")
    w = int(s * 0.022)
    head = int(s * 0.026)
    y_up = cy - int(s * 0.028)
    y_dn = cy + int(s * 0.028)
    x0 = cx - int(s * 0.05)
    x1 = cx + int(s * 0.05)
    d.line([(x0, y_up), (x1, y_up)], fill=TEAL_600, width=w)
    d.polygon([(x1 + head * 0.7, y_up), (x1, y_up - head * 0.62),
               (x1, y_up + head * 0.62)], fill=TEAL_600)
    d.line([(x1, y_dn), (x0, y_dn)], fill=TEAL_600, width=w)
    d.polygon([(x0 - head * 0.7, y_dn), (x0, y_dn - head * 0.62),
               (x0, y_dn + head * 0.62)], fill=TEAL_600)


def draw_window_v3(d, s, outline=None, left="PDF", right="MP4"):
    """v3 窗口：白窗 + 格式字样互换。"""
    cx = cy = s / 2
    win = int(s * 0.422)
    d.rounded_rectangle(
        [cx - win / 2, cy - win / 2, cx + win / 2, cy + win / 2],
        radius=int(s * 0.086), fill=PAPER, outline=outline)
    exchange_glyph_text(d, cx, cy, s, left, right)


# ---------- v3：格式字样互换 ----------
icon3 = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(icon3)
d.rounded_rectangle([0, 0, S, S], radius=112, fill=TEAL_800)
corner_chips(d, S)
draw_window_v3(d, S)
icon3.save(OUT + r"\logo-v3-icon-512.png")

light3 = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(light3)
d.rounded_rectangle([0, 0, S, S], radius=112, fill="#ffffff",
                    outline=TEAL_100, width=4)
corner_chips(d, S, bg_light=True)
draw_window_v3(d, S, outline=TEAL_100)
light3.save(OUT + r"\logo-v3-icon-light-512.png")

lock3 = Image.new("RGB", (W, H), "#ffffff")
icon3_small = icon3.resize((240, 240), Image.LANCZOS)
lock3.paste(icon3_small, (96, 80), icon3_small)
d = ImageDraw.Draw(lock3)
d.text((x, 96), "万象", font=f_zh, fill=INK)
d.text((x + 6, 216), en, font=f_en, fill=TEAL_600, spacing=4)
lock3.save(OUT + r"\logo-v3-lockup-horizontal.png")

# ---------- v3b：另一组格式字样 PNG ⇄ MP4 ----------
icon3b = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(icon3b)
d.rounded_rectangle([0, 0, S, S], radius=112, fill=TEAL_800)
corner_chips(d, S)
draw_window_v3(d, S, left="PNG", right="MP4")
icon3b.save(OUT + r"\logo-v3b-icon-512.png")

light3b = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(light3b)
d.rounded_rectangle([0, 0, S, S], radius=112, fill="#ffffff",
                    outline=TEAL_100, width=4)
corner_chips(d, S, bg_light=True)
draw_window_v3(d, S, outline=TEAL_100, left="PNG", right="MP4")
light3b.save(OUT + r"\logo-v3b-icon-light-512.png")

# ---------- 三版并排对比图 ----------
comp = Image.new("RGB", (1260, 480), "#ffffff")
dc = ImageDraw.Draw(comp)
shots = [
    (OUT + r"\logo-icon-512.png", "v1 斜箭交换", "偏循环/刷新，缩到最小最整"),
    (OUT + r"\logo-v2-icon-512.png", "v2 方块双箭", "双向互换，小尺寸最稳"),
    (OUT + r"\logo-v3-icon-512.png", "v3 字样互换", "PDF 互转 MP4，语义最直白"),
]
cell = 390
icon_size = 300
ft = ImageFont.truetype(BOLD, 30)
fn = ImageFont.truetype(REG, 20)
for i, (path, title, note) in enumerate(shots):
    im = Image.open(path).convert("RGBA").resize((icon_size, icon_size), Image.LANCZOS)
    col_x = 60 + i * cell + (cell - icon_size) // 2
    comp.paste(im, (col_x, 40), im)
    tx = 60 + i * cell + (cell - dc.textlength(title, font=ft)) / 2
    dc.text((tx, 370), title, font=ft, fill=INK)
    nx = 60 + i * cell + (cell - dc.textlength(note, font=fn)) / 2
    dc.text((nx, 415), note, font=fn, fill=MUTED)
comp.save(OUT + r"\logo-comparison.png")

# ---------- v4：行书/舒体字标 ----------
def make_cao_lockup(font_path, out_name):
    lk = Image.new("RGB", (W, H), "#ffffff")
    sm = icon3.resize((240, 240), Image.LANCZOS)
    lk.paste(sm, (96, 80), sm)
    dd = ImageDraw.Draw(lk)
    f_cao = ImageFont.truetype(font_path, 96)
    dd.text((x, 88), "万象", font=f_cao, fill=INK)
    dd.text((x + 6, 224), en, font=f_en, fill=TEAL_600, spacing=4)
    lk.save(OUT + "\\" + out_name)

make_cao_lockup(XINGKAI, "logo-v4-lockup-horizontal.png")
make_cao_lockup(r"C:\Windows\Fonts\FZSTK.TTF", "logo-v4b-lockup-horizontal.png")

# ---------- 定版导出：V4 华文行楷 + 字样互换 ----------
# 深色 / 浅色图标以 v3 PDF 互转 MP4 为准
icon3.save(OUT + r"\logo-icon-512.png")
light3.save(OUT + r"\logo-icon-light-512.png")

# 透明底独立符号
sym_final = Image.new("RGBA", (S, S), (0, 0, 0, 0))
draw_final = ImageDraw.Draw(sym_final)
draw_window_v3(draw_final, S)
sym_final.save(OUT + r"\logo-symbol-transparent.png")

# 行楷横版组合
final_lock = Image.new("RGB", (W, H), "#ffffff")
final_small = icon3.resize((240, 240), Image.LANCZOS)
final_lock.paste(final_small, (96, 80), final_small)
df = ImageDraw.Draw(final_lock)
f_cao = ImageFont.truetype(XINGKAI, 96)
df.text((x, 88), "万象", font=f_cao, fill=INK)
df.text((x + 6, 224), en, font=f_en, fill=TEAL_600, spacing=4)
final_lock.save(OUT + r"\logo-lockup-horizontal.png")

# 多尺寸 ICO（favicon / 安装器）
icon3.save(OUT + r"\logo.ico",
           sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
                  (64, 64), (128, 128), (256, 256)])

print("done")
