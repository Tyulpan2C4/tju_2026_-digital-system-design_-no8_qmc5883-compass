from machine import Pin, SPI, I2C, SoftI2C
import math
import time
import sys
import uselect
import atk_xl9555 as io_ex
from ST7789_driver import ST7789, COLOR_BLACK, COLOR_WHITE

# =========================================================================
# 1. 字库与颜色固定配置
# =========================================================================
FONT_FILE  = "/font24.bin"  # 外部 SPI Flash 中的 24点阵汉字字库路径
FONT_SIZE  = 24             # 字体大小（24x24 像素）
ROW_BYTES  = 3              # 每行占用的字节数 (24位 / 8位 = 3字节)

def rgb(r, g, b):
    """ 将标准的 RGB888 颜色分量转换为 LCD 硬件支持的 RGB565 (16位) 格式 """
    return ((r >> 3) << 11) | ((g >> 2) << 5) | ((b >> 3) << 0)

# 定义高频使用的屏幕色彩
COLOR_RED    = rgb(255, 0,   0)
COLOR_GREEN  = rgb(0,   255, 0)
COLOR_BLUE   = rgb(0,   0,   255)
COLOR_YELLOW = rgb(255, 255, 0)

# =========================================================================
# 2. 字库解析类 (FontLib)
# =========================================================================
class FontLib:
    """ 专门用于从二进制字库文件中，通过二分法快速检索并提取汉字点阵数据的类 """
    def __init__(self, path):
        self.path    = path
        self.f       = None
        self.n_chars = 0
        self.cache   = {}   # 字符点阵缓存，避免频繁读写 Flash
        self._open()
        
    def _open(self):
        """ 建立文件流，解析字库头部元数据（Magic Word、字符总数、点阵长宽等） """
        import struct
        try:
            self.f = open(self.path, 'rb')
        except:
            raise Exception("font24.bin 不存在！")
        
        hdr = self.f.read(16)
        # 解析标准字库头结构 (>4sBBHBB: 大端序、4字节标识、2字节字节数、1字节数量等)
        magic, fsize, bpb, n, rbytes, fheight = struct.unpack(">4sBBHBB", hdr[:10])
        self.n_chars    = n
        self.index_base = 16            # 索引区起始偏移
        self.data_base  = 16 + n * 4    # 数据区起始偏移 (每个汉字索引占4字节)
        self.glyph_size = ROW_BYTES * FONT_SIZE # 单个汉字点阵占用的总字节数
        
    def _bisect(self, cp):
        """ 使用二分查找法（Binary Search）在字库索引区快速匹配 Unicode 码点 """
        lo, hi = 0, self.n_chars - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            self.f.seek(self.index_base + mid * 4)
            raw = self.f.read(3) # 读取 3 字节的 Unicode 码点
            mid_cp = (raw[0] << 16) | (raw[1] << 8) | raw[2]
            if mid_cp == cp:
                return mid       # 命中，返回其内部序列号
            elif mid_cp < cp:
                lo = mid + 1
            else:
                hi = mid - 1
        return -1                # 未找到该字
        
    def get_glyph(self, ch):
        """ 根据输入的汉字字符，获取对应的二进制点阵像素数组 """
        cp = ord(ch)
        if cp in self.cache:     # 优先从内存缓存中提取
            return self.cache[cp]
        idx = self._bisect(cp)
        if idx < 0:
            return None          # 检索失败
        
        # 定位并读取实际点阵数据
        self.f.seek(self.data_base + idx * self.glyph_size)
        glyph = bytearray(self.f.read(self.glyph_size))
        
        if len(self.cache) >= 128:
            self.cache.clear()   # 缓存防溢出机制
        self.cache[cp] = glyph
        return glyph
        
    def close(self):
        if self.f:
            self.f.close()

