import mmap
import struct

CANDIDATE_NAMES = [
    "Local\\acevo_pmf_physics",
    "Local\\acevo_pmf_graphics",
    "Local\\acevo_pmf_static",
    "Global\\acevo_pmf_physics",
    "Local\\acpmf_physics",
    "Local\\acpmf_graphics",
    "Local\\acpmf_static",
    "Global\\acpmf_physics",
    "Local\\ACEVO_Physics",
    "Local\\AC_EVO_Physics",
    "Local\\AssettoCorsaEVO_Physics",
    "Local\\SharedMemoryPhysics",
]


def main():
    print("Поиск активных сегментов общей памяти...")
    found_any = False

    for name in CANDIDATE_NAMES:
        try:
            mm = mmap.mmap(-1, 0, tagname=name, access=mmap.ACCESS_READ)
            size = mm.size()
            data = mm[:64]
            ints = struct.unpack_from("<4i", data, 0) if len(data) >= 16 else ()
            floats = struct.unpack_from("<8f", data, 0) if len(data) >= 32 else ()
            print(f"[FOUND] {name} | размер: {size} байт | первые int: {ints}")
            print(f"        первые float: {[round(x, 3) for x in floats]}")
            mm.close()
            found_any = True
        except FileNotFoundError:
            print(f"[MISS]  {name} (не найден)")
        except PermissionError:
            print(f"[DENY]  {name} (отказано в доступе — запустите от имени администратора)")
        except Exception as e:
            print(f"[ERR]   {name}: {e}")

    if not found_any:
        print("\nНи один из стандартных сегментов не найден. Возможно, AC EVO в текущей версии "
              "использует другое имя памяти, UDP-порт или иной механизм вывода телеметрии.")


if __name__ == "__main__":
    main()