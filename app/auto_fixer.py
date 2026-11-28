import sys
import os
import json
import zipfile
import shutil
from pathlib import Path

# Đảm bảo có thể import bbmodel_to_ia cùng thư mục
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

try:
    import bbmodel_to_ia as _bb
except ImportError:
    _bb = None

# Kiểm tra thư viện Pillow
try:
    from PIL import Image
except ImportError:
    print("[-] Thư viện Pillow (xử lý ảnh) chưa được cài đặt. Đang cài tự động...")
    os.system(f"{sys.executable} -m pip install Pillow")
    from PIL import Image


class Colors:
    GREEN = '\033[92m'
    YELLOW = '\033[93m'
    RED = '\033[91m'
    RESET = '\033[0m'
    CYAN = '\033[96m'


if os.name == 'nt' and sys.stdout is not None and hasattr(sys.stdout, 'isatty') and sys.stdout.isatty():
    os.system("")
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass


def clamp(val, min_val=-16.0, max_val=32.0):
    return max(min_val, min(max_val, float(val)))


def closest_java_angle(angle):
    valid_angles = [-45.0, -22.5, 0.0, 22.5, 45.0]
    return min(valid_angles, key=lambda x: abs(x - angle))


def _bake_and_decompose_element(el, R_total, el_origin, rescale=False):
    """Bake 90-degree multiples into cube geometry/faces and set residual Java rotation."""
    from_pt = [float(v) for v in el['from']]
    to_pt = [float(v) for v in el['to']]
    faces = el.get('faces', {})

    Q, axis, angle, _ = _bb.decompose_rotation_for_java(R_total, allow_arbitrary_angles=False)
    c_orig = [0.5 * (from_pt[i] + to_pt[i]) for i in range(3)]
    c_world_rot = _bb.mat_vec(R_total, [c_orig[i] - el_origin[i] for i in range(3)])
    c_world = [c_world_rot[i] + el_origin[i] for i in range(3)]

    baked_from, baked_to, baked_faces = _bb.bake_90_rotation_on_cube(
        from_pt, to_pt, faces, Q, c_orig
    )
    shift = [c_world[i] - c_orig[i] for i in range(3)]
    el['from'] = _bb.clean_vec([baked_from[i] + shift[i] for i in range(3)])
    el['to'] = _bb.clean_vec([baked_to[i] + shift[i] for i in range(3)])
    if faces is not None and 'faces' in el:
        el['faces'] = baked_faces

    if axis is not None and abs(angle) > 1e-5:
        rot_obj = {
            'angle': _bb.clean_num(angle),
            'axis': axis,
            'origin': _bb.clean_vec(c_world),
        }
        if rescale:
            rot_obj['rescale'] = True
        el['rotation'] = rot_obj
    else:
        el.pop('rotation', None)