# =========================================================================
# 3. 2D 图形与汉字绘制核心
# =========================================================================
def fb_draw_cn(fb, font, ch, x, y, fg=COLOR_WHITE, bg=COLOR_BLACK):
    """ 在 FrameBuffer 上逐像素解压并绘制单个汉字 """
    glyph = font.get_glyph(ch)
    if glyph is None:
        fb.fill_rect(x, y, FONT_SIZE, FONT_SIZE, bg) # 找不到则画空方块
        return
    for row in range(FONT_SIZE):
        base = row * ROW_BYTES
        for col in range(FONT_SIZE):
            byte_idx = base + col // 8
            bit_pos  = 7 - (col % 8)
            # 通过位移检查该像素点是 1 (前景) 还是 0 (背景)
            if (glyph[byte_idx] >> bit_pos) & 1:
                fb.pixel(x + col, y + row, fg)

def fb_circle(fb, x0, y0, r, color):
    """ 使用中点画圆算法（Bresenham 算法）高效绘制罗盘外圈 """
    x = r; y = 0
    dx = 1 - (r << 1); dy = 0; err = 0
    while x >= y:
        # 八对称性原理绘制圆周像素
        fb.pixel(x0 + x, y0 + y, color); fb.pixel(x0 + y, y0 + x, color)
        fb.pixel(x0 - y, y0 + x, color); fb.pixel(x0 - x, y0 + y, color)
        fb.pixel(x0 - x, y0 - y, color); fb.pixel(x0 - y, y0 - x, color)
        fb.pixel(x0 + y, y0 - x, color); fb.pixel(x0 + x, y0 - y, color)
        y += 1; err += dy; dy += 2
        if (err << 1) + dx > 0:
            x -= 1; err += dx; dx += 2

def draw_line(fb, x1, y1, x2, y2, color):
    """ 使用 Bresenham 直线算法绘制罗盘指针 """
    dx = abs(x2 - x1); sx = 1 if x1 < x2 else -1
    dy = -abs(y2 - y1); sy = 1 if y1 < y2 else -1
    err = dx + dy
    while True:
        fb.pixel(x1, y1, color)
        if x1 == x2 and y1 == y2: break
        e2 = err * 2
        if e2 >= dy: err += dy; x1 += sx
        if e2 <= dx: err += dx; y1 += sy

def draw_pointer(fb, cx, cy, length, angle, color):
    """ 根据给定角度，计算出指针终点坐标并绘制（0度指向正北，顺时针增加） """
    rad = math.radians(angle)
    ex = cx + length * math.sin(rad)
    ey = cy - length * math.cos(rad)
    draw_line(fb, cx, cy, int(ex), int(ey), color)

def draw_dir_text(fb, font, cx, cy, r):
    """ 在罗盘正北、正东、正南、正西四个方向渲染汉字标签 """
    text_offset = r + 8
    fb_draw_cn(fb, font, "北", cx - 12, cy - text_offset - 25, COLOR_RED)
    fb_draw_cn(fb, font, "东", cx + text_offset, cy - 12, COLOR_BLUE)
    fb_draw_cn(fb, font, "南", cx - 12, cy + text_offset, COLOR_BLUE)
    fb_draw_cn(fb, font, "西", cx - text_offset - 22, cy - 12, COLOR_BLUE)

def draw_static_bg(fb, font, cx, cy, circle_r):
    """ 初始化罗盘静态背景（刻度圆圈、文字中心十字原点） """
    fb.fill(COLOR_BLACK)
    fb_circle(fb, cx, cy, circle_r, COLOR_BLUE)
    if font:
        draw_dir_text(fb, font, cx, cy, circle_r)
    fb.fill_rect(cx-2, cy-2, 5, 5, COLOR_YELLOW) # 中心靶心点
    fb.fill_rect(cx-1, cy-1, 3, 3, COLOR_GREEN)

# =========================================================================
# 4. 传感器内置硬件驱动 (QMC5883L & MPU6050)
# =========================================================================
class QMC5883L:
    """ 三轴地磁计（电子罗盘）芯片驱动 """
    def __init__(self, i2c, addr=0x0D):
        self.i2c = i2c
        self.addr = addr
        self.init()

    def _write(self, reg, val):
        self.i2c.writeto_mem(self.addr, reg, bytes([val]))

    def init(self):
        # 配置控制寄存器1 (0x09): OSR=512(超采样比), 量程=8G, 速率=200Hz, Mode=连续测量
        self._write(0x09, 0x0D) 
        time.sleep_ms(50)
        self._write(0x08, 0x00) # 周期时钟寄存器配置
        time.sleep_ms(20)

    def read_raw(self):
        """ 读取地磁计 16 位原始三轴 ADC 数据，并转化为带符号整型 """
        buf = self.i2c.readfrom_mem(self.addr, 0x00, 6)
        x = buf[1] << 8 | buf[0]
        y = buf[3] << 8 | buf[2]
        z = buf[5] << 8 | buf[4]
        # 转换 2 的补码为负数
        if x >= 32768: x -= 65536
        if y >= 32768: y -= 65536
        if z >= 32768: z -= 65536
        return x, y, z

