# ST7789_driver.py - FrameBuffer 双缓冲高性能版
# 所有绘制操作写入内存 FrameBuffer，flush() 一次性推送到屏幕
# 彻底消除滚屏闪烁

from machine import Pin, SPI
import struct
import time

# ── ST7789 命令 ──────────────────────────────────────────────
ST7789_SWRESET   = 0x01
ST7789_SLPOUT    = 0x11
ST7789_NORON     = 0x13
ST7789_INVON     = 0x21
ST7789_DISPON    = 0x29
ST7789_CASET     = 0x2A
ST7789_RASET     = 0x2B
ST7789_RAMWR     = 0x2C
ST7789_MADCTL    = 0x36
ST7789_COLMOD    = 0x3A

MADCTL_MY  = 0x80
MADCTL_MX  = 0x40
MADCTL_MV  = 0x20
MADCTL_BGR = 0x08

# ── 颜色常量 RGB565 ──────────────────────────────────────────
COLOR_BLACK   = 0x0000
COLOR_WHITE   = 0xFFFF
COLOR_RED     = 0xF800
COLOR_GREEN   = 0x07E0
COLOR_BLUE    = 0x001F
COLOR_YELLOW  = 0xFFE0
COLOR_CYAN    = 0x07FF
COLOR_MAGENTA = 0xF81F

def flush_area(self, x, y, w, h):
    # 设置屏幕显示窗口
    self.set_window(x, y, x + w - 1, y + h - 1)
    # 截取对应区域帧缓存数据发送
    line_bytes = self.width * 2
    start = y * line_bytes
    end = (y + h) * line_bytes
    self.write_data(self.fb[start:end])


