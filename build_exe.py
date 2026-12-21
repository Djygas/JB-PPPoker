# build_exe.py
"""
Собирает PPPokerClient.exe

Запуск:
    pip install pyinstaller
    python build_exe.py

Результат:
    dist/PPPokerClient.exe  ← двойной клик, всё работает
"""

import subprocess
import sys
import os


def build():
    print("=" * 60)
    print("  Сборка PPPokerClient.exe")
    print("=" * 60)

    try:
        import PyInstaller
        print(f"  PyInstaller: {PyInstaller.__version__}")
    except ImportError:
        print("  Устанавливаю PyInstaller...")
        subprocess.run([sys.executable, "-m", "pip", "install", "pyinstaller"])

    here = os.path.dirname(os.path.abspath(__file__))
    entry = os.path.join(here, "pppoker_client_final.py")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onefile",
        "--windowed",
        "--name", "PPPokerClient",
        "--noconfirm",
        "--clean",

        # Скрываемые импорты
        "--hidden-import", "PyQt5.QtWidgets",
        "--hidden-import", "PyQt5.QtCore",
        "--hidden-import", "PyQt5.QtGui",
        "--hidden-import", "cv2",
        "--hidden-import", "numpy",
        "--hidden-import", "mss",
        "--hidden-import", "PIL",
        "--hidden-import", "psutil",

        # Точка входа
        entry,
    ]

    print(f"\n  Команда:\n  {' '.join(cmd[:8])}...\n")

    result = subprocess.run(cmd, capture_output=True, text=True, cwd=here)

    if result.returncode == 0:
        exe_path = os.path.join(here, "dist", "PPPokerClient.exe")
        if os.path.exists(exe_path):
            size_mb = os.path.getsize(exe_path) / (1024 * 1024)
            print(f"  ✅ EXE собран: {exe_path}")
            print(f"  📦 Размер: {size_mb:.1f} MB")
            print()
            print("  Пользователь делает:")
            print("    1. Двойной клик на PPPokerClient.exe")
            print("    2. Открывается PPPoker")
            print("    3. Overlay с картами появляется автоматически")
            print("    4. Всё работает")
            print()
            print("=" * 60)
            return True
        else:
            print("  ❌ EXE не найден после сборки")
            return False
    else:
        print("  ❌ Ошибка сборки:")
        for line in (result.stderr or result.stdout).split('\n')[-10:]:
            if line.strip():
                print(f"    {line.strip()}")
        return False


if __name__ == '__main__':
    build()