class MPU6050:
    """ 六轴惯性传感器 (IMU) 驱动，主要提取重力加速度和 Z 轴旋转角速度 """
    def __init__(self, i2c, addr=0x68):
        self.i2c = i2c
        self.addr = addr
        self.gz_offset = 0.0 # 陀螺仪静态零点偏置
        self.init()

    def _write(self, reg, val):
        self.i2c.writeto_mem(self.addr, reg, bytes([val]))

    def init(self):
        self._write(0x6B, 0x00)  # 唤醒 MPU6050（解除睡眠模式）
        time.sleep_ms(50)
        self._write(0x1A, 0x04)  # 配置低通滤波器 DLPF，带宽约 20Hz，强效滤除机械高频抖动
        self._write(0x1B, 0x08)  # 陀螺仪量程配置: ±500 deg/s
        self._write(0x1C, 0x00)  # 加速度计量程配置: ±2g
        time.sleep_ms(20)

    def calibrate(self, samples=100):
        """ 静止状态下自动采样，计算陀螺仪 Z 轴零点漂移误差 """
        print("[MPU6050] 正在精密校准陀螺仪Z轴偏置，请完全静止设备...")
        total = 0
        for _ in range(samples):
            try:
                buf = self.i2c.readfrom_mem(self.addr, 0x47, 2)
                gz = buf[0] << 8 | buf[1]
                if gz >= 32768: gz -= 65536
                total += gz
            except:
                pass
            time.sleep_ms(6)
        self.gz_offset = total / samples # 得到平均静态误差
        print(f"[MPU6050] 校准完毕，Z轴偏置: {self.gz_offset:.2f}")

    def read_filtered(self):
        """ 读取转换后的物理单位数据（加速度单位为 g，角速度单位为 dps） """
        try:
            # 读 3 轴加速度
            buf_acc = self.i2c.readfrom_mem(self.addr, 0x3B, 6)
            ax = buf_acc[0] << 8 | buf_acc[1]
            ay = buf_acc[2] << 8 | buf_acc[3]
            az = buf_acc[4] << 8 | buf_acc[5]
            if ax >= 32768: ax -= 65536
            if ay >= 32768: ay -= 65536
            if az >= 32768: az -= 65536

            # 仅读陀螺仪 Z 轴（用于航向角融合）
            buf_gyro = self.i2c.readfrom_mem(self.addr, 0x47, 2)
            gz = buf_gyro[0] << 8 | buf_gyro[1]
            if gz >= 32768: gz -= 65536

            # 换算为标准物理量 (根据量程对应的灵敏度 LSB)
            ax_g = ax / 16384.0
            ay_g = ay / 16384.0
            az_g = az / 16384.0
            gz_dps = (gz - self.gz_offset) / 65.5 # 扣除零漂并除以 500deg/s 对应的灵敏度

            return ax_g, ay_g, az_g, gz_dps
        except:
            return 0.0, 0.0, 1.0, 0.0

# =========================================================================
# 5. UI 与菜单系统状态全局变量
# =========================================================================
SCREEN_W = 240
SCREEN_H = 320
CX = SCREEN_W // 2
CY = SCREEN_H // 2
CIRCLE_R = 90
POINTER_LEN = 80
lcd = None
fb = None
font = None
screen_angle = 0  

I2C_SDA        = 47
I2C_SCL        = 48

# 静态多级菜单映射字典
MENUS = {
    "main": [
        ("电子罗盘",    "menu",   "compass_menu"),
    ],
    "compass_menu": [
        ("实时罗盘显示",   "action", "show_compass"),
        ("3D立体八字校准", "action", "do_3d_calib"),
        ("返回上级",       "back",   None),
    ],
}

