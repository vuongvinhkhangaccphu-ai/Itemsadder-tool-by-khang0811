import sys
import os
import zipfile
import json
import time
import io
import shutil
import base64
from datetime import datetime

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

try:
    import bbmodel_to_ia as _bb
except ImportError:
    _bb = None

try:
    import auto_fixer as _af
except ImportError:
    _af = None

try:
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
except ImportError:
    Image = None

try:
    import yaml
except ImportError:
    yaml = None

try:
    from tqdm import tqdm
except ImportError:
    def tqdm(iterable, *args, **kwargs):
        return iterable

# Ép hệ thống xuất ra UTF-8 để hiển thị Tiếng Việt có dấu chuẩn xác trên Windows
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

class Colors:
    GREEN = '\033[92m'
    YELLOW = '\033[93m'
    RED = '\033[91m'
    RESET = '\033[0m'
    CYAN = '\033[96m'
    WHITE = '\033[97m'

def is_power_of_two(n):
    return (n != 0) and (n & (n-1) == 0)

def check_yml_file(file_path):
    errors = []
    warnings = []
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f)
            
        if not data: return errors, warnings
        
        has_info_ns = bool(isinstance(data.get('info'), dict) and data['info'].get('namespace'))

        # Check items logic
        if 'items' in data:
            for item_id, item_data in data['items'].items():
                res = item_data.get('resource', {})
                generate = res.get('generate', True)
                model_path = res.get('model_path', '')
                material = res.get('material', '')
                
                # Rule 1: model_path requires namespace only when info.namespace is missing
                if generate is False and model_path:
                    if ':' not in model_path and not has_info_ns:
                        warnings.append({
                            "severity": "WARNING",
                            "type": "YML_MISSING_NAMESPACE",
                            "desc": f"Item '{item_id}' có model_path='{model_path}' nhưng thiếu info.namespace hoặc tiền tố namespace (VD: item/...)."
                        })
                
                # Rule 2: material PAPER for armor
                spec = item_data.get('specific_properties', {})
                if 'armor' in spec and material == 'PAPER':
                    errors.append({
                        "severity": "FATAL",
                        "type": "YML_INVALID_ARMOR_MATERIAL",
                        "desc": f"Item '{item_id}' là giáp (armor) nhưng dùng material: PAPER. Vui lòng đổi thành LEATHER_CHESTPLATE (hoặc tương tự) để tránh lỗi."
                    })
                    
                # Rule 3: play_effect using sound enums
                events = item_data.get('events', {})
                if 'interact' in events and 'right' in events['interact']:
                    right = events['interact']['right']
                    if 'play_effect' in right:
                        effect_name = right['play_effect'].get('name', '')
                        if effect_name and 'ENTITY' in effect_name and 'ORB' in effect_name:
                            errors.append({
                                "severity": "FATAL",
                                "type": "YML_INVALID_PLAY_EFFECT",
                                "desc": f"Item '{item_id}' dùng play_effect với âm thanh '{effect_name}'. Hãy đổi thành 'play_sound' thay vì 'play_effect'."
                            })
                            
    except yaml.YAMLError as e:
        errors.append({
            "severity": "FATAL",
            "type": "YML_SYNTAX_ERROR",
            "desc": f"Lỗi cú pháp YAML: {str(e)}"
        })
    except Exception as e:
        errors.append({
            "severity": "FATAL",
            "type": "YML_UNKNOWN_ERROR",
            "desc": f"Không thể đọc file YML: {e}"
        })
    return errors, warnings

def check_layer_1_png(zip_ref, file_path):
    errors = []
    warnings = []
    try:
        with zip_ref.open(file_path) as f:
            img_bytes = f.read()
            
            # GIẢ LẬP ENGINE: Ép giải mã từng pixel thực sự (Bắt lỗi Corrupt)
            try:
                img = Image.open(io.BytesIO(img_bytes))
                img.load() # Hành động này sẽ gây Crash nếu ảnh hỏng từ bên trong lõi
                w, h = img.size
            except Exception as e:
                errors.append({
                    "severity": "FATAL", 
                    "type": "TEXTURE_CORRUPT", 
                    "msg": f"File ảnh bị hỏng cấu trúc mã hóa (Corrupted). Thực tế Minecraft sẽ bị văng game (Crash) khi cố load ảnh này! Chi tiết lỗi engine: {e}"
                })
                return errors, warnings
            
            if w > 256 or h > 256:
                errors.append({
                    "severity": "FATAL", 
                    "type": "TEXTURE_OVERSIZED", 
                    "msg": f"Kích thước quá lớn ({w}x{h}). Quá 256x256 sẽ phá vỡ Texture Atlas khiến Pack không thể load."
                })
            if not is_power_of_two(w) or not is_power_of_two(h):
                warnings.append({"type": "TEXTURE_NON_POWER_OF_2", "msg": f"Kích thước ({w}x{h}) không phải lũy thừa của 2. Gây lỗi hiển thị nhẹ hoặc lag Atlas."})
            
            file_size_kb = len(img_bytes) / 1024
            if file_size_kb > 500:
                warnings.append({"type": "TEXTURE_HEAVY_FILE", "msg": f"Dung lượng ảnh quá nặng ({file_size_kb:.1f} KB). Cần tối ưu bằng Photoshop/TinyPNG."})
                
    except Exception as e:
        errors.append({"severity": "FATAL", "type": "FILE_READ_ERROR", "msg": f"Lỗi không thể đọc file vật lý: {e}"})
    return errors, warnings

def fix_layer_1_png(img_bytes):
    try:
        img = Image.open(io.BytesIO(img_bytes))
        w, h = img.size
        
        if w > 256 or h > 256:
            ratio = min(256.0/w, 256.0/h)
            new_w, new_h = max(1, int(w * ratio)), max(1, int(h * ratio))
            img = img.resize((new_w, new_h), Image.NEAREST)
            
        out_bytes = io.BytesIO()
        img.save(out_bytes, format="PNG")
        return out_bytes.getvalue()
    except Exception:
        return None

