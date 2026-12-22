import ctypes
import time
import serial
import serial.tools.list_ports

# ================= НАСТРОЙКИ УПРАВЛЕНИЯ =================
COM_PORT = "COM3"           # Укажите ваш COM-порт (или None для автопоиска)
BAUD_RATE = 115200
LOOP_SLEEP_SEC = 0.015      # ~66 Гц — плавная подача целей без дёргания шагов

DRY_RUN = False             # True = только вывод в консоль без отправки в COM-порт
SHOW_LOG = True
LOG_EVERY_SEC = 0.25

# Калибровка: 769 шагов = 30.20 мм, центр = 15.10 мм (384 шага)
MAX_TRAVEL_MM = 30.20
MIN_SAFE_MM = 0.40
MAX_SAFE_MM = MAX_TRAVEL_MM - 0.40
CENTER_MM = MAX_TRAVEL_MM * 0.50

RELEASE_HOLD_OUTSIDE_RACE = True  # Отключать ток удержания вне заезда (пауза/меню/повтор)
MIN_CMD_DELTA_MM = 0.12           # Сглаживаем мелкий дребезг команд (~3 шага)

GAIN_SCALE = 1.0
WEIGHT_PITCH_RAD = -28.0
WEIGHT_ROLL_RAD  = -28.0
WEIGHT_SURGE_G   = -5.5
WEIGHT_SWAY_G    = -6.5
WEIGHT_HEAVE_G   = 6.5
WEIGHT_SUSP_FR_M = 85.0

SMOOTH_ALPHA = 0.18
BIAS_ALPHA = 0.002
# ========================================================

SHM_PREFIX = "Local\\acevo_pmf_"
FILE_MAP_READ = 0x0004
GAME_STATUS = {0: "выкл", 1: "повтор", 2: "заезд", 3: "пауза"}


class PhysicsData(ctypes.Structure):
    _pack_ = 4
    _fields_ = [
        ("packetId", ctypes.c_int32),
        ("gas", ctypes.c_float),
        ("brake", ctypes.c_float),
        ("fuel", ctypes.c_float),
        ("gear", ctypes.c_int32),
        ("rpms", ctypes.c_int32),
        ("steerAngle", ctypes.c_float),
        ("speedKmh", ctypes.c_float),
        ("velocity", ctypes.c_float * 3),
        ("accG", ctypes.c_float * 3),
        ("wheelSlip", ctypes.c_float * 4),
        ("wheelLoad", ctypes.c_float * 4),
        ("wheelsPressure", ctypes.c_float * 4),
        ("wheelAngularSpeed", ctypes.c_float * 4),
        ("tyreWear", ctypes.c_float * 4),
        ("tyreDirtyLevel", ctypes.c_float * 4),
        ("tyreCoreTemperature", ctypes.c_float * 4),
        ("camberRAD", ctypes.c_float * 4),
        ("suspensionTravel", ctypes.c_float * 4),
        ("drs", ctypes.c_float),
        ("tc", ctypes.c_float),
        ("heading", ctypes.c_float),
        ("pitch", ctypes.c_float),
        ("roll", ctypes.c_float),
    ]


class GraphicsData(ctypes.Structure):
    _pack_ = 4
    _fields_ = [
        ("packetId", ctypes.c_int32),
        ("status", ctypes.c_int32),
    ]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.OpenFileMappingW.restype = ctypes.c_void_p
kernel32.OpenFileMappingW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
kernel32.MapViewOfFile.restype = ctypes.c_void_p
kernel32.MapViewOfFile.argtypes = [
    ctypes.c_void_p,
    ctypes.c_uint32,
    ctypes.c_uint32,
    ctypes.c_uint32,
    ctypes.c_size_t,
]
kernel32.UnmapViewOfFile.restype = ctypes.c_int
kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
kernel32.CloseHandle.restype = ctypes.c_int
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]