MENU_TITLES = {
    "main":            "主菜单",
    "compass_menu":    "罗盘功能",
}

# 菜单有限状态机 (FSM) 状态定义
STATE_MAIN    = 0
STATE_SUB     = 1
STATE_DISPLAY = 2

state             = STATE_MAIN
current_menu_id   = "main"
current_index     = 0
menu_stack        = []
display_type      = None
menu_dirty        = True # 菜单界面刷新标志位

# =========================================================================
# 6. 地理学物理常量与 3D 磁场校准参数
# =========================================================================
# 天津地区2026磁偏角: 西偏 6°50' -> 转化为十进制数值约为 -6.833 度 (东偏为正，西偏为负)
TIANJIN_DECLINATION = -6.833

mag_calibrated = False             # 磁力计是否已通过八字校准
hard_iron = [0.0, 0.0, 0.0]        # 3D 硬磁偏置（球心偏移矫正）
soft_iron = [1.0, 1.0, 1.0]        # 3D 软铁畸变（椭球形变缩放矫正系数）

# =========================================================================
# 7. 高级级联 PI 反馈互补滤波器全局状态
# =========================================================================
fusion_angle   = 0.0               # 最终融合后的航向角
first_read     = True              # 首次读取标志（用于快速初始化对齐值）
gyro_error_int = 0.0               # 互补滤波中的误差积分器（用于动态消除陀螺仪残留零漂）
last_update_ms = 0                 # 时间戳，计算积分步长 dt

# =========================================================================
# 8. 硬件初始化与底层异常恢复机制
# =========================================================================
def i2c_recover(scl_pin_no, sda_pin_no):
    """ 防止 I2C 总线死锁（通过手工模拟 9 个主控时钟脉冲，释放从机意外拉低的 SDA） """
    try:
        scl = Pin(scl_pin_no, Pin.OPEN_DRAIN, Pin.PULL_UP)
        sda = Pin(sda_pin_no, Pin.OPEN_DRAIN, Pin.PULL_UP)
        for _ in range(9):
            scl.value(0); time.sleep_us(5); scl.value(1); time.sleep_us(5)
        sda.value(0); time.sleep_us(5); scl.value(1); time.sleep_us(5); sda.value(1); time.sleep_us(5)
    except:
        pass

def lcd_init_screen():
    """ 驱动引脚与 LCD FrameBuffer 缓存初始化 """
    global lcd, fb, font
    i2c0 = I2C(0, scl=Pin(42), sda=Pin(41), freq=400000)
    xl9555 = io_ex.init(i2c0)
    xl9555.write_bit(io_ex.SLCD_RST, 0); time.sleep_ms(100) # 硬件复位 LCD
    xl9555.write_bit(io_ex.SLCD_RST, 1); time.sleep_ms(100)

    lcd = ST7789(spi_id=1, width=240, height=320, cs_pin=21, dc_pin=40, sck_pin=12, mosi_pin=11, miso_pin=13, baudrate=80_000_000, rotation=0)
    fb = lcd.create_framebuffer()
    xl9555.write_bit(io_ex.SLCD_PWR, 1); time.sleep_ms(100) # 开启屏幕背光供电

    try:
        font = FontLib(FONT_FILE)
    except:
        pass
    draw_static_bg(fb, font, CX, CY, CIRCLE_R)
    draw_pointer(fb, CX, CY, POINTER_LEN, screen_angle, COLOR_RED)
    lcd.flush(fb)

# 执行硬件引导
lcd_init_screen()
i2c = SoftI2C(sda=Pin(I2C_SDA), scl=Pin(I2C_SCL), freq=100000)
all_devices = i2c.scan()
print("检测到I2C设备:", ["0x{:02X}".format(d) for d in all_devices])

# 地磁传感器地址自动适配寻址
mag = None
if 0x0D in all_devices:
    i2c_recover(I2C_SCL, I2C_SDA); time.sleep_ms(50)
    mag = QMC5883L(i2c, addr=0x0D)
    print("地磁芯片就绪: QMC5883L")
