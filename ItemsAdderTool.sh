#!/usr/bin/env bash
set -euo pipefail

# Xác định thư mục chứa script (hỗ trợ chạy từ thư mục khác hoặc qua symlink)
SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
    DIR="$(cd -P "$(dirname "$SOURCE")" >/dev/null 2>&1 && pwd)"
    SOURCE="$(readlink "$SOURCE")"
    [[ "$SOURCE" != /* ]] && SOURCE="$DIR/$SOURCE"
done
SCRIPT_DIR="$(cd -P "$(dirname "$SOURCE")" >/dev/null 2>&1 && pwd)"
APP_SCRIPT="$SCRIPT_DIR/app/ia_tool_gui.py"
REQ_FILE="$SCRIPT_DIR/app/requirements.txt"
VENV_DIR="$SCRIPT_DIR/.venv"

# Tìm trình thông dịch Python 3 phù hợp
find_python() {
    if [ -n "${VIRTUAL_ENV:-}" ] && [ -x "${VIRTUAL_ENV}/bin/python" ]; then
        echo "${VIRTUAL_ENV}/bin/python"
        return 0
    fi
    if [ -x "$VENV_DIR/bin/python" ] && "$VENV_DIR/bin/python" -c "import sys" >/dev/null 2>&1; then
        echo "$VENV_DIR/bin/python"
        return 0
    fi
    if command -v python3 >/dev/null 2>&1; then
        command -v python3
        return 0
    fi
    if command -v python >/dev/null 2>&1; then
        if python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 0) else 1)" >/dev/null 2>&1; then
            command -v python
            return 0
        fi
    fi
    return 1
}

PYTHON="$(find_python || true)"
if [ -z "$PYTHON" ]; then
    echo "[!] Không tìm thấy Python 3. Vui lòng cài Python 3.10+ trước khi chạy:"
    echo "    Ubuntu/Debian: sudo apt install python3 python3-venv python3-tk"
    echo "    Fedora:        sudo dnf install python3 python3-tkinter"
    echo "    Arch Linux:    sudo pacman -S python tk"
    exit 1
fi

# Kiểm tra và tự động cài đặt thư viện cần thiết (Pillow, pyyaml, tqdm)
if ! "$PYTHON" -c "import PIL, yaml, tqdm" >/dev/null 2>&1; then
    echo "[*] Chưa đủ thư viện cần thiết. Đang cài đặt từ app/requirements.txt..."

    # Ưu tiên tạo virtualenv cục bộ (.venv) để tránh lỗi PEP 668 trên Linux hiện đại
    if [ "$PYTHON" != "$VENV_DIR/bin/python" ] && [ -z "${VIRTUAL_ENV:-}" ]; then
        if "$PYTHON" -m venv "$VENV_DIR" >/dev/null 2>&1 && "$VENV_DIR/bin/python" -m pip --version >/dev/null 2>&1; then
            PYTHON="$VENV_DIR/bin/python"
        else
            rm -rf "$VENV_DIR"
        fi
    fi

    if [ "$PYTHON" = "$VENV_DIR/bin/python" ] || [ -n "${VIRTUAL_ENV:-}" ]; then
        "$PYTHON" -m pip install -r "$REQ_FILE"
    else
        if ! "$PYTHON" -m pip install --user -r "$REQ_FILE" 2>/dev/null; then
            echo "[!] Không thể tự động cài thư viện qua pip (hệ thống có thể bật PEP 668)."
            echo "    Hãy cài gói python3-venv rồi chạy lại, ví dụ:"
            echo "      Ubuntu/Debian: sudo apt install python3-venv python3-tk"
            echo "    Hoặc cài trực tiếp các gói thư viện hệ thống:"
            echo "      Ubuntu/Debian: sudo apt install python3-pil python3-yaml python3-tqdm python3-tk"
            exit 1
        fi
    fi
fi

# Cảnh báo nếu thiếu tkinter khi chạy chế độ GUI có màn hình hiển thị
WANT_CLI=0
for arg in "$@"; do
    case "$arg" in
        --cli|-h|--help)
            WANT_CLI=1
            break
            ;;
    esac
done

if [ "$WANT_CLI" -eq 0 ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    if ! "$PYTHON" -c "import tkinter" >/dev/null 2>&1; then
        echo "[!] Chưa cài đặt tkinter cho Python. Ứng dụng sẽ tự chuyển sang chế độ CLI."
        echo "    Để mở giao diện đồ họa (GUI), hãy cài tkinter:"
        echo "      Ubuntu/Debian: sudo apt install python3-tk"
        echo "      Fedora:        sudo dnf install python3-tkinter"
        echo "      Arch Linux:    sudo pacman -S tk"
    fi
fi

exec "$PYTHON" "$APP_SCRIPT" "$@"
