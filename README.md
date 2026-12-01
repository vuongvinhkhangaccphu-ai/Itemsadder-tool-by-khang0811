# ItemsAdder Tool — by khang0811

Công cụ hỗ trợ chuyển đổi model `.bbmodel` (Blockbench) sang pack **ItemsAdder**, kiểm tra lỗi pack và tự động sửa lỗi kỹ thuật (góc xoay 3D, UV, tọa độ, ảnh PNG).

## Tính năng chính

- **Tạo Pack từ `.bbmodel`**:
  - Chuyển thẳng `.bbmodel` sang cấu trúc **ItemsAdder v4** (`contents/<namespace>/resourcepack/...`) hoặc **v3** (`data/...`), tự tạo file `.yml` và trích xuất toàn bộ texture PNG nhúng sẵn.
  - **Bảo toàn góc xoay 3D**: Tự tổ hợp hệ nhóm (`outliner` / `groups`), bake chuẩn xác các bội số `90°` (`±90°`, `180°`, `270°`) vào đỉnh, mặt và hướng xoay UV; hỗ trợ góc lẻ cho Minecraft `>= 1.21.6`.
  - Tự bỏ qua các khối không gắn texture (`faces: {}`), lọc `display` không hợp lệ theo phiên bản (như `on_shelf` trên `< 1.21.9`), kẹp UV về `[0, 16]`, tự căn chỉnh model vượt `[-16, 32]` mà không làm méo khối, và resize ảnh `> 256px` bằng `NEAREST`.
  - Hỗ trợ tạo đơn lẻ hoặc **hàng loạt nhiều file `.bbmodel`** cùng lúc.
- **Kiểm tra lỗi (Checker)**: Quét file `.zip`, `.yml` hoặc thư mục `configs/` và xuất báo cáo HTML trực quan.
- **Auto-Fix ZIP**: Tự động sửa model JSON (bake góc xoay, tọa độ, UV, display) và ảnh PNG quá cỡ/hỏng header trong file `.zip`.

## Yêu cầu

- **Windows** hoặc **Linux** + **Python 3.10+** (trên Windows nhớ tick *Add Python to PATH*).
- Trên **Linux**, nếu dùng giao diện đồ họa (GUI) cần có `tkinter` (ví dụ Ubuntu/Debian: `sudo apt install python3-tk python3-venv`; Fedora: `sudo dnf install python3-tkinter`; Arch: `sudo pacman -S tk`). Nếu chạy trên server không có màn hình, công cụ tự chuyển sang chế độ CLI.
- Các thư viện (`Pillow`, `pyyaml`, `tqdm`) sẽ được tự động kiểm tra và cài đặt ở lần chạy đầu tiên qua `app/requirements.txt` (trên Linux tự tạo `.venv` cục bộ để tương thích PEP 668).

## Cách sử dụng

- **Windows**: Mở trực tiếp **[ItemsAdderTool.bat](ItemsAdderTool.bat)** (hoặc kéo thả file `.bbmodel`, `.zip`, `.yml` vào `ItemsAdderTool.bat`).
- **Linux**: Chạy **[ItemsAdderTool.sh](ItemsAdderTool.sh)** từ terminal (hoặc cấp quyền chạy lần đầu nếu cần):
  ```bash
  chmod +x ItemsAdderTool.sh
  ./ItemsAdderTool.sh
  ```
  Bạn cũng có thể truyền trực tiếp đường dẫn file hoặc chạy chế độ CLI:
  ```bash
  ./ItemsAdderTool.sh /duong/dan/model.bbmodel
  ./ItemsAdderTool.sh --cli
  ```

Sau đó:
1. Chọn mục tương ứng ở thanh bên trái (**Tạo Pack**, **Kiểm tra lỗi**, **Auto-Fix ZIP**), điền thông tin và bấm nút thực thi.
2. Copy toàn bộ thư mục bên trong `ItemsAdder_Output_<ten_item>/` vào `plugins/ItemsAdder/` trên server rồi chạy `/iareload` và `/iazip`.

## Cấu trúc thư mục

```text
├── ItemsAdderTool.bat   # File chạy chính cho Windows (GUI, không hiện terminal trống)
├── ItemsAdderTool.sh    # File chạy chính cho Linux (tự tạo .venv, hỗ trợ GUI/CLI)
├── README.md
└── app/                 # Mã nguồn ứng dụng
    ├── ia_tool_gui.py
    ├── bbmodel_to_ia.py
    ├── auto_fixer.py
    ├── checker.py
    └── requirements.txt
```