elif 0x1E in all_devices:
    i2c_recover(I2C_SCL, I2C_SDA); time.sleep_ms(50)
    mag = QMC5883L(i2c, addr=0x1E)
    print("地磁芯片就绪: HMC5883L")

mpu = None
if 0x68 in all_devices:
    mpu = MPU6050(i2c, addr=0x68)
    mpu.calibrate(100) # 上电自动静态校准
    print("惯性组件就绪: MPU6050")
else:
    print("警告: 总线上未找到 MPU6050 模块")

# =========================================================================
# 9. 三维立体八字校准算法 (椭球体中心、拉伸拟合)
# =========================================================================
def three_dimension_calibration():
    """ 
    引导用户空中舞动设备，收集各轴极值。
    将受周边金属干扰形变为椭球的磁场空间分布，重新矫正拟合为标准的 0 点中心正球体。
    """
    global hard_iron, soft_iron, mag_calibrated
    if mag is None: 
        print("错误: 磁力计未在线")
        return
        
    print("\n" + "="*50)
    print("进入【3D空中立体八字校准】模式")
    print("请在开始后 25 秒内，在空中反复翻转并以“8”字形轨迹旋转设备！")
    print("="*50)
    print("输入1开始采集，输入0取消")
    
    while True:
        cmd = input_console_choose()
        if cmd == 1: break
        elif cmd == 0: return

    print("[采集启动] 请开始挥舞设备...")
    start_ms = time.ticks_ms()
    
    # 动态极值搜集初始化
    min_x, max_x = 32767, -32768
    min_y, max_y = 32767, -32768
    min_z, max_z = 32767, -32768
    last_print = 0
    count = 0
    
    while time.ticks_diff(time.ticks_ms(), start_ms) < 25000: # 采样持续 25 秒
        try:
            x, y, z = mag.read_raw()
            if not (x == 0 and y == 0 and z == 0):
                if x < min_x: min_x = x
                if x > max_x: max_x = x
                if y < min_y: min_y = y
                if y > max_y: max_y = y
                if z < min_z: min_z = z
                if z > max_z: max_z = z
                count += 1
        except:
            pass
            
        now = time.ticks_ms()
        if now - last_print > 1000:
            print(f"剩余时间: {25 - (now - start_ms)//1000}s | 已采集数据集点数: {count}")
            last_print = now
        time.sleep_ms(20)

    # 有效性判据检验
    if count < 150 or (max_x - min_x) < 100 or (max_y - min_y) < 100:
        print("校准失败：有效动态范围不足，数据过于集中。")
        return

    # 1. 消除硬磁偏置 (Hard-Iron Bias): 计算几何中心偏移量
    hard_iron[0] = (max_x + min_x) / 2.0
    hard_iron[1] = (max_y + min_y) / 2.0
    hard_iron[2] = (max_z + min_z) / 2.0

    # 2. 消除软铁畸变 (Soft-Iron Scaling): 计算各轴的平均展弦半径
    r_x = (max_x - min_x) / 2.0
    r_y = (max_y - min_y) / 2.0
    r_z = (max_z - min_z) / 2.0
    avg_radius = (r_x + r_y + r_z) / 3.0

    # 3. 得到缩放比系数阵
    soft_iron[0] = avg_radius / r_x if r_x > 0 else 1.0
    soft_iron[1] = avg_radius / r_y if r_y > 0 else 1.0
    soft_iron[2] = avg_radius / r_z if r_z > 0 else 1.0

    mag_calibrated = True
    print("\n[校准大成功] 3D硬磁与软铁矩阵系数已更新:")
    print(f"  硬磁偏置 HardIron XYZ: [{hard_iron[0]:.1f}, {hard_iron[1]:.1f}, {hard_iron[2]:.1f}]")
    print(f"  软铁缩放 SoftIron XYZ: [{soft_iron[0]:.3f}, {soft_iron[1]:.3f}, {soft_iron[2]:.3f}]")