def map_shared_memory(name, byte_size):
    handle = kernel32.OpenFileMappingW(FILE_MAP_READ, False, name)
    if not handle:
        return None, None, None
    ptr = kernel32.MapViewOfFile(handle, FILE_MAP_READ, 0, 0, byte_size)
    if not ptr:
        kernel32.CloseHandle(handle)
        return None, None, None
    view = (ctypes.c_char * byte_size).from_address(ptr)
    return view, ptr, handle


def unmap_shared_memory(ptr, handle):
    if ptr:
        kernel32.UnmapViewOfFile(ptr)
    if handle:
        kernel32.CloseHandle(handle)


def autodetect_port():
    for port_info in serial.tools.list_ports.comports():
        desc = (port_info.description or "").lower()
        if any(key in desc for key in ("cp210", "ch340", "usb serial", "uart")):
            return port_info.device
    ports = list(serial.tools.list_ports.comports())
    return ports[0].device if ports else None


def connect_serial(port, baud, retries=10, pause_sec=1.0):
    for attempt in range(1, retries + 1):
        try:
            conn = serial.Serial(port, baud, timeout=0.05)
            conn.dtr = False
            conn.rts = False
            return conn
        except serial.SerialException as exc:
            print(f"[WARN] Попытка {attempt}/{retries} открыть {port}: {exc}")
            if attempt == 1:
                print("[HINT] Закройте Монитор порта Arduino IDE и другие программы с этим COM-портом.")
            time.sleep(pause_sec)
    return None


def wait_for_esp_ready(serial_conn, max_wait_sec=25.0):
    deadline = time.time() + max_wait_sec
    got_ready = False
    while time.time() < deadline:
        while serial_conn.in_waiting:
            line = serial_conn.readline().decode("utf-8", errors="ignore").strip()
            if line:
                print(f"[ESP8266] {line}")
                if "STATE:READY" in line:
                    got_ready = True
        if got_ready:
            break
        time.sleep(0.05)
    if not got_ready:
        print("[WARN] Не дождались STATE:READY за 25 с — проверяем состояние порта.")


def clamp_val(value, low, high):
    return max(low, min(high, value))