def sanitize_java_json_data(data, sv_version="1.21.4"):
    """Sanitize a Minecraft Java item model dict in-place; returns True if modified."""
    modified = False

    if 'elements' in data and isinstance(data['elements'], list):
        filtered_elements = []
        for el in data['elements']:
            if not isinstance(el, dict):
                modified = True
                continue

            faces = el.get('faces')
            if not isinstance(faces, dict) or len(faces) == 0:
                modified = True
                continue

            for face_data in faces.values():
                if isinstance(face_data, dict) and isinstance(face_data.get('uv'), list):
                    raw_uv = face_data['uv'][:4]
                    new_uv = [max(0.0, min(16.0, float(v))) for v in raw_uv]
                    if _bb is not None:
                        new_uv = _bb.clean_vec(new_uv)
                    if new_uv != face_data['uv']:
                        face_data['uv'] = new_uv
                        modified = True

            if 'rotation' in el:
                rot = el['rotation']

                # Hệ Bedrock/BBModel: rotation là mảng [rx, ry, rz]
                if isinstance(rot, list) and len(rot) >= 3:
                    rx, ry, rz = float(rot[0]), float(rot[1]), float(rot[2])
                    el_origin = [float(v) for v in el.pop('origin', [8.0, 8.0, 8.0])[:3]]
                    if _bb is not None and 'from' in el and 'to' in el:
                        R_total = _bb.euler_zyx_to_mat(rx, ry, rz)
                        _bake_and_decompose_element(el, R_total, el_origin, bool(el.get('rescale', False)))
                    else:
                        axes = [('x', rx), ('y', ry), ('z', rz)]
                        best_axis, best_ang = max(axes, key=lambda kv: abs(kv[1]))
                        el['rotation'] = {
                            'origin': [clamp(v) for v in el_origin],
                            'axis': best_axis,
                            'angle': closest_java_angle(best_ang),
                        }
                    modified = True

                # Hệ dict (Bedrock dict hoặc Java dict có góc/origin sai)
                elif isinstance(rot, dict):
                    if 'axis' not in rot and any(k in rot for k in ('x', 'y', 'z')):
                        rx = float(rot.get('x', 0.0))
                        ry = float(rot.get('y', 0.0))
                        rz = float(rot.get('z', 0.0))
                        el_origin = [float(v) for v in rot.get('origin', el.pop('origin', [8.0, 8.0, 8.0]))[:3]]
                        if _bb is not None and 'from' in el and 'to' in el:
                            R_total = _bb.euler_zyx_to_mat(rx, ry, rz)
                            _bake_and_decompose_element(el, R_total, el_origin, bool(rot.get('rescale', False)))
                        else:
                            axes = [('x', rx), ('y', ry), ('z', rz)]
                            best_axis, best_ang = max(axes, key=lambda kv: abs(kv[1]))
                            el['rotation'] = {
                                'origin': [clamp(v) for v in el_origin],
                                'axis': best_axis,
                                'angle': closest_java_angle(best_ang),
                            }
                        modified = True
                    else:
                        if 'origin' not in rot or not isinstance(rot['origin'], list):
                            rot['origin'] = [8.0, 8.0, 8.0]
                            modified = True

                        axis = rot.get('axis')
                        if axis not in ('x', 'y', 'z'):
                            axis = 'y'
                            rot['axis'] = axis
                            modified = True

                        angle = float(rot.get('angle', 0.0))
                        if 'angle' not in rot:
                            rot['angle'] = 0.0
                            modified = True

                        if abs(angle) > 45.0001 and _bb is not None and 'from' in el and 'to' in el:
                            el_origin = [float(v) for v in rot['origin'][:3]]
                            R_total = _bb.rot_axis(axis, angle)
                            _bake_and_decompose_element(el, R_total, el_origin, bool(rot.get('rescale', False)))
                            modified = True
                        else:
                            new_ang = closest_java_angle(angle)
                            if abs(new_ang - float(rot['angle'])) > 1e-6:
                                rot['angle'] = new_ang
                                modified = True

            filtered_elements.append(el)

        data['elements'] = filtered_elements

        # Non-destructive bounds fitting [-16, 32]
        if _bb is not None:
            bounds_msg = _bb.fit_elements_to_java_bounds(data['elements'])
            if bounds_msg:
                modified = True
        else:
            for el in data['elements']:
                for key in ['from', 'to']:
                    if key in el and isinstance(el[key], list):
                        new_coords = [clamp(v) for v in el[key]]
                        if new_coords != el[key]:
                            el[key] = new_coords
                            modified = True
                if 'rotation' in el and isinstance(el['rotation'], dict) and isinstance(el['rotation'].get('origin'), list):
                    new_origin = [clamp(v) for v in el['rotation']['origin']]
                    if new_origin != el['rotation']['origin']:
                        el['rotation']['origin'] = new_origin
                        modified = True

    if isinstance(data.get('display'), dict):
        if _bb is not None:
            clean_disp, stripped_disp = _bb.sanitize_display(data['display'], sv_version)
            if stripped_disp or clean_disp != data['display']:
                if clean_disp:
                    data['display'] = clean_disp
                else:
                    data.pop('display', None)
                modified = True
        elif 'on_shelf' in data['display']:
            data['display'].pop('on_shelf', None)
            modified = True

    return modified


def fix_json_model(file_path):
    with open(file_path, 'r', encoding='utf-8') as f:
        try:
            data = json.load(f)
        except Exception:
            return False, "JSON không hợp lệ"

    if sanitize_java_json_data(data):
        with open(file_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=4)
        return True, "Đã Fix Tọa độ / Góc xoay / UV / Display"

    return False, ""