# =========================================================================
# 10. 全姿态三维倾角补偿解算 (核心数学投影)
# =========================================================================
def calculate_true_heading():
    """
    通过 MPU6050 计算当前的俯仰(Pitch)与横滚(Roll)，
    利用旋转矩阵公式，将处于倾斜姿态下的三维地磁向量 (xm, ym, zm) 重新映射回绝对地理水平面 (xh, yh)，
    从而实现倾斜手持罗盘时，方向读数依然保持绝对精准不变。
    """
    if mag is None: 
        return 0.0, 0.0
        
    try:
        # 获取磁力计原始轴向值并应用校准矩阵
        xm, ym, zm = mag.read_raw()
        if mag_calibrated:
            xm = (xm - hard_iron[0]) * soft_iron[0]
            ym = (ym - hard_iron[1]) * soft_iron[1]
            zm = (zm - hard_iron[2]) * soft_iron[2]

        gz_dps = 0.0
        if mpu is not None:
            # 提取姿态加速度量
            ax, ay, az, gz_dps = mpu.read_filtered()
            # 根据重力向量分量解算俯仰角与横滚角
            pitch = math.atan2(-ax, math.sqrt(ay * ay + az * az))
            roll  = math.atan2(ay, math.sqrt(ax * ax + az * az))
            
            cos_p, sin_p = math.cos(pitch), math.sin(pitch)
            cos_r, sin_r = math.cos(roll), math.sin(roll)
            
            # 倾角补偿公式：将三维向量重投影到二维水平地理面
            xh = xm * cos_p + zm * sin_p
            yh = xm * sin_r * sin_p + ym * cos_r - zm * sin_r * cos_p
        else:
            xh, yh = xm, ym # 缺省则降级为普通二维电子罗盘

        # 利用反正切公式计算地磁航向角（弧度转角度）
        heading_rad = math.atan2(yh, xh)
        heading_deg = heading_rad * (180.0 / math.pi)
        if heading_deg < 0: 
            heading_deg += 360.0
            
        # 融入地理常量：加入地理磁偏角修正，将“磁北”转换为真正的“地理真北”
        true_heading = (heading_deg + TIANJIN_DECLINATION) % 360.0
        return true_heading, gz_dps
    except:
        return 0.0, 0.0

# =========================================================================
# 11. 控制台交互及系统有限状态机处理
# =========================================================================
def check_keyboard_input():
    """ 异步非阻塞式检查控制台 UART 是否有字符输入输入 """
    if sys.stdin in select_stdin_compatible():
        try: return int(sys.stdin.readline().strip())
        except: pass
    return None

def select_stdin_compatible():
    spoll = uselect.poll()
    spoll.register(sys.stdin, uselect.POLLIN)
    return [obj[0] for obj in spoll.poll(0)]

def input_console_choose():
    """ 阻塞式等待控制台菜单输入合规的数字 """
    while True:
        try: return int(input("\n请输入选项数字: "))
        except: print("请输入纯数字")

def handle_console_input(num):
    """ 多级菜单切换控制与跳转逻辑核心 """
    global state, current_menu_id, current_index, display_type, menu_stack, menu_dirty
    if num is None: return
    if state == STATE_DISPLAY: # 如果处于显示画面模式，按0退出返回上级菜单
        if num == 0:
            display_type = None; state = STATE_SUB; print("\n==== 返回菜单 ===="); menu_dirty = True
        return
    menu_list = MENUS[current_menu_id]
    if num == 0:               # 菜单模式下按0回退至上一级页面
        if menu_stack: current_menu_id, current_index = menu_stack.pop(); state = STATE_MAIN; menu_dirty = True
        return
    sel_idx = num - 1
    if sel_idx < 0 or sel_idx >= len(menu_list): return
    current_index = sel_idx
    item = menu_list[current_index]
    
    if item[1] == "menu":     # 进入更深一级子菜单
        menu_stack.append((current_menu_id, current_index)); current_menu_id = item[2]; current_index = 0; state = STATE_SUB; menu_dirty = True
    elif item[1] == "back":    # 显式定义的返回项
        if menu_stack: current_menu_id, current_index = menu_stack.pop(); state = STATE_MAIN; menu_dirty = True
    elif item[1] == "action":  # 执行触发指令
        action = item[2]
        if action.startswith("show_"): display_type = action; state = STATE_DISPLAY; menu_dirty = True
        else: do_action(action); menu_dirty = True