def run():
    serial_conn = None
    if not DRY_RUN:
        target_port = COM_PORT or autodetect_port()
        if not target_port:
            print("[ERR] COM-порт не найден.")
            return

        print(f"[INFO] Подключение к {target_port} ({BAUD_RATE} бод)...")
        serial_conn = connect_serial(target_port, BAUD_RATE)
        if serial_conn is None:
            print(f"[ERR] Не удалось занять порт {target_port}.")
            return

        wait_for_esp_ready(serial_conn, max_wait_sec=25.0)
    else:
        print("[INFO] DRY_RUN=True: команды в порт не отправляются.")

    phys_view = phys_ptr = phys_handle = None
    gfx_view = gfx_ptr = gfx_handle = None

    last_packet = None
    last_wait_msg = 0.0
    last_log_msg = 0.0
    last_sent_mm = None
    smooth_mm = CENTER_MM
    bias_mm = 0.0
    susp_zero = None
    sent_idle_outside_race = False

    print("[INFO] Ожидание телеметрии Assetto Corsa EVO...")

    try:
        while True:
            now = time.time()

            if phys_view is None or gfx_view is None:
                phys_view, phys_ptr, phys_handle = map_shared_memory(
                    SHM_PREFIX + "physics", ctypes.sizeof(PhysicsData)
                )
                gfx_view, gfx_ptr, gfx_handle = map_shared_memory(
                    SHM_PREFIX + "graphics", ctypes.sizeof(GraphicsData)
                )
                if phys_view is None or gfx_view is None:
                    unmap_shared_memory(phys_ptr, phys_handle)
                    unmap_shared_memory(gfx_ptr, gfx_handle)
                    phys_view = phys_ptr = phys_handle = None
                    gfx_view = gfx_ptr = gfx_handle = None
                    if now - last_wait_msg >= 2.0:
                        print("[WAIT] Память acevo_pmf_physics / acevo_pmf_graphics недоступна. Зайдите в заезд.")
                        last_wait_msg = now
                    time.sleep(0.5)
                    continue
                print("[OK] Соединение с телеметрией Assetto Corsa EVO установлено.")

            phys = PhysicsData.from_buffer_copy(phys_view)
            gfx = GraphicsData.from_buffer_copy(gfx_view)
            status_label = GAME_STATUS.get(gfx.status, f"статус {gfx.status}")

            if phys.packetId != last_packet:
                last_packet = phys.packetId

                long_g = phys.accG[2]
                lat_g = -phys.accG[0]
                vert_g = phys.accG[1]
                susp_fr = phys.suspensionTravel[1]

                if gfx.status == 2:
                    sent_idle_outside_race = False
                    if susp_zero is None and abs(susp_fr) > 1e-6:
                        susp_zero = susp_fr
                    delta_susp = (susp_fr - susp_zero) if susp_zero is not None else 0.0
                    heave_g = vert_g - 1.0 if abs(vert_g - 1.0) < abs(vert_g) else vert_g

                    raw_offset = (
                        phys.pitch * WEIGHT_PITCH_RAD
                        + phys.roll * WEIGHT_ROLL_RAD
                        + long_g * WEIGHT_SURGE_G
                        + lat_g * WEIGHT_SWAY_G
                        + heave_g * WEIGHT_HEAVE_G
                        + delta_susp * WEIGHT_SUSP_FR_M
                    ) * GAIN_SCALE

                    if BIAS_ALPHA > 0.0:
                        bias_mm += BIAS_ALPHA * (raw_offset - bias_mm)

                    target_mm = clamp_val(
                        CENTER_MM + (raw_offset - bias_mm), MIN_SAFE_MM, MAX_SAFE_MM
                    )
                    smooth_mm += SMOOTH_ALPHA * (target_mm - smooth_mm)

                    if not DRY_RUN and serial_conn is not None and phys.packetId > 0:
                        if last_sent_mm is None or abs(smooth_mm - last_sent_mm) >= MIN_CMD_DELTA_MM:
                            serial_conn.write(f"P:{smooth_mm:.2f}\n".encode("ascii"))
                            last_sent_mm = smooth_mm
                else:
                    susp_zero = None
                    bias_mm *= 0.95
                    smooth_mm = CENTER_MM
                    last_sent_mm = None

                    if not DRY_RUN and serial_conn is not None:
                        if RELEASE_HOLD_OUTSIDE_RACE and not sent_idle_outside_race:
                            serial_conn.write(b"IDLE\n")
                            sent_idle_outside_race = True
                        elif not RELEASE_HOLD_OUTSIDE_RACE and phys.packetId > 0:
                            serial_conn.write(f"P:{CENTER_MM:.2f}\n".encode("ascii"))

                if SHOW_LOG and (now - last_log_msg >= LOG_EVERY_SEC):
                    print(
                        f"{status_label:6s} {phys.speedKmh:6.1f} км/ч | "
                        f"прод {long_g:+.2f} g  попер {lat_g:+.2f} g  верт {vert_g:+.2f} g | "
                        f"цель {smooth_mm:5.1f} мм"
                    )
                    last_log_msg = now

            if serial_conn is not None:
                while serial_conn.in_waiting:
                    esp_msg = serial_conn.readline().decode("utf-8", errors="ignore").strip()
                    if esp_msg:
                        print(f"[ESP8266] {esp_msg}")

            time.sleep(LOOP_SLEEP_SEC)

    except KeyboardInterrupt:
        print("\n[INFO] Завершение работы. Снятие тока удержания...")
        if not DRY_RUN and serial_conn is not None:
            serial_conn.write(b"IDLE\n")
            time.sleep(0.3)
    finally:
        unmap_shared_memory(phys_ptr, phys_handle)
        unmap_shared_memory(gfx_ptr, gfx_handle)
        if serial_conn is not None:
            serial_conn.close()


if __name__ == "__main__":
    run()