# ════════════════════════════════════════════════════════════
#  ScreenBuffer：纯内存 RGB565 画布
#  所有像素操作在此类完成，不涉及 SPI
# ════════════════════════════════════════════════════════════
class ScreenBuffer:
    """
    宽×高 RGB565 内存画布
    存储格式：大端，每像素 2 字节，行优先
    buf[y * width * 2 + x * 2]     = 高字节
    buf[y * width * 2 + x * 2 + 1] = 低字节
    """

    def __init__(self, width, height):
        self.width  = width
        self.height = height
        self.buf    = bytearray(width * height * 2)
        self.mv     = memoryview(self.buf)

    # ── 内联辅助：把颜色分成高低字节 ────────────────────────
    @staticmethod
    def _hi(c): return (c >> 8) & 0xFF
    @staticmethod
    def _lo(c): return  c & 0xFF

    # ── 像素 ─────────────────────────────────────────────────
    def pixel(self, x, y, color):
        if 0 <= x < self.width and 0 <= y < self.height:
            i = (y * self.width + x) * 2
            self.buf[i]     = (color >> 8) & 0xFF
            self.buf[i + 1] =  color & 0xFF

    # ── 水平线（最快路径）────────────────────────────────────
    def hline(self, x, y, w, color):
        if y < 0 or y >= self.height: return
        x0 = max(x, 0)
        x1 = min(x + w, self.width)
        if x0 >= x1: return
        hi, lo = (color >> 8) & 0xFF, color & 0xFF
        base   = y * self.width * 2
        for xi in range(x0, x1):
            i = base + xi * 2
            self.buf[i]     = hi
            self.buf[i + 1] = lo

    # ── 垂直线 ───────────────────────────────────────────────
    def vline(self, x, y, h, color):
        if x < 0 or x >= self.width: return
        y0 = max(y, 0)
        y1 = min(y + h, self.height)
        hi, lo = (color >> 8) & 0xFF, color & 0xFF
        for yi in range(y0, y1):
            i = (yi * self.width + x) * 2
            self.buf[i]     = hi
            self.buf[i + 1] = lo

    # ── 填充矩形 ─────────────────────────────────────────────
    def fill_rect(self, x, y, w, h, color):
        x0 = max(x, 0);  x1 = min(x + w, self.width)
        y0 = max(y, 0);  y1 = min(y + h, self.height)
        if x0 >= x1 or y0 >= y1: return
        hi, lo  = (color >> 8) & 0xFF, color & 0xFF
        row_pat = bytes([hi, lo] * (x1 - x0))
        stride  = self.width * 2
        for yi in range(y0, y1):
            base = yi * stride + x0 * 2
            self.mv[base: base + len(row_pat)] = row_pat

    def fill(self, color):
        self.fill_rect(0, 0, self.width, self.height, color)

    # ── 矩形边框 ─────────────────────────────────────────────
    def rect(self, x, y, w, h, color):
        self.hline(x,         y,         w, color)
        self.hline(x,         y + h - 1, w, color)
        self.vline(x,         y,         h, color)
        self.vline(x + w - 1, y,         h, color)

    # ── 写入 RGB565 块（来自 bytes/bytearray）────────────────
    def blit(self, src, x, y, w, h):
        """
        把 src（RGB565 大端，w×h×2 字节）写入画布 (x,y) 处
        自动裁剪越界区域
        """
        x0 = max(x, 0);  x1 = min(x + w, self.width)
        y0 = max(y, 0);  y1 = min(y + h, self.height)
        if x0 >= x1 or y0 >= y1: return

        src_mv  = memoryview(src)
        stride  = self.width * 2
        src_row = w * 2

        for yi in range(y0, y1):
            src_y   = yi - y
            dst_off = yi * stride + x0 * 2
            src_off = src_y * src_row + (x0 - x) * 2
            copy_w  = (x1 - x0) * 2
            self.mv[dst_off: dst_off + copy_w] = src_mv[src_off: src_off + copy_w]

    # ── 整行复制（滚屏用）────────────────────────────────────
    def scroll_up(self, rows_px):
        """
        整体上移 rows_px 行像素，底部空出区域填黑
        直接操作 bytearray，无 Python 循环
        """
        stride  = self.width * 2
        move_h  = self.height - rows_px
        if move_h <= 0:
            self.fill(COLOR_BLACK)
            return
        # 向上复制
        copy_len = move_h * stride
        self.mv[0: copy_len] = self.mv[rows_px * stride: rows_px * stride + copy_len]
        # 底部清黑
        self.mv[copy_len: self.height * stride] = b'\x00' * (rows_px * stride)

    # ── 从文件读取 RGB565 图片到画布 ─────────────────────────
    def blit_from_file(self, filepath, x, y, w, h):
        """
        从 RGB565 裸数据文件流式读入画布，节省内存
        """
        row_bytes = w * 2
        x0 = max(x, 0);  x1 = min(x + w, self.width)
        y0 = max(y, 0);  y1 = min(y + h, self.height)
        stride = self.width * 2

        with open(filepath, 'rb') as f:
            for yi in range(y, y + h):
                row = f.read(row_bytes)
                if not row:
                    break
                if yi < y0 or yi >= y1:
                    continue
                dst_off = yi * stride + x0 * 2
                src_off = (x0 - x) * 2
                copy_w  = (x1 - x0) * 2
                self.mv[dst_off: dst_off + copy_w] = row[src_off: src_off + copy_w]