def do_action(action):
    """ 执行特定功能的分发器 """
    if action == "do_3d_calib":
        three_dimension_calibration()

def print_menu():
    """ 打印格式化终端中文交互菜单 """
    print("\n" + "=" * 40)
    print(f"【{MENU_TITLES.get(current_menu_id, '菜单')}】")
    for idx, item in enumerate(MENUS[current_menu_id]): print(f"  {idx+1}. {item[0]}")
    print("=" * 40 + "\n提示：输入数字选择，输入0返回上级")

# =========================================================================
# 12. 系统主循环与经典动态级联 PI 互补滤波算法
# =========================================================================
def main():
    global fusion_angle, first_read, menu_dirty, state, display_type, screen_angle, last_update_ms, gyro_error_int
    last_update_ms = time.ticks_ms()
    
    # 互补滤波比例/积分调节因子（Kp控制磁场纠正逼近速度，Ki动态抑制和推演陀螺仪温漂）
    Kp = 1.85
    Ki = 0.06
    
    while True:
        if state == STATE_DISPLAY:
            try:
                if display_type == "show_compass":
                    # 1. 取得绝对倾角补偿地理真航向及高灵敏度陀螺仪瞬时角速度
                    mag_heading, gz_dps = calculate_true_heading()
                    
                    # 计算精确的动态环路离散步进时间步长 dt (时间差)
                    now = time.ticks_ms()
                    dt = time.ticks_diff(now, last_update_ms) / 1000.0
                    last_update_ms = now
                    if dt <= 0 or dt > 0.2: dt = 0.03 # 限制非正常耗时导致的离散积分发散
                    
                    if first_read:
                        fusion_angle = mag_heading  # 首读瞬间直接无条件对齐
                        first_read = False
                    else:
                        # 2. 环形闭环零点过零差值保护 (避免在 0 度与 359 度交界处发生指针大范围甩头跳跃)
                        error = mag_heading - fusion_angle
                        if error > 180.0:  error -= 360.0
                        if error < -180.0: error += 360.0
                        
                        # 3. PI闭环解算环节
                        # 动态积分项：累加长期静态误差，该机制能将陀螺仪的微小硬件偏置彻底吞噬擦除
                        gyro_error_int += error * Ki * dt
                        # 融合：短期信赖高频快速相应的陀螺仪单步积分，长期利用Kp比例系数强力向高精度地磁绝对方位逼近拉回
                        corrected_rate = gz_dps + gyro_error_int + Kp * error
                        fusion_angle += corrected_rate * dt
                        
                        # 4. 角度限幅归一化
                        fusion_angle = (fusion_angle + 360.0) % 360.0
                        
                    # 计算并翻译八个地理大方位
                    dirs = ["正北", "东北", "东 ", "东南", "正南", "西南", "西 ", "西北"]
                    idx = int((fusion_angle + 22.5) % 360 / 45)
                    
                    print(f"地理真航向={fusion_angle:>5.1f}° | 方位={dirs[idx]} | 陀螺仪Z轴={gz_dps :>+6.2f}°/s")
                    
                    # 5. 屏幕动态刷写（经典的“先用黑色擦除旧指针，再用红色重绘新指针”低功耗防闪烁逻辑）
                    if fb is not None and lcd is not None:
                        draw_pointer(fb, CX, CY, POINTER_LEN, screen_angle, COLOR_BLACK) # 擦除旧痕迹
                        screen_angle = fusion_angle
                        draw_pointer(fb, CX, CY, POINTER_LEN, screen_angle, COLOR_RED)   # 渲染新方向
                        lcd.flush(fb)                                                    # 送显
                        
            except Exception as e:
                print("[内核错误]", e)
            
            # 检测有无用户终止命令
            cmd = check_keyboard_input()
            if cmd is not None: handle_console_input(cmd)
            time.sleep_ms(30) # 保持约 33Hz 刷新节奏，保证陀螺仪时基dt平滑稳定
        else:
            # 菜单树运行分支
            if menu_dirty: 
                print_menu()
                menu_dirty = False
            cmd = input_console_choose()
            handle_console_input(cmd)
            time.sleep_ms(10)

if __name__ == "__main__":
    main()