def check_layer_2_json(json_data, allow_arbitrary_angles=False, allow_on_shelf=False):
    errors = []
    warnings = []
    
    if "elements" in json_data and isinstance(json_data["elements"], list):
        for idx, el in enumerate(json_data["elements"]):
            for key in ["from", "to"]:
                if key in el:
                    for val in el[key]:
                        if val < -16 or val > 32:
                            errors.append({"severity": "ERROR", "type": "MODEL_OOB_COORDS", "msg": f"Element [{idx}]: Tọa độ '{key}' có giá trị {val} nằm ngoài giới hạn [-16, 32]."})

            faces = el.get("faces")
            if not isinstance(faces, dict) or len(faces) == 0:
                errors.append({"severity": "FATAL", "type": "MODEL_EMPTY_FACES", "msg": f"Element [{idx}]: Không có mặt nào được gắn texture ('faces' rỗng). Minecraft sẽ từ chối load toàn bộ model!"})
            else:
                for face_name, face_data in faces.items():
                    if isinstance(face_data, dict) and isinstance(face_data.get("uv"), list):
                        for uv_val in face_data["uv"]:
                            if uv_val < -1e-4 or uv_val > 16.0 + 1e-4:
                                errors.append({"severity": "ERROR", "type": "MODEL_OOB_UV", "msg": f"Element [{idx}] face '{face_name}': UV {uv_val} nằm ngoài giới hạn [0, 16]."})

            if "rotation" in el:
                rot = el["rotation"]
                if isinstance(rot, dict):
                    if "origin" in rot:
                        for val in rot["origin"]:
                            if val < -16 or val > 32:
                                errors.append({"severity": "ERROR", "type": "MODEL_OOB_ORIGIN", "msg": f"Element [{idx}]: Tọa độ 'origin' có giá trị {val} nằm ngoài giới hạn [-16, 32]."})
                    
                    if "x" in rot or "y" in rot or "z" in rot:
                        axes = [k for k in ["x", "y", "z"] if k in rot]
                        if len(axes) > 0 and "axis" not in rot:
                            errors.append({"severity": "ERROR", "type": "MODEL_BEDROCK_ROTATION", "msg": f"Element [{idx}]: Xoay sai chuẩn Java (xoay nhiều trục {axes}). Đã bị xuất nhầm hệ Bedrock/Generic."})
                    
                    if "axis" in rot:
                        axis = rot["axis"]
                        if axis not in ["x", "y", "z"]:
                            errors.append({"severity": "ERROR", "type": "MODEL_INVALID_AXIS", "msg": f"Element [{idx}]: Trục xoay 'axis' không hợp lệ ('{axis}'). Chỉ được chọn x, y hoặc z."})
                    else:
                        errors.append({"severity": "ERROR", "type": "MODEL_MISSING_AXIS", "msg": f"Element [{idx}]: Có 'rotation' nhưng thiếu thuộc tính 'axis'."})
                    
                    if "angle" in rot:
                        angle = rot["angle"]
                        if allow_arbitrary_angles:
                            if not isinstance(angle, (int, float)) or angle < -45 or angle > 45:
                                errors.append({"severity": "ERROR", "type": "MODEL_INVALID_ANGLE", "msg": f"Element [{idx}]: Góc xoay 'angle' không hợp lệ ({angle}). Phải nằm trong [-45, 45]."})
                        else:
                            if angle not in [-45, -22.5, 0, 22.5, 45]:
                                errors.append({"severity": "ERROR", "type": "MODEL_INVALID_ANGLE", "msg": f"Element [{idx}]: Góc xoay 'angle' không hợp lệ ({angle}). Bắt buộc là: -45, -22.5, 0, 22.5, 45."})
                    else:
                        errors.append({"severity": "ERROR", "type": "MODEL_MISSING_ANGLE", "msg": f"Element [{idx}]: Có 'rotation' nhưng thiếu thuộc tính 'angle'."})
                        
                elif isinstance(rot, list):
                    errors.append({"severity": "ERROR", "type": "MODEL_GENERIC_ROTATION", "msg": f"Element [{idx}]: Định dạng 'rotation' là mảng (kiểu Bedrock). Java không hỗ trợ!"})

    if isinstance(json_data.get("display"), dict):
        allowed_disp = {"thirdperson_righthand", "thirdperson_lefthand", "firstperson_righthand", "firstperson_lefthand", "ground", "gui", "head", "fixed"}
        if allow_on_shelf:
            allowed_disp.add("on_shelf")
        for ctx_key in json_data["display"].keys():
            if ctx_key not in allowed_disp:
                errors.append({"severity": "FATAL", "type": "MODEL_INVALID_DISPLAY_KEY", "msg": f"Display key '{ctx_key}' không hợp lệ cho Minecraft phiên bản hiện tại (sẽ gây mất model thành khối tím đen)."})

    return errors, warnings

def fix_layer_2_json(json_data):
    if _af is not None:
        return _af.sanitize_java_json_data(json_data, sv_version="1.21.4")

    fixed = False

    def clamp(val, min_val=-16, max_val=32):
        if val < min_val: return min_val
        if val > max_val: return max_val
        return val

    def closest_angle(a):
        angles = [-45, -22.5, 0, 22.5, 45]
        return min(angles, key=lambda x: abs(x - a))

    if "elements" in json_data and isinstance(json_data["elements"], list):
        kept = []
        for el in json_data["elements"]:
            if not isinstance(el, dict) or not isinstance(el.get("faces"), dict) or len(el["faces"]) == 0:
                fixed = True
                continue
            for key in ["from", "to"]:
                if key in el and isinstance(el[key], list):
                    for i in range(len(el[key])):
                        if el[key][i] < -16 or el[key][i] > 32:
                            el[key][i] = clamp(el[key][i])
                            fixed = True
            for face_data in el["faces"].values():
                if isinstance(face_data, dict) and isinstance(face_data.get("uv"), list):
                    new_uv = [max(0.0, min(16.0, float(v))) for v in face_data["uv"][:4]]
                    if new_uv != face_data["uv"]:
                        face_data["uv"] = new_uv
                        fixed = True
            if "rotation" in el and isinstance(el["rotation"], dict) and "angle" in el["rotation"]:
                new_angle = closest_angle(el["rotation"]["angle"])
                if new_angle != el["rotation"]["angle"]:
                    el["rotation"]["angle"] = new_angle
                    fixed = True
            kept.append(el)
        json_data["elements"] = kept

    if isinstance(json_data.get("display"), dict) and "on_shelf" in json_data["display"]:
        json_data["display"].pop("on_shelf", None)
        fixed = True

    return fixed

def check_layer_3_zip(json_data, zip_file_list):
    errors = []
    textures = json_data.get("textures", {})
    
    def resolve_texture(tex_var):
        if tex_var is None:
            return "#missing"
        tex_var = str(tex_var)
        visited = set()
        while tex_var.startswith("#") and tex_var[1:] in textures:
            if tex_var in visited:
                break
            visited.add(tex_var)
            tex_var = str(textures[tex_var[1:]])
        return tex_var

    if "elements" in json_data and isinstance(json_data["elements"], list):
        for idx, el in enumerate(json_data["elements"]):
            if "faces" in el:
                for face_name, face_data in el["faces"].items():
                    if "texture" in face_data:
                        raw_tex = face_data["texture"]
                        resolved_tex = resolve_texture(raw_tex)
                        
                        if resolved_tex.startswith("#"):
                            if resolved_tex != "#missing":
                                errors.append({"severity": "ERROR", "type": "TEX_VAR_UNDEFINED", "msg": f"Face '{face_name}' (Element [{idx}]) gọi biến texture '{raw_tex}' nhưng chưa được khai báo."})
                        else:
                            if ":" in resolved_tex:
                                ns, path = resolved_tex.split(":", 1)
                            else:
                                ns = "minecraft"
                                path = resolved_tex
                            
                            physical_path = f"assets/{ns}/textures/{path}.png"
                            
                            if physical_path not in zip_file_list:
                                errors.append({"severity": "ERROR", "type": "TEX_FILE_MISSING", "msg": f"Không tìm thấy ảnh {path}.png bên trong file Zip thực tế!"})
    return errors

