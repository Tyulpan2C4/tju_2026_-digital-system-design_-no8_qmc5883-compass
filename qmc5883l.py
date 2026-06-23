from machine import I2C
import math

class QMC5883L:
    def __init__(self, i2c, addr=0x0D):
        self.i2c = i2c
        self.addr = addr
        # 复位+配置寄存器
        self._write_reg(0x09, 0x01)
        time.sleep_ms(50)
        # 输出速率 100Hz, 增益 2G, 连续测量模式
        self._write_reg(0x08, 0x15)
        time.sleep_ms(20)

    def _write_reg(self, reg, val):
        self.i2c.writeto_mem(self.addr, reg, bytes([val]))

    def read_raw(self):
        # 读取6字节 X L X H Y L Y H Z L Z H
        data = self.i2c.readfrom_mem(self.addr, 0x00, 6)
        x = (data[1] << 8 | data[0])
        y = (data[3] << 8 | data[2])
        z = (data[5] << 8 | data[4])
        # 有符号转换
        if x >= 0x8000:
            x -= 0x10000
        if y >= 0x8000:
            y -= 0x10000
        if z >= 0x8000:
            z -= 0x10000
        return x, y, z

    def init(self):
        # 异常后重新初始化
        self._write_reg(0x09, 0x01)
        time.sleep_ms(50)
        self._write_reg(0x08, 0x15)
        time.sleep_ms(20)