def fix_image(file_path):
    try:
        with Image.open(file_path) as img:
            modified = False
            w, h = img.size
            if w > 256 or h > 256:
                if w > h:
                    new_w = 256
                    new_h = max(1, int((h / w) * 256))
                else:
                    new_h = 256
                    new_w = max(1, int((w / h) * 256))

                img = img.resize((new_w, new_h), Image.NEAREST)
                modified = True

            img.save(file_path, format="PNG")

            if modified:
                return True, f"Đã Resize ({w}x{h} -> {new_w}x{new_h}) và Fix Header"
        return False, ""
    except Exception as e:
        return False, f"Lỗi đọc ảnh: {str(e)}"


def main():
    if len(sys.argv) < 2:
        print(f"{Colors.RED}Cách dùng: python auto_fixer.py <file.zip>{Colors.RESET}")
        sys.exit(1)

    zip_path = sys.argv[1]
    if not os.path.exists(zip_path) or not zip_path.lower().endswith('.zip'):
        print(f"{Colors.RED}[!] File không tồn tại hoặc không phải đuôi .zip{Colors.RESET}")
        sys.exit(1)

    print(f"\n{Colors.CYAN}===============================================")
    print(f"        ITEMSADDER AUTO FIXER")
    print(f"==============================================={Colors.RESET}")
    print(f"[*] Đang xử lý: {os.path.basename(zip_path)}")

    temp_dir = Path("temp_auto_fix_dir")
    if temp_dir.exists():
        shutil.rmtree(temp_dir)
    temp_dir.mkdir()

    print(f"[*] Giải nén dữ liệu...")
    try:
        with zipfile.ZipFile(zip_path, 'r') as z:
            z.extractall(temp_dir)
    except Exception as e:
        print(f"{Colors.RED}[!] Lỗi giải nén ZIP: {e}{Colors.RESET}")
        sys.exit(1)

    print(f"[*] Đang quét và sửa lỗi tự động...\n")
    fixed_files = 0

    for root, dirs, files in os.walk(temp_dir):
        for file in files:
            file_path = os.path.join(root, file)
            rel_path = os.path.relpath(file_path, temp_dir)

            if file.lower().endswith('.json'):
                fixed, msg = fix_json_model(file_path)
                if fixed:
                    print(f"{Colors.GREEN}[JSON Fix] {rel_path}: {msg}{Colors.RESET}")
                    fixed_files += 1
            elif file.lower().endswith('.png'):
                fixed, msg = fix_image(file_path)
                if fixed:
                    print(f"{Colors.YELLOW}[PNG Fix]  {rel_path}: {msg}{Colors.RESET}")
                    fixed_files += 1

    if fixed_files == 0:
        print(f"\n{Colors.GREEN}[✓] Pack không có lỗi kỹ thuật quá nghiêm trọng nào cần fix (Size/Rotation). Các lỗi Header đã được sửa ngầm.{Colors.RESET}")
    else:
        print(f"\n{Colors.GREEN}[✓] Đã tự động sửa {fixed_files} files.{Colors.RESET}")

    orig_name = os.path.basename(zip_path)
    fixed_zip_name = orig_name.replace('.zip', '_FIXED.zip')

    print(f"[*] Đang đóng gói lại thành: {fixed_zip_name}...")
    try:
        with zipfile.ZipFile(fixed_zip_name, 'w', zipfile.ZIP_DEFLATED) as z:
            for root, dirs, files in os.walk(temp_dir):
                for file in files:
                    full_path = os.path.join(root, file)
                    rel_path = os.path.relpath(full_path, temp_dir)
                    z.write(full_path, rel_path)
        print(f"{Colors.CYAN}[*] HOÀN TẤT! File mới đã sẵn sàng để tải lên máy chủ.{Colors.RESET}")
    except Exception as e:
        print(f"{Colors.RED}[!] Lỗi khi nén ZIP: {e}{Colors.RESET}")

    shutil.rmtree(temp_dir)
    print("")


if __name__ == "__main__":
    main()