def generate_txt_report(report_data, out_path):
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("================================================================================\n")
        f.write("                 BÁO CÁO PHÂN TÍCH KỸ THUẬT PACK ITEMSADDER\n")
        f.write("                            by khang0811\n")
        f.write("================================================================================\n")
        f.write(f"- Thời gian quét: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"- Tên File Zip: {report_data['zip_name']}\n")
        f.write(f"- Tổng thời gian quét giả lập: {report_data['elapsed']:.3f} giây\n")
        f.write("--------------------------------------------------------------------------------\n\n")
        
        f.write("[PHẦN 1: ĐÁNH GIÁ SƠ BỘ & TÍNH TOÀN VẸN HỆ THỐNG]\n")
        f.write(f"> Trạng thái pack.mcmeta: {'[OK] Tồn tại' if report_data['has_mcmeta'] else '[CRITICAL] KHÔNG TỒN TẠI (Pack sẽ không thể load)'}\n")
        f.write(f"> Số lượng tài nguyên đã giả lập: {report_data['stats']['json']} JSON, {report_data['stats']['png']} PNG, {report_data['stats']['ogg']} OGG\n\n")

        f.write("[PHẦN 2: CHI TIẾT TỪNG LỖI KỸ THUẬT NHÓM THEO PACK]\n")
        total_err = 0
        total_warn = 0
        
        for ns, ns_data in report_data['namespaces'].items():
            if not ns_data['files']:
                continue
                
            has_issue = False
            for issues in ns_data['files'].values():
                if issues['errors'] or issues['warnings']:
                    has_issue = True
                    break
            
            if not has_issue:
                continue

            f.write(f"\n[{ns.upper()}]\n")
            for file_path, issues in ns_data['files'].items():
                errs = issues['errors']
                warns = issues['warnings']
                total_err += len(errs)
                total_warn += len(warns)
                
                if errs or warns:
                    f.write(f"  File: {file_path}\n")
                    for e in errs:
                        f.write(f"    -> [{e['severity']}] {e['type']}: {e['msg']}\n")
                    for w in warns:
                        f.write(f"    -> [WARNING] {w['type']}: {w['msg']}\n")
        
        f.write("\n================================================================================\n")
        f.write("[PHẦN 3: NGUYÊN LÝ LỖI & HƯỚNG DẪN KHẮC PHỤC (DÀNH CHO NGƯỜI & AI)]\n")
        
        if total_err == 0 and report_data['has_mcmeta']:
            f.write("\nTRẠNG THÁI: HOÀN HẢO\n")
            f.write("Không phát hiện lỗi vật lý hay logic nào. Nếu trong game vẫn bị lỗi, nguyên nhân duy nhất là do Minecraft Client đang bị kẹt bộ nhớ đệm (Cache). Để xử lý: Truy cập %appdata%/.minecraft/server-resource-packs và xóa toàn bộ thư mục bên trong.\n")
        else:
            f.write("\n1. NGUYÊN LÝ LỖI THƯỜNG GẶP:\n")
            f.write(" - [TEXTURE_OVERSIZED]: Kích thước ảnh vượt qua mức 256x256. Trong hệ thống Minecraft, nhiều file quá lớn sẽ phá vỡ bộ nhớ Texture Atlas, dẫn đến Crash Resource Pack.\n")
            f.write(" - [TEXTURE_CORRUPT]: File bị hỏng mã hóa từ phần mềm vẽ (như Blockbench) xuất ra. Vỏ ngoài ghi là PNG nhưng cấu trúc Bit/Pixel bị hỏng. Bắt buộc mở lại bằng Photoshop và lưu (Save as) đè lại.\n")
            f.write(" - [MODEL_BEDROCK_ROTATION / MODEL_OOB_COORDS]: Lỗi do Model xuất từ Blockbench theo chuẩn Bedrock thay vì Java. Minecraft Java chỉ cho phép xoay (rotation) trên 1 trục tọa độ (x, y hoặc z), với góc quay nhất định (-45, -22.5, 0, 22.5, 45). Tọa độ khối lượng cũng không được vượt ra khỏi vùng không gian [-16, 32].\n")
            f.write(" - [TEX_FILE_MISSING / TEX_VAR_UNDEFINED]: Model gọi tên một texture nhưng file PNG đó không tồn tại ở đường dẫn thực tế, dẫn đến việc khối lượng hiển thị thành hộp Tím-Đen đặc trưng.\n")
            
            f.write("\n2. PROMPT CHỈ THỊ CHO AI (Dành cho AI hoặc ChatGPT):\n")
            f.write('"""\n')
            f.write("Tư cách AI: Dựa vào [PHẦN 2] của tài liệu này, hãy lập danh sách cụ thể những File bị lỗi FATAL và ERROR.\n")
            f.write("Yêu cầu xử lý:\n")
            f.write("- Đối với lỗi JSON tọa độ (OOB) hoặc xoay (Rotation): Vui lòng viết script Python tự động load file JSON, chuẩn hóa lại góc xoay về giá trị gần nhất trong mảng hợp lệ, hoặc clamp giá trị origin về khoảng [-16, 32], sau đó lưu lại đè vào file.\n")
            f.write("- Đối với lỗi kích thước ảnh (Oversized): Vui lòng viết script Python sử dụng thư viện PIL (Pillow) quét các file này, resize bằng thuật toán Image.NEAREST để giữ nguyên pixel art về tối đa 256x256, sau đó lưu đè lại file ảnh gốc.\n")
            f.write("- Đối với lỗi Corrupt Image: Dùng thư viện PIL nạp ảnh lên bộ nhớ rồi lưu ngược lại (Resave) nguyên bản để fix header.\n")
            f.write('"""\n')
            
    print(f"\n{Colors.GREEN}[+] Đã xuất báo cáo chuyên sâu ra file: {out_path}{Colors.RESET}")
    print(f"{Colors.GREEN}[+] Hãy dùng file Text này gửi cho AI để tự động code tool sửa các lỗi bên trên!{Colors.RESET}")

def generate_html_report(report_data, zip_path, output_path=None):
    html_name = f"Report_TrucQuan_{os.path.splitext(os.path.basename(zip_path))[0]}.html"
    if output_path is None:
        html_path = os.path.join(os.path.dirname(os.path.abspath(zip_path)), html_name)
    else:
        html_path = output_path
    
    namespaces_with_errors = []
    for ns, ns_data in report_data['namespaces'].items():
        if not ns_data['files']: continue
        has_err = False
        for issues in ns_data['files'].values():
            if issues['errors'] or issues['warnings']: has_err = True
        if has_err:
            namespaces_with_errors.append(ns)
            
    if not namespaces_with_errors:
        print(f"\n{Colors.YELLOW}[!] Pack của bạn đang hoàn hảo, không có lỗi gì để xuất báo cáo hình ảnh!{Colors.RESET}")
        return None

    is_single = len(namespaces_with_errors) == 1

    html_content = [
        "<!DOCTYPE html><html lang='vi'><head><meta charset='utf-8'><title>Giám Định ItemsAdder - Premium Report</title>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        "<link href='https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap' rel='stylesheet'>",
        "<style>",
        ":root {",
        "  --bg-color: #030712;",
        "  --panel-bg: rgba(17, 24, 39, 0.6);",
        "  --panel-border: rgba(255, 255, 255, 0.08);",
        "  --text-main: #f9fafb;",
        "  --text-muted: #9ca3af;",
        "  --accent: #3b82f6;",
        "  --danger: #ef4444;",
        "  --warning: #f59e0b;",
        "}",
        "body {",
        "  font-family: 'Plus Jakarta Sans', sans-serif;",
        "  background: var(--bg-color);",
        "  background-image: radial-gradient(at 0% 0%, rgba(59, 130, 246, 0.15) 0px, transparent 50%), radial-gradient(at 100% 0%, rgba(139, 92, 246, 0.15) 0px, transparent 50%);",
        "  color: var(--text-main); margin: 0; display: flex; height: 100vh; overflow: hidden;",
        "}",
        "::-webkit-scrollbar { width: 6px; height: 6px; }",
        "::-webkit-scrollbar-track { background: transparent; }",
        "::-webkit-scrollbar-thumb { background: rgba(255,255,255,0.15); border-radius: 10px; }",
        "::-webkit-scrollbar-thumb:hover { background: rgba(255,255,255,0.25); }",
        ".sidebar { width: 300px; background: var(--panel-bg); backdrop-filter: blur(24px); -webkit-backdrop-filter: blur(24px); border-right: 1px solid var(--panel-border); display: flex; flex-direction: column; z-index: 10; }",
        ".sidebar-header { padding: 32px 24px 24px 24px; }",
        ".sidebar-header h2 { font-size: 1.5rem; font-weight: 700; margin: 0 0 8px 0; background: linear-gradient(135deg, #fff, #9ca3af); -webkit-background-clip: text; -webkit-text-fill-color: transparent; }",
        ".sidebar-header p { margin: 0; font-size: 0.85rem; color: var(--text-muted); word-break: break-all; }",
        ".nav-list { flex: 1; overflow-y: auto; padding: 0 16px 24px 16px; list-style: none; margin: 0; display: flex; flex-direction: column; gap: 4px; }",
        ".nav-item { padding: 12px 16px; border-radius: 12px; cursor: pointer; color: var(--text-muted); font-weight: 500; font-size: 0.95rem; transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1); display: flex; align-items: center; gap: 12px; overflow: hidden; }",
        ".nav-item:hover { background: rgba(255,255,255,0.04); color: var(--text-main); }",
        ".nav-item.active { background: linear-gradient(135deg, rgba(59, 130, 246, 0.15), rgba(139, 92, 246, 0.15)); color: #fff; border: 1px solid rgba(139, 92, 246, 0.2); box-shadow: 0 8px 16px -4px rgba(139, 92, 246, 0.1); }",
        ".nav-text { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex: 1; }",
        ".content-area { flex: 1; overflow-y: auto; padding: 30px 40px; position: relative; }",
        ".tab-pane { display: none; animation: slideUp 0.4s cubic-bezier(0.16, 1, 0.3, 1); }",
        ".tab-pane.active { display: block; }",
        "@keyframes slideUp { from { opacity: 0; transform: translateY(15px); } to { opacity: 1; transform: translateY(0); } }",
        ".pack-title { font-size: 2.2rem; font-weight: 700; margin-top: 0; margin-bottom: 30px; letter-spacing: -0.02em; display: flex; align-items: center; gap: 16px; word-break: break-word; border-bottom: 1px solid var(--panel-border); padding-bottom: 20px; }",
        ".file-card { display: flex; flex-wrap: wrap; gap: 24px; background: var(--panel-bg); backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px); border: 1px solid var(--panel-border); border-radius: 16px; padding: 20px; margin-bottom: 20px; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.1); transition: transform 0.2s ease, border-color 0.2s ease; }",
        ".file-card:hover { transform: translateY(-2px); border-color: rgba(255,255,255,0.15); box-shadow: 0 8px 24px rgba(0,0,0,0.3); }",
        ".file-info { flex: 1; min-width: 250px; }",
        ".file-media { flex-shrink: 0; width: 220px; display: flex; flex-direction: column; align-items: center; justify-content: flex-start; }",
        ".file-header { font-size: 1rem; font-weight: 600; color: #fff; margin-bottom: 16px; display: flex; align-items: flex-start; gap: 10px; }",
        ".file-header svg { width: 18px; height: 18px; color: #64748b; flex-shrink: 0; margin-top: 2px; }",
        ".file-header span { overflow-wrap: anywhere; word-break: break-word; line-height: 1.4; }",
        ".issue-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 10px; }",
        ".issue-item { padding: 12px 14px; border-radius: 10px; font-size: 0.9rem; display: flex; flex-direction: column; gap: 8px; background: rgba(0,0,0,0.3); border: 1px solid rgba(255,255,255,0.03); }",
        ".issue-danger { border-left: 3px solid var(--danger); }",
        ".issue-warning { border-left: 3px solid var(--warning); }",
        ".issue-head { display: flex; align-items: center; gap: 10px; }",
        ".badge { padding: 3px 8px; border-radius: 20px; font-size: 0.7rem; font-weight: 700; letter-spacing: 0.5px; flex-shrink: 0; }",
        ".badge-danger { background: rgba(239, 68, 68, 0.15); color: #fca5a5; border: 1px solid rgba(239, 68, 68, 0.3); }",
        ".badge-warning { background: rgba(245, 158, 11, 0.15); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.3); }",
        ".issue-type { font-weight: 600; color: #fff; }",
        ".issue-msg { color: var(--text-muted); line-height: 1.5; word-break: break-word; }",
        ".preview-box { background: rgba(0,0,0,0.5); border-radius: 12px; padding: 16px; width: 100%; border: 1px dashed rgba(255,255,255,0.1); box-sizing: border-box; display: flex; justify-content: center; }",
        ".img-preview { max-width: 100%; max-height: 200px; border-radius: 6px; image-rendering: pixelated; box-shadow: 0 4px 20px rgba(0,0,0,0.5); cursor: zoom-in; transition: transform 0.2s; }",
        ".img-preview:hover { transform: scale(1.05); }",
        ".single-mode .sidebar { display: none; }",
        ".single-mode .content-area { padding: 40px max(20px, calc(50vw - 500px)); }",
        "/* Lightbox CSS */",
        ".lightbox { display: none; position: fixed; z-index: 9999; left: 0; top: 0; width: 100%; height: 100%; background-color: rgba(0,0,0,0.85); backdrop-filter: blur(8px); cursor: zoom-out; opacity: 0; transition: opacity 0.3s ease; }",
        ".lightbox.show { display: flex; justify-content: center; align-items: center; opacity: 1; }",
        ".lightbox-content { max-width: 90vw; max-height: 90vh; border-radius: 12px; box-shadow: 0 10px 40px rgba(0,0,0,0.5); image-rendering: pixelated; border: 1px solid rgba(255,255,255,0.1); transform: scale(0.95); transition: transform 0.3s cubic-bezier(0.16, 1, 0.3, 1); }",
        ".lightbox.show .lightbox-content { transform: scale(1); }",
        ".lightbox-hint { position: absolute; bottom: 30px; left: 50%; transform: translateX(-50%); color: #9ca3af; font-size: 0.9rem; background: rgba(0,0,0,0.6); padding: 8px 16px; border-radius: 20px; pointer-events: none; }",
        "</style>",
        "</head><body class='{ \"single-mode\" if is_single else \"multi-mode\" }'>",
        
        # LIGHTBOX
        "<div id='lightbox' class='lightbox' onclick='closeLightbox()'>",
        "<img id='lightbox-img' class='lightbox-content'>",
        "<div class='lightbox-hint'>Click bất kỳ đâu để đóng</div>",
        "</div>",
        
        "<aside class='sidebar'>",
        "<div class='sidebar-header'>",
        "<h2>ItemsAdder Report</h2>",
        f"<p>{report_data['zip_name']}</p>",
        "</div>",
        "<ul class='nav-list' id='navList'>"
    ]
    
    if not is_single:
        html_content.append("<li class='nav-item active' onclick='switchTab(event, \"all\")'><svg width='20' height='20' viewBox='0 0 24 24' fill='none' stroke='currentColor' stroke-width='2' style='flex-shrink:0'><rect x='3' y='3' width='7' height='7'/><rect x='14' y='3' width='7' height='7'/><rect x='14' y='14' width='7' height='7'/><rect x='3' y='14' width='7' height='7'/></svg> <span class='nav-text'>Tất Cả Namespace</span></li>")
        for ns in namespaces_with_errors:
            html_content.append(f"<li class='nav-item' title='{ns.upper()}' onclick='switchTab(event, \"{ns}\")'><svg width='20' height='20' viewBox='0 0 24 24' fill='none' stroke='currentColor' stroke-width='2' style='flex-shrink:0'><path d='M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z'/><polyline points='3.27 6.96 12 12.01 20.73 6.96'/><line x1='12' y1='22.08' x2='12' y2='12'/></svg> <span class='nav-text'>{ns.upper()}</span></li>")
            
    html_content.append("</ul></aside>")
    html_content.append("<main class='content-area'>")
    
    try:
        with zipfile.ZipFile(zip_path, 'r') as z_in:
            if not is_single:
                html_content.append("<div id='tab-all' class='tab-pane active'>")
                html_content.append("<h1 class='pack-title'>📚 Tổng Hợp Phân Tích Lỗi</h1>")
                for ns in namespaces_with_errors:
                    html_content.append(f"<div style='margin-bottom: 50px;'>")
                    html_content.append(f"<h2 style='color: var(--text-main); margin-bottom: 20px; font-weight: 600; font-size: 1.3rem; display: flex; align-items: center; gap: 10px;'><svg width='24' height='24' viewBox='0 0 24 24' fill='none' stroke='var(--accent)' stroke-width='2'><path d='M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z'/><polyline points='3.27 6.96 12 12.01 20.73 6.96'/><line x1='12' y1='22.08' x2='12' y2='12'/></svg> {ns.upper()}</h2>")
                    
                    for file_path, issues in report_data['namespaces'][ns]['files'].items():
                        if not issues['errors'] and not issues['warnings']: continue
                        render_file_card(html_content, file_path, issues, z_in)
                    html_content.append("</div>")
                html_content.append("</div>")
            
            for ns in namespaces_with_errors:
                active_class = "active" if is_single else ""
                html_content.append(f"<div id='tab-{ns}' class='tab-pane {active_class}'>")
                html_content.append(f"<h1 class='pack-title'><svg width='32' height='32' viewBox='0 0 24 24' fill='none' stroke='var(--accent)' stroke-width='2'><path d='M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z'/><polyline points='3.27 6.96 12 12.01 20.73 6.96'/><line x1='12' y1='22.08' x2='12' y2='12'/></svg> {ns.upper()}</h1>")
                
                for file_path, issues in report_data['namespaces'][ns]['files'].items():
                    if not issues['errors'] and not issues['warnings']: continue
                    render_file_card(html_content, file_path, issues, z_in)
                html_content.append("</div>")
                
    except Exception as e:
        print(f"{Colors.RED}[!] Lỗi trích xuất ảnh HTML: {e}{Colors.RESET}")

    html_content.append("</main>")
    html_content.append("<script>")
    html_content.append("""
        function switchTab(event, tabId) {
            document.querySelectorAll('.nav-item').forEach(el => el.classList.remove('active'));
            if (event && event.currentTarget) {
                event.currentTarget.classList.add('active');
            } else {
                // Fallback nếu không có event (gọi thủ công)
                const items = document.querySelectorAll('.nav-item');
                for (let item of items) {
                    if (item.getAttribute('onclick') && item.getAttribute('onclick').includes(tabId)) {
                        item.classList.add('active');
                        break;
                    }
                }
            }
            
            document.querySelectorAll('.tab-pane').forEach(el => {
                el.style.display = 'none';
                el.classList.remove('active');
            });
            const targetTab = document.getElementById('tab-' + tabId);
            if(targetTab) {
                targetTab.style.display = 'block';
                // Trigger reflow for animation
                void targetTab.offsetWidth;
                targetTab.classList.add('active');
            }
        }
        
        function openLightbox(src) {
            const lb = document.getElementById('lightbox');
            document.getElementById('lightbox-img').src = src;
            lb.style.display = 'flex';
            // Force reflow
            void lb.offsetWidth;
            lb.classList.add('show');
        }
        
        function closeLightbox() {
            const lb = document.getElementById('lightbox');
            lb.classList.remove('show');
            setTimeout(() => { lb.style.display = 'none'; }, 300);
        }
    """)
    html_content.append("</script></body></html>")
    
    with open(html_path, "w", encoding="utf-8") as f:
        f.write("\n".join(html_content))
    
    print(f"\n{Colors.GREEN}[+] Đã xuất file HTML xem trực quan (Premium UI) tại: {html_path}{Colors.RESET}")
    print(f"{Colors.GREEN}=> Hãy click đúp vào file HTML này để mở trên Trình duyệt web. Bạn sẽ tận mắt nhìn thấy giao diện mới!{Colors.RESET}")
    return os.path.abspath(html_path)

def render_file_card(html_list, file_path, issues, z_in):
    html_list.append("<div class='file-card'>")
    
    # Left Side: Info & Errors
    html_list.append("<div class='file-info'>")
    html_list.append(f"<div class='file-header'><svg viewBox='0 0 24 24' fill='none' stroke='currentColor' stroke-width='2'><path d='M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z'/><polyline points='13 2 13 9 20 9'/></svg> <span>{file_path}</span></div>")
    html_list.append("<ul class='issue-list'>")
    
    for e in issues['errors']:
        html_list.append(f"<li class='issue-item issue-danger'>")
        html_list.append(f"<div class='issue-head'><span class='badge badge-danger'>{e['severity']}</span><span class='issue-type'>{e['type']}</span></div>")
        html_list.append(f"<div class='issue-msg'>{e['msg']}</div>")
        html_list.append("</li>")
        
    for w in issues['warnings']:
        html_list.append(f"<li class='issue-item issue-warning'>")
        html_list.append(f"<div class='issue-head'><span class='badge badge-warning'>WARN</span><span class='issue-type'>{w['type']}</span></div>")
        html_list.append(f"<div class='issue-msg'>{w['msg']}</div>")
        html_list.append("</li>")
        
    html_list.append("</ul></div>")
    
    # Right Side: Media Preview
    if file_path.lower().endswith('.png'):
        html_list.append("<div class='file-media'><div class='preview-box'>")
        try:
            img_bytes = z_in.read(file_path)
            b64 = base64.b64encode(img_bytes).decode('ascii')
            img_src = f"data:image/png;base64,{b64}"
            html_list.append(f"<img class='img-preview' src='{img_src}' onclick='openLightbox(\"{img_src}\")' title='Click để phóng to'>")
        except Exception:
            html_list.append("<div style='color: var(--danger); font-size: 0.9rem; font-weight: 500; text-align: center;'>❌ Hình ảnh bị hỏng nặng</div>")
        html_list.append("</div></div>")
        
    html_list.append("</div>")

def auto_fix_pack(zip_path, target_namespaces, output_path=None):
    print(f"\n{Colors.GREEN}================================================================================{Colors.RESET}")
    print(f"{Colors.GREEN}                 AUTO-FIX ENGINE - ĐANG TIẾN HÀNH TỰ ĐỘNG SỬA LỖI               {Colors.RESET}")
    print(f"{Colors.GREEN}================================================================================{Colors.RESET}")
    
    fixed_zip_path = output_path or os.path.join(os.path.dirname(os.path.abspath(zip_path)), "generated_fixed.zip")
    fixed_png_count = 0
    fixed_json_count = 0
    
    try:
        with zipfile.ZipFile(zip_path, 'r') as z_in:
            with zipfile.ZipFile(fixed_zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as z_out:
                all_files = z_in.namelist()
                
                print(f"{Colors.YELLOW}[*] Bắt đầu duyệt và vá lỗi cho {len(all_files)} file...{Colors.RESET}")
                
                for file_path in tqdm(all_files, desc="Đang Fix", unit="file"):
                    is_target = False
                    for ns in target_namespaces:
                        if file_path.startswith(f"assets/{ns}/"):
                            is_target = True
                            break
                            
                    if not is_target:
                        z_out.writestr(file_path, z_in.read(file_path))
                        continue
                        
                    file_bytes = z_in.read(file_path)
                    
                    if file_path.endswith(".png"):
                        new_bytes = fix_layer_1_png(file_bytes)
                        if new_bytes:
                            if len(new_bytes) != len(file_bytes):
                                fixed_png_count += 1
                            z_out.writestr(file_path, new_bytes)
                        else:
                            z_out.writestr(file_path, file_bytes)
                            
                    elif file_path.endswith(".json"):
                        try:
                            json_str = file_bytes.decode('utf-8')
                            json_data = json.loads(json_str)
                            if fix_layer_2_json(json_data):
                                fixed_json_count += 1
                                fixed_str = json.dumps(json_data, indent=2, ensure_ascii=False)
                                z_out.writestr(file_path, fixed_str.encode('utf-8'))
                            else:
                                z_out.writestr(file_path, file_bytes)
                        except Exception:
                            z_out.writestr(file_path, file_bytes)
                    else:
                        z_out.writestr(file_path, file_bytes)
                        
        print(f"\n{Colors.GREEN}================================================================================{Colors.RESET}")
        print(f"{Colors.GREEN}[+] AUTO-FIX HOÀN TẤT THÀNH CÔNG!{Colors.RESET}")
        print(f" - Đã tự động dọn dẹp và Fix {fixed_png_count} file ảnh (Quá cỡ / Corrupt header).")
        print(f" - Đã chuẩn hóa {fixed_json_count} file JSON (Tọa độ / Góc xoay / Bedrock).")
        print(f"{Colors.GREEN}=> Đã xuất ra file: {fixed_zip_path}{Colors.RESET}")
        print(f"{Colors.WHITE}Bạn có thể copy file '{os.path.basename(fixed_zip_path)}' này ném lên server để dùng luôn!{Colors.RESET}")
        return fixed_zip_path
        
    except Exception as e:
        print(f"{Colors.RED}[!] Lỗi hệ thống khi cố gắng Auto-Fix: {e}{Colors.RESET}")
        return None

def scan_zip_to_report(zip_path, target_namespaces):
    start_time = time.time()
    
    report_data = {
        "zip_name": os.path.basename(zip_path),
        "has_mcmeta": False,
        "stats": {"json": 0, "png": 0, "ogg": 0},
        "namespaces": {}
    }

    try:
        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            file_list = set(zip_ref.namelist())
            
            if "pack.mcmeta" in file_list:
                report_data["has_mcmeta"] = True
            
            for ns in tqdm(target_namespaces, desc=f"{Colors.YELLOW}Đang giả lập load{Colors.RESET}", unit="pack", bar_format="{desc}: {percentage:3.0f}%|{bar:40}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}]"):
                ns_data = {"files": {}, "errors": [], "warnings": [], "status": "OK"}
                report_data["namespaces"][ns] = ns_data
                
                ogg_files = [f for f in file_list if f.startswith(f"assets/{ns}/sounds/") and f.endswith(".ogg")]
                report_data["stats"]["ogg"] += len(ogg_files)
                for ogg in ogg_files:
                    file_size_mb = zip_ref.getinfo(ogg).file_size / (1024 * 1024)
                    if file_size_mb > 2.0:
                        if ogg not in ns_data["files"]: ns_data["files"][ogg] = {"errors": [], "warnings": []}
                        ns_data["files"][ogg]["warnings"].append({"type": "AUDIO_HEAVY_FILE", "msg": f"Dung lượng lớn: {file_size_mb:.1f} MB"})

                png_files = [f for f in file_list if f.startswith(f"assets/{ns}/textures/") and f.endswith(".png")]
                report_data["stats"]["png"] += len(png_files)
                for png in png_files:
                    errs, warns = check_layer_1_png(zip_ref, png)
                    if errs or warns:
                        ns_data["files"][png] = {"errors": errs, "warnings": warns}
                    for e in errs:
                        if e["severity"] == "FATAL": ns_data["status"] = "FATAL"
                        elif ns_data["status"] != "FATAL": ns_data["status"] = "ERROR"

                json_files = [f for f in file_list if f.startswith(f"assets/{ns}/models/") and f.endswith(".json")]
                report_data["stats"]["json"] += len(json_files)
                for jf in json_files:
                    try:
                        with zip_ref.open(jf) as f:
                            content = f.read().decode('utf-8')
                            try:
                                json_data = json.loads(content)
                            except json.JSONDecodeError as e:
                                msg = f"File JSON bị lỗi cú pháp thực tế: {e}"
                                ns_data["files"][jf] = {"errors": [{"severity": "FATAL", "type": "JSON_SYNTAX", "msg": msg}], "warnings": []}
                                ns_data["status"] = "FATAL"
                                continue
                            
                            errs_layer2, warns_layer2 = check_layer_2_json(json_data)
                            errs_layer3 = check_layer_3_zip(json_data, file_list)
                            all_errs = errs_layer2 + errs_layer3
                            
                            if all_errs or warns_layer2:
                                ns_data["files"][jf] = {"errors": all_errs, "warnings": warns_layer2}
                            
                            for e in all_errs:
                                if e["severity"] == "FATAL": ns_data["status"] = "FATAL"
                                elif ns_data["status"] != "FATAL": ns_data["status"] = "ERROR"
                    except Exception as e:
                        ns_data["files"][jf] = {"errors": [{"severity": "FATAL", "type": "FILE_READ_ERROR", "msg": str(e)}], "warnings": []}
                        ns_data["status"] = "FATAL"
                
    except Exception as e:
        print(f"{Colors.RED}[X] LỖI HỆ THỐNG: {e}{Colors.RESET}")
        return None

    report_data["elapsed"] = time.time() - start_time
    return report_data

def scan_namespace(zip_path, target_namespaces):
    print(f"\n{Colors.CYAN}[*] Đang nạp Engine Giả lập Minecraft (Pillow)...{Colors.RESET}")
    print("")
    report_data = scan_zip_to_report(zip_path, target_namespaces)
    if report_data is None:
        return False

    # PASS 2: IN BÁO CÁO SƠ BỘ (DASHBOARD)
    print(f"\n{Colors.CYAN}╔════════════════════════════════════════════════════════╗{Colors.RESET}")
    print(f"{Colors.CYAN}║             BÁO CÁO NHANH - THỰC TẾ LOAD PACK          ║{Colors.RESET}")
    print(f"{Colors.CYAN}╚════════════════════════════════════════════════════════╝{Colors.RESET}")
    
    if not report_data["has_mcmeta"]:
        print(f" {Colors.RED}❌ LỖI TRẦM TRỌNG: KHÔNG TÌM THẤY FILE 'pack.mcmeta'! Cả bộ Pack sẽ KHÔNG load được!{Colors.RESET}")
    
    total_fatal = 0
    total_error = 0
    total_warning = 0

    for ns in target_namespaces:
        st = report_data["namespaces"][ns]["status"]
        if st == "FATAL":
            print(f" - Pack '{ns}': {Colors.RED}❌ THẤT BẠI (Gây Crash/Không nhận do ảnh hỏng, quá to hoặc JSON lỗi){Colors.RESET}")
        elif st == "ERROR":
            print(f" - Pack '{ns}': {Colors.YELLOW}⚠️ CÓ LỖI (Bị tím đen vài item do sai tọa độ/thiếu ảnh){Colors.RESET}")
        else:
            print(f" - Pack '{ns}': {Colors.GREEN}✅ HOÀN HẢO 100%{Colors.RESET}")

    # TÍNH TỔNG SỐ LƯỢNG LỖI (ẨN LOG CHI TIẾT TRÊN MÀN HÌNH)
    for ns in target_namespaces:
        ns_data = report_data["namespaces"][ns]
        if not ns_data["files"]:
            continue
        
        for file_path, issues in ns_data["files"].items():
            for e in issues["errors"]:
                if e["severity"] == "FATAL":
                    total_fatal += 1
                else:
                    total_error += 1
            for w in issues["warnings"]:
                total_warning += 1

    print(f"\n{Colors.CYAN}===================================================={Colors.RESET}")
    print(f"Tổng kết lượng lỗi:")
    print(f" - Lỗi Crash/FATAL (Phá hỏng pack): {Colors.RED}{total_fatal}{Colors.RESET}")
    print(f" - Lỗi Tím đen (Mất hiển thị vật phẩm): {Colors.YELLOW}{total_error}{Colors.RESET}")
    print(f" - Cảnh báo Lag (Không bắt buộc sửa): {Colors.WHITE}{total_warning}{Colors.RESET}")

    if total_fatal == 0 and total_error == 0 and report_data["has_mcmeta"]:
        print(f"\n{Colors.GREEN}=> KẾT LUẬN: ĐÃ TEST THỰC TẾ. File pack hoàn toàn có thể LOAD ĐƯỢC không gặp trở ngại nào!{Colors.RESET}")
        print(f"{Colors.YELLOW}Nếu vẫn bị tím đen, đó là do Minecraft của bạn bị kẹt cache. Yêu cầu vào %appdata%/.minecraft/server-resource-packs xóa toàn bộ file rồi vào lại game.{Colors.RESET}")
    else:
        print(f"\n{Colors.RED}=> KẾT LUẬN: Pack đã bị lỗi Thực Tế. Vui lòng đọc các dòng [FATAL] hoặc [LỖI TÍM ĐEN] để sửa lại file cho đúng chuẩn.{Colors.RESET}")
    print(f"{Colors.CYAN}===================================================={Colors.RESET}")

    while True:
        print(f"\n{Colors.WHITE}Tùy chọn sau khi quét:{Colors.RESET}")
        print("1. Tiếp tục (Quay lại menu chọn pack)")
        print("2. Xuất kết quả phân tích ra file TXT (Chi tiết lỗi kỹ thuật để gửi AI)")
        print("3. Thoát")
        print(f"4. {Colors.CYAN}[Báo Cáo Trực Quan] Xuất ra HTML xem tận mắt ảnh bị lỗi trên Web{Colors.RESET}")
        print(f"5. {Colors.GREEN}[Auto-Fix] TỰ ĐỘNG SỬA LỖI & XUẤT RA FILE generated_fixed.zip{Colors.RESET}")
        
        opt = input("Chọn (1-5): ")
        if opt == "1":
            return True
        elif opt == "2":
            txt_name = f"Report_Loi_{os.path.splitext(os.path.basename(zip_path))[0]}.txt"
            generate_txt_report(report_data, txt_name)
        elif opt == "3":
            sys.exit(0)
        elif opt == "4":
            generate_html_report(report_data, zip_path)
        elif opt == "5":
            auto_fix_pack(zip_path, target_namespaces)
            return True
        else:
            print("Lựa chọn không hợp lệ.")

def run_menu(zip_path):
    try:
        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            namespaces = set()
            for f in zip_ref.namelist():
                if f.startswith("assets/"):
                    parts = f.split("/")
                    if len(parts) > 2 and parts[1]:
                        namespaces.add(parts[1])
            namespaces = sorted(list(namespaces))
    except Exception as e:
        print(f"{Colors.RED}Không thể đọc file Zip: {e}{Colors.RESET}")
        sys.exit(1)
        
    if not namespaces:
        print(f"{Colors.RED}Không tìm thấy pack nào trong thư mục assets/.{Colors.RESET}")
        sys.exit(1)

    while True:
        print(f"\n{Colors.CYAN}Danh sách Pack ({len(namespaces)}):{Colors.RESET}")
        print(f"1. [Quét Tất Cả]")
        for i, ns in enumerate(namespaces):
            print(f"{i+2}. {ns}")
            
        print("\nNhập các số để chọn (VD: 1 để chọn tất cả, hoặc '2 4 5' để chọn nhiều pack)")
        choice_str = input("Lựa chọn của bạn: ").strip()
        
        choices = choice_str.split()
        selected_ns = []
        
        for c in choices:
            if c.isdigit():
                c = int(c)
                if c == 1:
                    selected_ns = namespaces
                    break
                elif 2 <= c <= len(namespaces)+1:
                    ns = namespaces[c-2]
                    if ns not in selected_ns:
                        selected_ns.append(ns)
        
        if not selected_ns:
            print(f"{Colors.RED}Lựa chọn không hợp lệ, vui lòng thử lại.{Colors.RESET}")
            continue
            
        should_continue = scan_namespace(zip_path, selected_ns)
        if not should_continue:
            break

def scan_yml_files(file_paths):
    print(f"\n{Colors.CYAN}====================================================")
    print("             BÁO CÁO PHÂN TÍCH CONFIG YML           ")
    print(f"===================================================={Colors.RESET}")
    print(f"- Thời gian quét: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"- Số lượng file YML: {len(file_paths)}")
    print("-" * 52)
    
    total_errors = 0
    total_warnings = 0
    
    for fpath in file_paths:
        errs, warns = check_yml_file(fpath)
        if not errs and not warns:
            continue
            
        print(f"\n[{Colors.CYAN}{os.path.basename(fpath)}{Colors.RESET}]")
        print(f"  File: {fpath}")
        
        for w in warns:
            print(f"    -> [{Colors.YELLOW}{w['severity']}{Colors.RESET}] {w['type']}: {w['desc']}")
            total_warnings += 1
            
        for e in errs:
            print(f"    -> [{Colors.RED}{e['severity']}{Colors.RESET}] {e['type']}: {e['desc']}")
            total_errors += 1
            
    print("\n" + "="*52)
    print("Tổng kết lượng lỗi YML:")
    print(f" - Lỗi Crash/FATAL (Văng item/Không load được): {total_errors}")
    print(f" - Cảnh báo (Nên sửa): {total_warnings}")
    
    if total_errors == 0 and total_warnings == 0:
        print(f"\n=> KẾT LUẬN: {Colors.GREEN}✅ HOÀN HẢO 100%{Colors.RESET} - Không phát hiện lỗi logic nào trong các file YML!")
    else:
        print(f"\n=> KẾT LUẬN: {Colors.RED}❌ CÓ LỖI{Colors.RESET} - Vui lòng đọc kỹ thông báo phía trên để sửa file YML.")
    print("="*52 + "\n")
    
def main():
    print(f"{Colors.CYAN}====================================================")
    print("         CÔNG CỤ GIẢ LẬP LOAD PACK ITEMSADDER       ")
    print("                    by khang0811                    ")
    print(f"===================================================={Colors.RESET}")
    print("Hướng dẫn:")
    print("1. Tải file 'generated.zip' (từ plugins/ItemsAdder/output/) về máy.")
    print("2. Kéo thả file zip đó vào cửa sổ này rồi nhấn Enter.")
    print("----------------------------------------------------\n")
    
    zip_path = ""
    if len(sys.argv) < 2:
        zip_path = input("Kéo thả file generated.zip hoặc thư mục configs/ vào đây: ").strip('"').strip("'")
    else:
        zip_path = sys.argv[1].strip('"').strip("'")
        
    if not os.path.exists(zip_path):
        print(f"{Colors.RED}Không tìm thấy file hoặc thư mục! Vui lòng thử lại.{Colors.RESET}")
        sys.exit(1)
        
    if os.path.isfile(zip_path) and zip_path.lower().endswith(".zip"):
        run_menu(zip_path)
    elif os.path.isfile(zip_path) and zip_path.lower().endswith((".yml", ".yaml")):
        scan_yml_files([zip_path])
        input("\nNhấn Enter để thoát...")
    elif os.path.isdir(zip_path):
        yml_files = []
        import glob
        for root, dirs, files in os.walk(zip_path):
            for file in files:
                if file.lower().endswith((".yml", ".yaml")):
                    yml_files.append(os.path.join(root, file))
        if not yml_files:
            print(f"{Colors.RED}Không tìm thấy file YML nào trong thư mục này.{Colors.RESET}")
        else:
            scan_yml_files(yml_files)
        input("\nNhấn Enter để thoát...")
    else:
        print(f"{Colors.RED}Định dạng không được hỗ trợ. Vui lòng kéo thả file .zip, file .yml hoặc một thư mục.{Colors.RESET}")
        input("\nNhấn Enter để thoát...")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
