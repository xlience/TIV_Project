import socket
import time

# Частые порты в автосимуляторах и моушн-утилитах (проверим диапазон и типовые порты)
PORTS_TO_CHECK = [
    20777, 20778, 9996, 10001, 4123, 5300, 7667, 8080, 9000, 9001, 20001, 20002
]

sockets = []
for port in PORTS_TO_CHECK:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setblocking(False)
    try:
        s.bind(("0.0.0.0", port))
        sockets.append((port, s))
    except OSError as e:
        print(f"[SKIP] Порт {port} занят или недоступен: {e}")
        s.close()

print(f"Слушаю {len(sockets)} UDP-портов. Поездите в игре 10-15 секунд (Ctrl+C для выхода)...")
start = time.time()

try:
    while time.time() - start < 30.0:
        for port, s in sockets:
            try:
                data, addr = s.recvfrom(4096)
                print(f"[UDP :{port}] от {addr[0]}:{addr[1]} | байт: {len(data)} | начало: {data[:32]!r}")
            except BlockingIOError:
                pass
        time.sleep(0.01)
except KeyboardInterrupt:
    pass
finally:
    for _, s in sockets:
        s.close()
    print("Прослушивание завершено.")