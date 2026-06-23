from machine import Pin, I2C
import time

# --- 配置引脚 ---
SCL_PIN = 48
SDA_PIN = 47
MPU6050_ADDR = 0x68

print("--- GY-87 磁力计型号鉴别 ---")

# 1. 初始化 I2C
i2c = I2C(0, scl=Pin(SCL_PIN), sda=Pin(SDA_PIN), freq=100000)

# 2. 启用 MPU6050 Bypass 模式 (必须!)
print("启用 MPU6050 Bypass 模式...")
try:
    i2c.writeto_mem(MPU6050_ADDR, 0x6B, b'\x00')  # 唤醒 MPU6050
    time.sleep_ms(10)
    i2c.writeto_mem(MPU6050_ADDR, 0x37, b'\x02')  # 配置 Bypass
    time.sleep_ms(50)
    print("Bypass 模式已启用.")
except Exception as e:
    print(f"启用 Bypass 模式失败: {e}")

# 3. 扫描 I2C 总线
print("\n扫描 I2C 设备...")
devices = i2c.scan()
print(f"找到设备: {[hex(addr) for addr in devices]}")

mag_addr = None
for addr in [0x1E, 0x0D]:
    if addr in devices:
        mag_addr = addr
        break

# 4. 尝试读取 HMC5883L 的 ID 寄存器
print("\n--- 测试结果 ---")
if mag_addr:
    print(f"磁力计 I2C 地址: 0x{mag_addr:02X}")
    if mag_addr == 0x0D:
        print(">>> 结论: 检测到 I2C 地址为 0x0D，这是 QMC5883L 的主要特征，可以确定为 QMC5883L 芯片。")
    elif mag_addr == 0x1E:
        print("I2C 地址为 0x1E，两个型号都有可能，继续读取 ID 寄存器...")
        try:
            id_a = i2c.readfrom_mem(0x1E, 0x0A, 1)[0]
            id_b = i2c.readfrom_mem(0x1E, 0x0B, 1)[0]
            id_c = i2c.readfrom_mem(0x1E, 0x0C, 1)[0]
            print(f"ID 寄存器 (A, B, C): {hex(id_a)}, {hex(id_b)}, {hex(id_c)}")
            if id_a == 0x48 and id_b == 0x34 and id_c == 0x33:
                print(">>> 结论: ID 寄存器返回 'H43'，确定为 HMC5883L 芯片。")
            else:
                print(">>> 结论: ID 寄存器并非 'H43'，此为 QMC5883L 芯片。")
        except Exception as e:
            print(f"读取 ID 寄存器失败 ({e})，此为 QMC5883L 芯片。")
else:
    print("未找到磁力计，请检查硬件连接和 Bypass 模式设置。")