# ════════════════════════════════════════════════════════════
#  ST7789：硬件驱动，只负责初始化和 SPI 推送
# ════════════════════════════════════════════════════════════
class ST7789:
    """
    ST7789 LCD 驱动
    推荐用法：
        lcd = ST7789(...)
        fb  = lcd.create_framebuffer()   # 创建画布
        fb.fill(COLOR_BLACK)
        fb.fill_rect(10, 10, 100, 50, COLOR_RED)
        lcd.flush(fb)                    # 一次性推送到屏幕

    也可直接调用 lcd.blit_buffer() / lcd.fill() 等（立即写屏，无缓冲）
    """

    def __init__(self, spi_id=1, width=240, height=320,
                 cs_pin=21, dc_pin=40, sck_pin=12,
                 mosi_pin=11, miso_pin=13,
                 baudrate=80_000_000, rotation=0):
        self.width    = width
        self.height   = height
        self.cs  = Pin(cs_pin,  Pin.OUT, value=1)
        self.dc  = Pin(dc_pin,  Pin.OUT, value=1)
        self.spi = SPI(spi_id, baudrate=baudrate, polarity=0, phase=0,
                       bits=8, firstbit=SPI.MSB,
                       sck=Pin(sck_pin), mosi=Pin(mosi_pin), miso=Pin(miso_pin))
        self._init_display()
        self.set_rotation(rotation)

    # ── 底层 SPI ─────────────────────────────────────────────
    def _cmd(self, cmd):
        self.cs.value(0)
        self.dc.value(0)
        self.spi.write(bytes([cmd]))
        self.cs.value(1)

    def _dat(self, data):
        self.cs.value(0)
        self.dc.value(1)
        self.spi.write(data if isinstance(data, (bytes, bytearray)) else bytes(data))
        self.cs.value(1)

    def _cmd_dat(self, cmd, data=None):
        self._cmd(cmd)
        if data is not None:
            self._dat(data)

    # ── 初始化序列 ───────────────────────────────────────────
    def _init_display(self):
        self._cmd(ST7789_SWRESET);                    time.sleep_ms(150)
        self._cmd(ST7789_SLPOUT);                     time.sleep_ms(120)
        self._cmd_dat(0xB2, b'\x0C\x0C\x00\x33\x33')
        self._cmd_dat(0xB7, b'\x35')
        self._cmd_dat(0xBB, b'\x28')
        self._cmd_dat(0xC0, b'\x0C')
        self._cmd_dat(0xC2, b'\x01\xFF')
        self._cmd_dat(0xC3, b'\x10')
        self._cmd_dat(0xC4, b'\x20')
        self._cmd_dat(0xC6, b'\x0F')
        self._cmd_dat(0xD0, b'\xA4\xA1')
        self._cmd_dat(0x3A, b'\x55')
        self._cmd_dat(0xE0, b'\xD0\x00\x02\x07\x0A\x28\x32\x44\x42\x06\x0E\x12\x14\x17')
        self._cmd_dat(0xE1, b'\xD0\x00\x02\x07\x0A\x28\x31\x54\x47\x0E\x1C\x17\x1B\x1E')
        self._cmd(ST7789_INVON)
        self._cmd(ST7789_NORON);                      time.sleep_ms(10)
        self._cmd(ST7789_DISPON);                     time.sleep_ms(120)

    # ── 方向设置 ─────────────────────────────────────────────
    def set_rotation(self, rotation):
        self.rotation = rotation % 4
        madctl = {
            0: MADCTL_MX | MADCTL_MY | MADCTL_BGR,
            1: MADCTL_MY | MADCTL_MV | MADCTL_BGR,
            2: MADCTL_BGR,
            3: MADCTL_MX | MADCTL_MV | MADCTL_BGR,
        }[self.rotation]
        if self.rotation in (1, 3):
            self.width, self.height = 320, 240
        else:
            self.width, self.height = 240, 320
        self._cmd_dat(ST7789_MADCTL, bytes([madctl]))

    # ── 创建与屏幕同尺寸的 FrameBuffer ──────────────────────
    def create_framebuffer(self):
        """返回与当前屏幕分辨率匹配的 ScreenBuffer 对象"""
        return ScreenBuffer(self.width, self.height)

    # ── 设置写入窗口（CS保持低电平，由调用方控制）──────────
    def _set_window_raw(self, x0, y0, x1, y1):
        self.dc.value(0); self.spi.write(bytes([ST7789_CASET]))
        self.dc.value(1); self.spi.write(struct.pack(">HH", x0, x1))
        self.dc.value(0); self.spi.write(bytes([ST7789_RASET]))
        self.dc.value(1); self.spi.write(struct.pack(">HH", y0, y1))
        self.dc.value(0); self.spi.write(bytes([ST7789_RAMWR]))
        self.dc.value(1)

    # ── ★ 核心：将 ScreenBuffer 整屏一次推送 ────────────────
    def flush(self, fb, x=0, y=0, w=None, h=None):
        """
        将 ScreenBuffer 的内容推送到屏幕
        fb   : ScreenBuffer 对象
        x,y  : 屏幕目标起点（默认 0,0）
        w,h  : 推送区域（默认整屏）
        整个推送期间 CS 保持低电平，最大化 SPI 吞吐
        """
        if w is None: w = fb.width
        if h is None: h = fb.height

        x1 = min(x + w - 1, self.width  - 1)
        y1 = min(y + h - 1, self.height - 1)

        self.cs.value(0)
        self._set_window_raw(x, y, x1, y1)

        if w == fb.width:
            # 整屏推送：一次性发送全部数据，最快
            total = fb.width * h * 2
            mv    = fb.mv
            CHUNK = 65536
            for i in range(0, total, CHUNK):
                self.spi.write(mv[i: i + CHUNK])
        else:
            # 局部区域推送：按行发送
            stride = fb.width * 2
            for yi in range(y, y + h):
                off = yi * stride + x * 2
                self.spi.write(fb.mv[off: off + w * 2])

        self.cs.value(1)

    # ── 局部刷新：只推送脏矩形（减少 SPI 数据量）────────────
    def flush_rect(self, fb, x, y, w, h):
        """只刷新 fb 中 (x,y,w,h) 区域到屏幕对应位置"""
        self.flush(fb, x, y, w, h)

    # ── 兼容旧接口：直接写屏（不经过 FrameBuffer）────────────
    def blit_buffer(self, buf, x, y, w, h):
        """向下兼容：直接把 RGB565 数据写入屏幕（立即生效）"""
        x1 = min(x + w - 1, self.width  - 1)
        y1 = min(y + h - 1, self.height - 1)
        self.cs.value(0)
        self._set_window_raw(x, y, x1, y1)
        total = w * h * 2
        mv    = memoryview(buf)
        CHUNK = 65536
        for i in range(0, total, CHUNK):
            self.spi.write(mv[i: i + CHUNK])
        self.cs.value(1)

    def fill(self, color):
        self.fill_rect(0, 0, self.width, self.height, color)

    def fill_rect(self, x, y, w, h, color):
        w = min(w, self.width  - x)
        h = min(h, self.height - y)
        self._set_window(x, y, x + w - 1, y + h - 1)
        hi, lo = (color >> 8) & 0xFF, color & 0xFF
        row = bytes([hi, lo] * w)
        self.cs.value(0)
        self.dc.value(1)
        for _ in range(h):
            self.spi.write(row)
        self.cs.value(1)

    def _set_window(self, x0, y0, x1, y1):
        self._cmd(ST7789_CASET); self._dat(struct.pack(">HH", x0, x1))
        self._cmd(ST7789_RASET); self._dat(struct.pack(">HH", y0, y1))
        self._cmd(ST7789_RAMWR)

    def pixel(self, x, y, color):
        if 0 <= x < self.width and 0 <= y < self.height:
            self._set_window(x, y, x, y)
            self._dat(struct.pack(">H", color))

    def hline(self, x, y, w, color): self.fill_rect(x, y, w, 1, color)
    def vline(self, x, y, h, color): self.fill_rect(x, y, 1, h, color)

    def rect(self, x, y, w, h, color):
        self.hline(x,       y,       w, color)
        self.hline(x,       y+h-1,   w, color)
        self.vline(x,       y,       h, color)
        self.vline(x+w-1,   y,       h, color)

    # ── 图片显示（经 FrameBuffer）────────────────────────────
    def show_image(self, fb, x, y, w, h, image_data):
        """把 RGB565 图片数据写入 fb，再 flush 到屏幕"""
        fb.blit(image_data, x, y, w, h)
        self.flush_rect(fb, x, y, w, h)

    def show_image_from_file(self, fb, x, y, w, h, filepath):
        """从 RGB565 裸数据文件读取图片，写入 fb，再 flush"""
        fb.blit_from_file(filepath, x, y, w, h)
        self.flush_rect(fb, x, y, w, h)