import argparse
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import threading
import webbrowser
import zipfile
from pathlib import Path

_HAS_CONSOLE = (sys.stdout is not None and sys.stderr is not None and sys.stdin is not None)

if os.name == "nt" and sys.stdout is not None and hasattr(sys.stdout, "isatty") and sys.stdout.isatty():
    os.system("")


def ensure_std_streams():
    """Ensure sys.stdout/sys.stderr are writable even under Windows pythonw.exe."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


ensure_std_streams()

try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

import auto_fixer
import bbmodel_to_ia as bb
import checker

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

# Neutral Windows 11 / Blockbench-style dark graphite palette
PALETTE = {
    "bg": "#191919",
    "sidebar": "#202020",
    "panel": "#252525",
    "input": "#1c1c1c",
    "log_bg": "#141414",
    "border": "#333333",
    "border_focus": "#3b82f6",
    "primary": "#238636",
    "primary_hover": "#2ea043",
    "secondary": "#2d2d2d",
    "secondary_hover": "#383838",
    "text": "#ebebeb",
    "muted": "#9a9a9a",
    "ok": "#3fb950",
    "warn": "#d29922",
    "err": "#f85149",
    "accent": "#58a6ff",
    "btn_text": "#ffffff",
}


def strip_ansi(text):
    return ANSI_RE.sub("", text or "")


def enable_windows_dpi_awareness():
    """Enable Per-Monitor DPI awareness on Windows before creating Tk root."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        shcore = getattr(ctypes.windll, "shcore", None)
        if shcore is not None:
            for level in (2, 1):
                try:
                    shcore.SetProcessDpiAwareness(level)
                    return True
                except Exception:
                    pass
        ctypes.windll.user32.SetProcessDPIAware()
        return True
    except Exception:
        return False


def apply_windows_dark_titlebar(root):
    """Enable native Windows 10/11 dark titlebar via DwmSetWindowAttribute."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        dark = ctypes.c_int(1)
        for attr in (20, 19):
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(dark), ctypes.sizeof(dark)
            )
            if res == 0:
                return True
    except Exception:
        pass
    return False


def parse_cli_args(argv=None):
    parser = argparse.ArgumentParser(description="ItemsAdder Tool")
    parser.add_argument("positional_file", nargs="?", help="File kéo thả vào (.bbmodel, .zip, .yml, thư mục)")
    parser.add_argument(
        "--tab",
        choices=("create", "checker", "autofix"),
        default=None,
        help="Chọn mục mở sẵn",
    )
    parser.add_argument("--file", default=None, help="Đường dẫn file/thư mục điền sẵn")
    parser.add_argument("--cli", action="store_true", help="Chạy ở chế độ dòng lệnh (CLI)")
    args = parser.parse_args(argv)

    target_file = args.file or args.positional_file
    if target_file:
        target_file = target_file.strip().strip('"').strip("'")

    tab = args.tab
    if tab is None:
        if target_file:
            low = target_file.lower()
            if low.endswith(".zip") or low.endswith((".yml", ".yaml")) or os.path.isdir(target_file):
                tab = "checker"
            else:
                tab = "create"
        else:
            tab = "create"

    args.tab = tab
    args.file = target_file
    return args


def list_zip_namespaces(zip_path):
    if not zip_path or not os.path.isfile(zip_path):
        return []
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            namespaces = set()
            for name in zf.namelist():
                if name.startswith("assets/"):
                    parts = name.split("/")
                    if len(parts) > 2 and parts[1]:
                        namespaces.add(parts[1])
            return sorted(namespaces)
    except Exception:
        return []


def _emit_log(log_fn, text, level="info"):
    clean = strip_ansi(text)
    if not clean:
        return
    if log_fn is not None:
        for line in clean.splitlines():
            stripped = line.strip()
            if stripped and set(stripped) != {"="}:
                log_fn(line.rstrip(), level)
    else:
        print(clean)


class _LogStream(io.TextIOBase):
    def __init__(self, log_fn):
        self._log_fn = log_fn
        self._buf = ""

    def write(self, s):
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            clean = strip_ansi(line).rstrip()
            if clean and set(clean.strip()) != {"="}:
                level = "info"
                if "[✓]" in clean or "HOÀN TẤT" in clean or clean.strip().startswith("+"):
                    level = "ok"
                elif "[!]" in clean or "Cảnh báo" in clean or "Lưu ý" in clean:
                    level = "warn"
                elif "LỖI" in clean or "Lỗi" in clean:
                    level = "err"
                self._log_fn(clean, level)
        return len(s)

    def flush(self):
        clean = strip_ansi(self._buf).strip()
        if clean and set(clean) != {"="}:
            self._log_fn(clean, "info")
        self._buf = ""


def run_create_pack_job(
    bbmodel_paths,
    namespace="custom_pack",
    item_name=None,
    sv_version="1.20.4",
    ia_version="4",
    cat_name=None,
    output_dir=None,
    log_fn=None,
):
    if isinstance(bbmodel_paths, (str, Path)):
        raw_path = str(bbmodel_paths).strip().strip('"').strip("'")
        paths = [raw_path] if raw_path else []
    else:
        paths = [str(p).strip().strip('"').strip("'") for p in bbmodel_paths if str(p).strip()]

    if not paths:
        _emit_log(log_fn, "[!] Chưa chọn file .bbmodel nào.", "err")
        return 0, 0, []

    is_batch = len(paths) > 1
    success_count = 0
    fail_count = 0
    output_dirs = []

    ns_clean = bb.sanitize_identifier(namespace, "custom_pack")
    cat_clean = bb.sanitize_identifier(cat_name, "custom_category") if cat_name else None

    for p in paths:
        src = Path(p)
        cur_item = (
            bb.sanitize_identifier(src.stem, "custom_item")
            if (is_batch or not item_name)
            else bb.sanitize_identifier(item_name, "custom_item")
        )
        if output_dir:
            target_out = Path(output_dir) / f"ItemsAdder_Output_{cur_item}" if is_batch else Path(output_dir)
        else:
            target_out = src.parent / f"ItemsAdder_Output_{cur_item}"

        if log_fn is not None:
            stream = _LogStream(log_fn)
            with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
                ok = bb.convert_bbmodel_to_ia(
                    str(src),
                    ns_clean,
                    cur_item,
                    sv_version or "1.20.4",
                    ia_version or "4",
                    cat_clean,
                    str(target_out),
                )
            stream.flush()
        else:
            ok = bb.convert_bbmodel_to_ia(
                str(src),
                ns_clean,
                cur_item,
                sv_version or "1.20.4",
                ia_version or "4",
                cat_clean,
                str(target_out),
            )

        if ok:
            success_count += 1
            output_dirs.append(str(target_out.resolve()))
        else:
            fail_count += 1

    return success_count, fail_count, output_dirs


def run_checker_job(target_path, selected_namespaces=None, export_html=False, log_fn=None):
    target = Path(str(target_path).strip().strip('"').strip("'"))
    if not target.exists():
        _emit_log(log_fn, f"[!] Không tìm thấy đường dẫn: {target}", "err")
        return 1, 0, None

    if target.is_file() and target.suffix.lower() == ".zip":
        namespaces = list(selected_namespaces) if selected_namespaces else list_zip_namespaces(str(target))
        if not namespaces:
            _emit_log(log_fn, "[!] Không tìm thấy namespace nào trong assets/ của file ZIP.", "err")
            return 1, 0, None

        _emit_log(log_fn, f"Đang kiểm tra {len(namespaces)} pack trong {target.name}...", "info")
        report_data = checker.scan_zip_to_report(str(target), namespaces)
        if report_data is None:
            _emit_log(log_fn, "[!] Không thể đọc hoặc phân tích file ZIP.", "err")
            return 1, 0, None

        total_errors = 0
        total_warnings = 0
        if not report_data.get("has_mcmeta"):
            total_errors += 1
            _emit_log(log_fn, "[FATAL] Thiếu file pack.mcmeta ở gốc ZIP!", "err")

        for ns in namespaces:
            ns_data = report_data["namespaces"].get(ns, {})
            status = ns_data.get("status", "OK")
            files_map = ns_data.get("files", {})
            ns_err = sum(len(v.get("errors", [])) for v in files_map.values())
            ns_warn = sum(len(v.get("warnings", [])) for v in files_map.values())
            total_errors += ns_err
            total_warnings += ns_warn

            lvl = "ok" if status == "OK" and ns_warn == 0 else ("warn" if ns_err == 0 else "err")
            _emit_log(log_fn, f" - Pack '{ns}': {status} ({ns_err} lỗi, {ns_warn} cảnh báo)", lvl)
            for fpath, issues in files_map.items():
                for err in issues.get("errors", []):
                    _emit_log(log_fn, f"   [ERROR] {fpath}: {err.get('msg', '')}", "err")
                for warn in issues.get("warnings", []):
                    _emit_log(log_fn, f"   [WARN]  {fpath}: {warn.get('msg', '')}", "warn")

        report_path = None
        if export_html and (total_errors > 0 or total_warnings > 0):
            report_path = checker.generate_html_report(report_data, str(target))
            if report_path:
                _emit_log(log_fn, f"Đã xuất báo cáo HTML: {report_path}", "ok")
        elif export_html:
            _emit_log(log_fn, "Pack không có lỗi nào nên không cần xuất HTML.", "ok")

        if total_errors == 0 and total_warnings == 0:
            _emit_log(log_fn, "Kết luận: Pack hợp lệ 100%.", "ok")
        return total_errors, total_warnings, report_path

    yml_files = []
    if target.is_file() and target.suffix.lower() in (".yml", ".yaml"):
        yml_files = [str(target)]
    elif target.is_dir():
        for root, _, files in os.walk(target):
            for fname in files:
                if fname.lower().endswith((".yml", ".yaml")):
                    yml_files.append(os.path.join(root, fname))
    else:
        _emit_log(log_fn, "[!] Chỉ hỗ trợ kiểm tra file .zip, .yml/.yaml hoặc thư mục configs.", "err")
        return 1, 0, None

    if not yml_files:
        _emit_log(log_fn, "Không tìm thấy file YML nào để kiểm tra.", "warn")
        return 0, 0, None

    total_errors = 0
    total_warnings = 0
    for yf in yml_files:
        errs, warns = checker.check_yml_file(yf)
        total_errors += len(errs)
        total_warnings += len(warns)
        for e in errs:
            _emit_log(log_fn, f"[ERROR] {os.path.basename(yf)}: {e.get('desc', '')}", "err")
        for w in warns:
            _emit_log(log_fn, f"[WARN]  {os.path.basename(yf)}: {w.get('desc', '')}", "warn")

    if total_errors == 0 and total_warnings == 0:
        _emit_log(log_fn, f"Đã quét {len(yml_files)} file YML — Hợp lệ 100%.", "ok")
    else:
        _emit_log(log_fn, f"Quét {len(yml_files)} file YML: {total_errors} lỗi, {total_warnings} cảnh báo.", "warn")
    return total_errors, total_warnings, None


def run_autofix_job(zip_path, log_fn=None):
    src = Path(str(zip_path).strip().strip('"').strip("'"))
    if not src.is_file() or src.suffix.lower() != ".zip":
        _emit_log(log_fn, f"[!] File không hợp lệ hoặc không phải .zip: {zip_path}", "err")
        return None, 0, 0

    fixed_zip = src.parent / f"{src.stem}_FIXED.zip"
    fixed_json_count = 0
    fixed_png_count = 0

    _emit_log(log_fn, f"Đang sửa lỗi cho: {src.name}", "info")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        with zipfile.ZipFile(src, "r") as zf:
            zf.extractall(tmp_dir)

        for root, _, files in os.walk(tmp_dir):
            for fname in files:
                fpath = Path(root) / fname
                rel = fpath.relative_to(tmp_dir)
                low = fname.lower()
                if low.endswith(".json"):
                    fixed, msg = auto_fixer.fix_json_model(str(fpath))
                    if fixed:
                        fixed_json_count += 1
                        _emit_log(log_fn, f"[JSON] {rel}: {msg}", "ok")
                elif low.endswith(".png"):
                    fixed, msg = auto_fixer.fix_image(str(fpath))
                    if fixed:
                        fixed_png_count += 1
                        _emit_log(log_fn, f"[PNG]  {rel}: {msg}", "warn")

        with zipfile.ZipFile(fixed_zip, "w", zipfile.ZIP_DEFLATED) as zout:
            for root, _, files in os.walk(tmp_dir):
                for fname in files:
                    full = Path(root) / fname
                    zout.write(full, str(full.relative_to(tmp_dir)))

    _emit_log(
        log_fn,
        f"Hoàn tất: đã sửa {fixed_json_count} JSON, {fixed_png_count} PNG -> {fixed_zip}",
        "ok",
    )
    return str(fixed_zip), fixed_json_count, fixed_png_count


def _open_path_in_os(path):
    target = str(path)
    try:
        if os.name == "nt":
            os.startfile(target)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(["xdg-open", target])
    except Exception:
        pass


# ==============================================================================
# Clean Native High-DPI Dark Tkinter GUI
# ==============================================================================

def _build_app_icon(tk_mod):
    """Create a crisp 32x32 isometric green block icon without external files."""
    icon = tk_mod.PhotoImage(width=32, height=32)
    rows = []
    for y in range(32):
        row = []
        for x in range(32):
            dx = x - 15.5
            if 4 <= y <= 14:
                half_w = (y - 3) * 1.15
                if abs(dx) <= half_w:
                    row.append("#56d364" if abs(dx) < half_w - 1.2 and y > 4 else "#1b4721")
                else:
                    row.append("#191919")
            elif 14 < y <= 27:
                half_w = 13.0 - (y - 14) * 0.45
                if abs(dx) <= half_w:
                    if abs(dx) >= half_w - 1.1 or y == 27:
                        row.append("#1b4721")
                    elif dx < 0:
                        row.append("#2ea043")
                    else:
                        row.append("#238636")
                else:
                    row.append("#191919")
            else:
                row.append("#191919")
        rows.append("{" + " ".join(row) + "}")
    icon.put(" ".join(rows))
    return icon


def launch_gui(initial_tab="create", initial_file=None):
    enable_windows_dpi_awareness()

    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    class ItemsAdderToolApp:
        def __init__(self, root):
            self.root = root
            self.dpi_scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)

            w = self._sc(880)
            h = self._sc(610)
            self.root.title("ItemsAdder Tool — khang0811")
            self.root.geometry(f"{w}x{h}")
            self.root.minsize(self._sc(760), self._sc(520))
            self.root.configure(bg=PALETTE["bg"])

            try:
                self._app_icon = _build_app_icon(tk)
                self.root.iconphoto(True, self._app_icon)
            except Exception:
                self._app_icon = None

            apply_windows_dark_titlebar(self.root)

            self.bbmodel_files = []
            self.last_output_dirs = []
            self.last_fixed_zip = None
            self.ns_vars = {}
            self.nav_items = {}
            self.pages = {}
            self.active_tab = "create"
            self._busy = False

            self._configure_styles()
            self._build_layout()
            self._select_tab(initial_tab if initial_tab in ("create", "checker", "autofix") else "create")

            if initial_file and os.path.exists(initial_file):
                self._apply_initial_file(self.active_tab, initial_file)

        def _sc(self, px):
            return max(1, int(round(px * self.dpi_scale)))

        def _configure_styles(self):
            style = ttk.Style()
            try:
                style.theme_use("clam")
            except Exception:
                pass

            base_font = ("Segoe UI", 10)
            bold_font = ("Segoe UI", 10, "bold")
            title_font = ("Segoe UI", 13, "bold")
            small_font = ("Segoe UI", 9)

            style.configure(".", background=PALETTE["bg"], foreground=PALETTE["text"], font=base_font)
            style.configure("Bg.TFrame", background=PALETTE["bg"])
            style.configure("Panel.TFrame", background=PALETTE["panel"])
            style.configure("Sidebar.TFrame", background=PALETTE["sidebar"])
            style.configure("TLabel", background=PALETTE["panel"], foreground=PALETTE["text"], font=base_font)
            style.configure("PageTitle.TLabel", background=PALETTE["panel"], foreground=PALETTE["text"], font=title_font)
            style.configure("Muted.TLabel", background=PALETTE["panel"], foreground=PALETTE["muted"], font=small_font)
            style.configure("SideTitle.TLabel", background=PALETTE["sidebar"], foreground=PALETTE["text"], font=("Segoe UI", 12, "bold"))
            style.configure("SideSub.TLabel", background=PALETTE["sidebar"], foreground=PALETTE["muted"], font=small_font)
            style.configure("Badge.TLabel", background=PALETTE["secondary"], foreground=PALETTE["text"], padding=(self._sc(8), self._sc(3)), font=small_font)

            style.configure(
                "TEntry",
                fieldbackground=PALETTE["input"],
                foreground=PALETTE["text"],
                insertcolor=PALETTE["text"],
                bordercolor=PALETTE["border"],
                lightcolor=PALETTE["border"],
                darkcolor=PALETTE["border"],
                padding=self._sc(5),
            )
            style.map(
                "TEntry",
                bordercolor=[("focus", PALETTE["border_focus"])],
                lightcolor=[("focus", PALETTE["border_focus"])],
            )
            style.configure(
                "TCombobox",
                fieldbackground=PALETTE["input"],
                background=PALETTE["secondary"],
                foreground=PALETTE["text"],
                arrowcolor=PALETTE["text"],
                bordercolor=PALETTE["border"],
                padding=self._sc(4),
            )
            style.map(
                "TCombobox",
                fieldbackground=[("readonly", PALETTE["input"])],
                selectbackground=[("readonly", PALETTE["input"])],
                selectforeground=[("readonly", PALETTE["text"])],
            )

            style.configure("TCheckbutton", background=PALETTE["panel"], foreground=PALETTE["text"], font=base_font)
            style.map("TCheckbutton", background=[("active", PALETTE["panel"])])

            style.configure(
                "Secondary.TButton",
                background=PALETTE["secondary"],
                foreground=PALETTE["text"],
                bordercolor=PALETTE["border"],
                lightcolor=PALETTE["secondary"],
                darkcolor=PALETTE["secondary"],
                relief="flat",
                padding=(self._sc(11), self._sc(5)),
                font=base_font,
            )
            style.map(
                "Secondary.TButton",
                background=[("active", PALETTE["secondary_hover"]), ("disabled", PALETTE["bg"])],
                foreground=[("disabled", PALETTE["muted"])],
            )

            style.configure(
                "Primary.TButton",
                background=PALETTE["primary"],
                foreground=PALETTE["btn_text"],
                bordercolor=PALETTE["primary"],
                lightcolor=PALETTE["primary"],
                darkcolor=PALETTE["primary"],
                relief="flat",
                font=bold_font,
                padding=(self._sc(15), self._sc(6)),
            )
            style.map(
                "Primary.TButton",
                background=[("active", PALETTE["primary_hover"]), ("disabled", PALETTE["secondary"])],
                foreground=[("disabled", PALETTE["muted"])],
            )

            style.configure(
                "Horizontal.TProgressbar",
                troughcolor=PALETTE["input"],
                background=PALETTE["primary_hover"],
                bordercolor=PALETTE["input"],
                lightcolor=PALETTE["primary_hover"],
                darkcolor=PALETTE["primary_hover"],
                thickness=self._sc(4),
            )

        def _build_layout(self):
            shell = tk.Frame(self.root, bg=PALETTE["bg"])
            shell.pack(fill="both", expand=True)

            # Left Sidebar
            sidebar = tk.Frame(
                shell,
                bg=PALETTE["sidebar"],
                width=self._sc(188),
                highlightthickness=1,
                highlightbackground=PALETTE["border"],
            )
            sidebar.pack(side="left", fill="y")
            sidebar.pack_propagate(False)

            brand = tk.Frame(sidebar, bg=PALETTE["sidebar"], padx=self._sc(14), pady=self._sc(16))
            brand.pack(fill="x")
            tk.Label(
                brand,
                text="ItemsAdder Tool",
                bg=PALETTE["sidebar"],
                fg=PALETTE["text"],
                font=("Segoe UI", 12, "bold"),
                anchor="w",
            ).pack(fill="x")
            tk.Label(
                brand,
                text="by khang0811",
                bg=PALETTE["sidebar"],
                fg=PALETTE["muted"],
                font=("Segoe UI", 9),
                anchor="w",
            ).pack(fill="x", pady=(self._sc(2), 0))

            tk.Frame(sidebar, bg=PALETTE["border"], height=1).pack(fill="x", padx=self._sc(12), pady=(0, self._sc(10)))

            for key, label in (
                ("create", "Tạo Pack"),
                ("checker", "Kiểm tra lỗi"),
                ("autofix", "Auto-Fix ZIP"),
            ):
                row = tk.Frame(sidebar, bg=PALETTE["sidebar"], cursor="hand2")
                row.pack(fill="x", padx=self._sc(8), pady=self._sc(2))
                bar = tk.Frame(row, bg=PALETTE["sidebar"], width=self._sc(3))
                bar.pack(side="left", fill="y")
                btn = tk.Label(
                    row,
                    text=label,
                    bg=PALETTE["sidebar"],
                    fg=PALETTE["muted"],
                    font=("Segoe UI", 10),
                    anchor="w",
                    padx=self._sc(12),
                    pady=self._sc(9),
                )
                btn.pack(side="left", fill="x", expand=True)

                for w in (row, bar, btn):
                    w.bind("<Button-1>", lambda _e, k=key: self._select_tab(k))
                    w.bind("<Enter>", lambda _e, k=key: self._on_nav_hover(k, True))
                    w.bind("<Leave>", lambda _e, k=key: self._on_nav_hover(k, False))
                self.nav_items[key] = (row, bar, btn)

            # Bottom status inside sidebar
            side_foot = tk.Frame(sidebar, bg=PALETTE["sidebar"], padx=self._sc(14), pady=self._sc(12))
            side_foot.pack(side="bottom", fill="x")
            self.lbl_status = tk.Label(
                side_foot,
                text="● Sẵn sàng",
                bg=PALETTE["sidebar"],
                fg=PALETTE["ok"],
                font=("Segoe UI", 9),
                anchor="w",
            )
            self.lbl_status.pack(fill="x")

            # Right Content Area (Top Panel + Bottom Console)
            content = tk.Frame(shell, bg=PALETTE["bg"], padx=self._sc(14), pady=self._sc(14))
            content.pack(side="left", fill="both", expand=True)

            self.page_host = tk.Frame(
                content,
                bg=PALETTE["panel"],
                highlightthickness=1,
                highlightbackground=PALETTE["border"],
            )
            self.page_host.pack(fill="x")

            self.pages["create"] = ttk.Frame(self.page_host, style="Panel.TFrame", padding=self._sc(16))
            self.pages["checker"] = ttk.Frame(self.page_host, style="Panel.TFrame", padding=self._sc(16))
            self.pages["autofix"] = ttk.Frame(self.page_host, style="Panel.TFrame", padding=self._sc(16))

            self._build_create_page(self.pages["create"])
            self._build_checker_page(self.pages["checker"])
            self._build_autofix_page(self.pages["autofix"])

            # Console Panel
            console_box = tk.Frame(
                content,
                bg=PALETTE["panel"],
                highlightthickness=1,
                highlightbackground=PALETTE["border"],
            )
            console_box.pack(fill="both", expand=True, pady=(self._sc(12), 0))

            con_head = tk.Frame(console_box, bg=PALETTE["panel"], padx=self._sc(12), pady=self._sc(7))
            con_head.pack(fill="x")
            tk.Label(
                con_head,
                text="Kết quả",
                bg=PALETTE["panel"],
                fg=PALETTE["text"],
                font=("Segoe UI", 9, "bold"),
            ).pack(side="left")
            self.progress = ttk.Progressbar(con_head, mode="indeterminate", length=self._sc(150))
            self.progress.pack(side="left", padx=self._sc(12))
            ttk.Button(con_head, text="Xóa", style="Secondary.TButton", command=self._clear_log).pack(side="right")

            con_body = tk.Frame(console_box, bg=PALETTE["log_bg"], padx=1, pady=1)
            con_body.pack(fill="both", expand=True, padx=self._sc(10), pady=(0, self._sc(10)))

            self.log_text = tk.Text(
                con_body,
                bg=PALETTE["log_bg"],
                fg=PALETTE["text"],
                insertbackground=PALETTE["text"],
                relief="flat",
                borderwidth=0,
                font=("Consolas", 9),
                wrap="word",
                height=10,
                padx=self._sc(8),
                pady=self._sc(6),
            )
            scroll = ttk.Scrollbar(con_body, command=self.log_text.yview)
            self.log_text.configure(yscrollcommand=scroll.set)
            scroll.pack(side="right", fill="y")
            self.log_text.pack(side="left", fill="both", expand=True)

            self.log_text.tag_configure("info", foreground=PALETTE["text"])
            self.log_text.tag_configure("ok", foreground=PALETTE["ok"])
            self.log_text.tag_configure("warn", foreground=PALETTE["warn"])
            self.log_text.tag_configure("err", foreground=PALETTE["err"])
            self.log_text.tag_configure("accent", foreground=PALETTE["accent"])
            self.log_text.configure(state="disabled")

        def _select_tab(self, key):
            self.active_tab = key
            for k, page in self.pages.items():
                if k == key:
                    page.pack(fill="both", expand=True)
                else:
                    page.pack_forget()

            for k, (row, bar, btn) in self.nav_items.items():
                if k == key:
                    row.configure(bg=PALETTE["secondary"])
                    bar.configure(bg=PALETTE["primary_hover"])
                    btn.configure(bg=PALETTE["secondary"], fg=PALETTE["text"], font=("Segoe UI", 10, "bold"))
                else:
                    row.configure(bg=PALETTE["sidebar"])
                    bar.configure(bg=PALETTE["sidebar"])
                    btn.configure(bg=PALETTE["sidebar"], fg=PALETTE["muted"], font=("Segoe UI", 10))

        def _on_nav_hover(self, key, entering):
            if key == self.active_tab:
                return
            row, bar, btn = self.nav_items[key]
            bg = PALETTE["panel"] if entering else PALETTE["sidebar"]
            fg = PALETTE["text"] if entering else PALETTE["muted"]
            row.configure(bg=bg)
            bar.configure(bg=bg)
            btn.configure(bg=bg, fg=fg)

        # --- Page 1: Create Pack ---
        def _build_create_page(self, f):
            f.columnconfigure(0, weight=1)
            f.columnconfigure(1, weight=1)

            ttk.Label(f, text="Tạo Pack từ BBModel", style="PageTitle.TLabel").grid(
                row=0, column=0, columnspan=2, sticky="w", pady=(0, self._sc(10))
            )

            ttk.Label(f, text="File .bbmodel (chọn file hoặc dán đường dẫn):", style="Muted.TLabel").grid(
                row=1, column=0, columnspan=2, sticky="w", pady=(0, self._sc(3))
            )
            file_row = ttk.Frame(f, style="Panel.TFrame")
            file_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, self._sc(8)))
            file_row.columnconfigure(0, weight=1)

            self.var_bb_display = tk.StringVar(value="")
            self.entry_bb_path = ttk.Entry(file_row, textvariable=self.var_bb_display)
            self.entry_bb_path.grid(row=0, column=0, sticky="ew", padx=(0, self._sc(6)))
            self.entry_bb_path.bind("<FocusOut>", lambda _e: self._sync_single_bbmodel_from_entry())
            self.entry_bb_path.bind("<Return>", lambda _e: self._sync_single_bbmodel_from_entry())

            ttk.Button(file_row, text="Chọn file", style="Secondary.TButton", command=self._pick_single_bbmodel).grid(
                row=0, column=1, padx=(0, self._sc(4))
            )
            ttk.Button(file_row, text="Nhiều file", style="Secondary.TButton", command=self._pick_multi_bbmodels).grid(
                row=0, column=2
            )

            # Namespace & Item ID side-by-side
            ttk.Label(f, text="Namespace (Thư mục):", style="Muted.TLabel").grid(row=3, column=0, sticky="w")
            ttk.Label(f, text="Item ID:", style="Muted.TLabel").grid(row=3, column=1, sticky="w", padx=(self._sc(10), 0))

            self.var_namespace = tk.StringVar(value="custom_pack")
            ttk.Entry(f, textvariable=self.var_namespace).grid(
                row=4, column=0, sticky="ew", pady=(self._sc(2), self._sc(8))
            )
            self.var_item_id = tk.StringVar(value="custom_item")
            self.entry_item_id = ttk.Entry(f, textvariable=self.var_item_id)
            self.entry_item_id.grid(
                row=4, column=1, sticky="ew", padx=(self._sc(10), 0), pady=(self._sc(2), self._sc(8))
            )

            # Server & ItemsAdder + Category row
            opts = ttk.Frame(f, style="Panel.TFrame")
            opts.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(0, self._sc(8)))
            opts.columnconfigure(3, weight=1)

            ttk.Label(opts, text="Server:").grid(row=0, column=0, sticky="w")
            self.var_sv = tk.StringVar(value="1.20.4")
            ttk.Combobox(
                opts,
                textvariable=self.var_sv,
                values=("1.20.4", "1.21.1", "1.21.4", "1.21.6", "1.21.8"),
                width=10,
            ).grid(row=0, column=1, padx=(self._sc(6), self._sc(14)))

            ttk.Label(opts, text="ItemsAdder:").grid(row=0, column=2, sticky="w")
            self.var_ia = tk.StringVar(value="4")
            ttk.Combobox(opts, textvariable=self.var_ia, values=("4", "3"), width=5, state="readonly").grid(
                row=0, column=3, sticky="w", padx=(self._sc(6), self._sc(14))
            )

            # Category + Output dir
            cat_row = ttk.Frame(f, style="Panel.TFrame")
            cat_row.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(0, self._sc(8)))
            cat_row.columnconfigure(1, weight=1)
            self.var_use_cat = tk.BooleanVar(value=False)
            ttk.Checkbutton(
                cat_row,
                text="Tạo phân loại (Category):",
                variable=self.var_use_cat,
                command=self._toggle_cat_entry,
            ).grid(row=0, column=0, sticky="w")
            self.var_cat_name = tk.StringVar(value="custom_category")
            self.entry_cat = ttk.Entry(cat_row, textvariable=self.var_cat_name, state="disabled")
            self.entry_cat.grid(row=0, column=1, sticky="ew", padx=(self._sc(8), 0))

            out_row = ttk.Frame(f, style="Panel.TFrame")
            out_row.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(0, self._sc(10)))
            out_row.columnconfigure(1, weight=1)
            ttk.Label(out_row, text="Thư mục xuất (tùy chọn):").grid(row=0, column=0, sticky="w")
            self.var_out_dir = tk.StringVar(value="")
            ttk.Entry(out_row, textvariable=self.var_out_dir).grid(row=0, column=1, sticky="ew", padx=(self._sc(8), self._sc(6)))
            ttk.Button(out_row, text="Chọn...", style="Secondary.TButton", command=self._pick_output_dir).grid(row=0, column=2)

            act = ttk.Frame(f, style="Panel.TFrame")
            act.grid(row=8, column=0, columnspan=2, sticky="ew")
            self.btn_create = ttk.Button(act, text="Tạo Pack", style="Primary.TButton", command=self._on_create_pack)
            self.btn_create.pack(side="left")
            self.btn_open_out = ttk.Button(
                act,
                text="Mở thư mục",
                style="Secondary.TButton",
                state="disabled",
                command=self._open_last_output,
            )
            self.btn_open_out.pack(side="left", padx=(self._sc(8), 0))

        # --- Page 2: Checker ---
        def _build_checker_page(self, f):
            f.columnconfigure(0, weight=1)

            ttk.Label(f, text="Kiểm tra lỗi Pack", style="PageTitle.TLabel").grid(
                row=0, column=0, sticky="w", pady=(0, self._sc(10))
            )

            src_row = ttk.Frame(f, style="Panel.TFrame")
            src_row.grid(row=1, column=0, sticky="ew", pady=(0, self._sc(8)))
            src_row.columnconfigure(0, weight=1)
            self.var_check_target = tk.StringVar(value="")
            ttk.Entry(src_row, textvariable=self.var_check_target).grid(row=0, column=0, sticky="ew", padx=(0, self._sc(6)))
            ttk.Button(src_row, text="File .zip/.yml", style="Secondary.TButton", command=self._pick_check_file).grid(
                row=0, column=1, padx=(0, self._sc(4))
            )
            ttk.Button(src_row, text="Thư mục", style="Secondary.TButton", command=self._pick_check_dir).grid(row=0, column=2)

            ns_head = ttk.Frame(f, style="Panel.TFrame")
            ns_head.grid(row=2, column=0, sticky="ew", pady=(0, self._sc(4)))
            ttk.Label(ns_head, text="Namespace trong ZIP:", style="Muted.TLabel").pack(side="left")
            ttk.Button(ns_head, text="Tất cả", style="Secondary.TButton", command=lambda: self._set_all_ns(True)).pack(
                side="right", padx=(self._sc(4), 0)
            )
            ttk.Button(ns_head, text="Bỏ chọn", style="Secondary.TButton", command=lambda: self._set_all_ns(False)).pack(side="right")

            ns_wrap = tk.Frame(f, bg=PALETTE["input"], highlightthickness=1, highlightbackground=PALETTE["border"])
            ns_wrap.grid(row=3, column=0, sticky="ew", pady=(0, self._sc(10)))
            self.ns_canvas = tk.Canvas(ns_wrap, height=self._sc(92), bg=PALETTE["input"], highlightthickness=0)
            ns_scroll = ttk.Scrollbar(ns_wrap, orient="vertical", command=self.ns_canvas.yview)
            self.ns_inner = tk.Frame(self.ns_canvas, bg=PALETTE["input"])
            self.ns_inner.bind("<Configure>", lambda _e: self.ns_canvas.configure(scrollregion=self.ns_canvas.bbox("all")))
            self.ns_canvas.create_window((0, 0), window=self.ns_inner, anchor="nw")
            self.ns_canvas.configure(yscrollcommand=ns_scroll.set)
            self.ns_canvas.pack(side="left", fill="x", expand=True)
            ns_scroll.pack(side="right", fill="y")

            act = ttk.Frame(f, style="Panel.TFrame")
            act.grid(row=4, column=0, sticky="ew")
            self.btn_scan = ttk.Button(act, text="Quét lỗi", style="Primary.TButton", command=lambda: self._on_run_checker(False))
            self.btn_scan.pack(side="left")
            self.btn_html = ttk.Button(act, text="Báo cáo HTML", style="Secondary.TButton", command=lambda: self._on_run_checker(True))
            self.btn_html.pack(side="left", padx=(self._sc(6), 0))
            self.btn_chk_fix = ttk.Button(act, text="Auto-Fix", style="Secondary.TButton", command=self._on_checker_autofix)
            self.btn_chk_fix.pack(side="left", padx=(self._sc(6), 0))

            self.lbl_err_badge = ttk.Label(act, text="Lỗi: 0", style="Badge.TLabel", foreground=PALETTE["err"])
            self.lbl_err_badge.pack(side="right", padx=(self._sc(6), 0))
            self.lbl_warn_badge = ttk.Label(act, text="Cảnh báo: 0", style="Badge.TLabel", foreground=PALETTE["warn"])
            self.lbl_warn_badge.pack(side="right")

        # --- Page 3: Auto-Fix ---
        def _build_autofix_page(self, f):
            f.columnconfigure(0, weight=1)

            ttk.Label(f, text="Auto-Fix Pack ZIP", style="PageTitle.TLabel").grid(
                row=0, column=0, sticky="w", pady=(0, self._sc(10))
            )

            zip_row = ttk.Frame(f, style="Panel.TFrame")
            zip_row.grid(row=1, column=0, sticky="ew", pady=(0, self._sc(8)))
            zip_row.columnconfigure(0, weight=1)
            self.var_fix_zip = tk.StringVar(value="")
            ttk.Entry(zip_row, textvariable=self.var_fix_zip).grid(row=0, column=0, sticky="ew", padx=(0, self._sc(6)))
            ttk.Button(zip_row, text="Chọn file .zip", style="Secondary.TButton", command=self._pick_autofix_zip).grid(row=0, column=1)

            ttk.Label(
                f,
                text="Tự động bake góc xoay 90°, căn tọa độ [-16, 32] và resize texture > 256px (NEAREST).",
                style="Muted.TLabel",
            ).grid(row=2, column=0, sticky="w", pady=(0, self._sc(12)))

            act = ttk.Frame(f, style="Panel.TFrame")
            act.grid(row=3, column=0, sticky="ew")
            self.btn_autofix = ttk.Button(act, text="Sửa Pack ZIP", style="Primary.TButton", command=self._on_run_autofix)
            self.btn_autofix.pack(side="left")
            self.btn_open_fixed = ttk.Button(
                act,
                text="Mở thư mục",
                style="Secondary.TButton",
                state="disabled",
                command=self._open_last_fixed,
            )
            self.btn_open_fixed.pack(side="left", padx=(self._sc(8), 0))

        # --- Helpers ---
        def _apply_initial_file(self, tab, path):
            if tab == "create" and path.lower().endswith(".bbmodel"):
                self._set_bbmodel_files([path])
            elif tab == "checker":
                self.var_check_target.set(path)
                if path.lower().endswith(".zip"):
                    self._refresh_zip_namespaces(path)
            elif tab == "autofix" and path.lower().endswith(".zip"):
                self.var_fix_zip.set(path)

        def _toggle_cat_entry(self):
            self.entry_cat.configure(state="normal" if self.var_use_cat.get() else "disabled")

        def _sync_single_bbmodel_from_entry(self):
            if len(self.bbmodel_files) > 1:
                return
            raw = self.var_bb_display.get().strip().strip('"').strip("'")
            if raw and os.path.isfile(raw):
                self.bbmodel_files = [raw]
                self.var_item_id.set(bb.sanitize_identifier(Path(raw).stem, "custom_item"))

        def _set_bbmodel_files(self, paths):
            self.bbmodel_files = list(paths)
            if not self.bbmodel_files:
                self.var_bb_display.set("")
                self.entry_item_id.configure(state="normal")
            elif len(self.bbmodel_files) == 1:
                p = Path(self.bbmodel_files[0])
                self.var_bb_display.set(str(p))
                self.entry_item_id.configure(state="normal")
                self.var_item_id.set(bb.sanitize_identifier(p.stem, "custom_item"))
            else:
                self.var_bb_display.set(f"[Đã chọn {len(self.bbmodel_files)} file .bbmodel]")
                self.var_item_id.set("(Theo tên từng file)")
                self.entry_item_id.configure(state="disabled")

        def _pick_single_bbmodel(self):
            p = filedialog.askopenfilename(title="Chọn file .bbmodel", filetypes=[("Blockbench Model", "*.bbmodel"), ("All files", "*.*")])
            if p:
                self._set_bbmodel_files([p])

        def _pick_multi_bbmodels(self):
            ps = filedialog.askopenfilenames(title="Chọn nhiều file .bbmodel", filetypes=[("Blockbench Model", "*.bbmodel"), ("All files", "*.*")])
            if ps:
                self._set_bbmodel_files(ps)

        def _pick_output_dir(self):
            d = filedialog.askdirectory(title="Chọn thư mục xuất Pack")
            if d:
                self.var_out_dir.set(d)

        def _pick_check_file(self):
            p = filedialog.askopenfilename(
                title="Chọn file Pack (.zip) hoặc Config (.yml)",
                filetypes=[("ItemsAdder Files", "*.zip *.yml *.yaml"), ("All files", "*.*")],
            )
            if p:
                self.var_check_target.set(p)
                self._refresh_zip_namespaces(p if p.lower().endswith(".zip") else None)

        def _pick_check_dir(self):
            d = filedialog.askdirectory(title="Chọn thư mục chứa các file YML")
            if d:
                self.var_check_target.set(d)
                self._refresh_zip_namespaces(None)

        def _pick_autofix_zip(self):
            p = filedialog.askopenfilename(title="Chọn file Pack .zip", filetypes=[("ZIP Archive", "*.zip"), ("All files", "*.*")])
            if p:
                self.var_fix_zip.set(p)

        def _refresh_zip_namespaces(self, zip_path):
            for w in self.ns_inner.winfo_children():
                w.destroy()
            self.ns_vars.clear()
            if not zip_path:
                tk.Label(self.ns_inner, text="(Chỉ dùng khi kiểm tra file .zip)", bg=PALETTE["input"], fg=PALETTE["muted"]).pack(anchor="w", padx=6, pady=6)
                return
            namespaces = list_zip_namespaces(zip_path)
            if not namespaces:
                tk.Label(self.ns_inner, text="Không tìm thấy namespace nào trong assets/", bg=PALETTE["input"], fg=PALETTE["warn"]).pack(anchor="w", padx=6, pady=6)
                return
            for ns in namespaces:
                var = tk.BooleanVar(value=True)
                self.ns_vars[ns] = var
                tk.Checkbutton(
                    self.ns_inner,
                    text=ns,
                    variable=var,
                    bg=PALETTE["input"],
                    fg=PALETTE["text"],
                    selectcolor=PALETTE["panel"],
                    activebackground=PALETTE["input"],
                    activeforeground=PALETTE["text"],
                ).pack(anchor="w", padx=6, pady=1)

        def _set_all_ns(self, val):
            for var in self.ns_vars.values():
                var.set(val)

        def _append_log(self, line, level="info"):
            self.log_text.configure(state="normal")
            self.log_text.insert("end", line + "\n", level)
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

        def _clear_log(self):
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.configure(state="disabled")

        def _log_threadsafe(self, line, level="info"):
            self.root.after(0, self._append_log, line, level)

        def _set_busy(self, busy):
            self._busy = busy
            state = "disabled" if busy else "normal"
            for btn in (self.btn_create, self.btn_scan, self.btn_html, self.btn_chk_fix, self.btn_autofix):
                btn.configure(state=state)
            if busy:
                self.lbl_status.configure(text="● Đang xử lý...", fg=PALETTE["warn"])
                self.progress.start(12)
            else:
                self.lbl_status.configure(text="● Sẵn sàng", fg=PALETTE["ok"])
                self.progress.stop()

        def _run_bg(self, fn):
            if self._busy:
                return
            self._set_busy(True)

            def worker():
                try:
                    fn()
                except Exception as exc:
                    self._log_threadsafe(f"[!] Lỗi: {exc}", "err")
                finally:
                    self.root.after(0, self._set_busy, False)

            threading.Thread(target=worker, daemon=True).start()

        def _on_create_pack(self):
            if len(self.bbmodel_files) > 1:
                files = list(self.bbmodel_files)
            else:
                pasted = self.var_bb_display.get().strip().strip('"').strip("'")
                files = [pasted] if pasted else list(self.bbmodel_files)

            if not files:
                messagebox.showwarning("Thiếu file", "Vui lòng chọn hoặc nhập đường dẫn file .bbmodel.")
                return

            ns = self.var_namespace.get().strip() or "custom_pack"
            item_id = None if len(files) > 1 else (self.var_item_id.get().strip() or None)
            sv = self.var_sv.get().strip() or "1.20.4"
            ia = self.var_ia.get().strip() or "4"
            cat = self.var_cat_name.get().strip() if self.var_use_cat.get() else None
            out_dir = self.var_out_dir.get().strip() or None

            self._append_log("--- Bắt đầu tạo Pack ---", "accent")

            def task():
                ok_cnt, fail_cnt, out_dirs = run_create_pack_job(
                    files, ns, item_id, sv, ia, cat, out_dir, log_fn=self._log_threadsafe
                )

                def finish():
                    self.last_output_dirs = out_dirs
                    if out_dirs:
                        self.btn_open_out.configure(state="normal")
                    self._append_log(
                        f"Tổng kết: thành công {ok_cnt}, thất bại {fail_cnt}.",
                        "ok" if fail_cnt == 0 else "warn",
                    )

                self.root.after(0, finish)

            self._run_bg(task)

        def _on_run_checker(self, export_html):
            target = self.var_check_target.get().strip().strip('"').strip("'")
            if not target:
                messagebox.showwarning("Thiếu nguồn kiểm tra", "Vui lòng chọn file .zip, .yml hoặc thư mục configs.")
                return
            selected = [ns for ns, var in self.ns_vars.items() if var.get()] if self.ns_vars else None
            self._append_log("--- Bắt đầu kiểm tra lỗi ---", "accent")

            def task():
                errs, warns, html_path = run_checker_job(
                    target, selected, export_html=export_html, log_fn=self._log_threadsafe
                )

                def finish():
                    self.lbl_err_badge.configure(text=f"Lỗi: {errs}")
                    self.lbl_warn_badge.configure(text=f"Cảnh báo: {warns}")
                    if html_path:
                        webbrowser.open(Path(html_path).as_uri())

                self.root.after(0, finish)

            self._run_bg(task)

        def _on_checker_autofix(self):
            target = self.var_check_target.get().strip().strip('"').strip("'")
            if not target or not target.lower().endswith(".zip"):
                messagebox.showwarning("Chọn file ZIP", "Auto-Fix chỉ hỗ trợ file Pack .zip.")
                return
            self.var_fix_zip.set(target)
            self._on_run_autofix_path(target)

        def _on_run_autofix(self):
            target = self.var_fix_zip.get().strip().strip('"').strip("'")
            if not target:
                messagebox.showwarning("Thiếu file ZIP", "Vui lòng chọn file .zip cần Auto-Fix.")
                return
            self._on_run_autofix_path(target)

        def _on_run_autofix_path(self, target):
            self._append_log("--- Bắt đầu Auto-Fix ---", "accent")

            def task():
                fixed_path, _, _ = run_autofix_job(target, log_fn=self._log_threadsafe)

                def finish():
                    self.last_fixed_zip = fixed_path
                    if fixed_path:
                        self.btn_open_fixed.configure(state="normal")

                self.root.after(0, finish)

            self._run_bg(task)

        def _open_last_output(self):
            if self.last_output_dirs:
                _open_path_in_os(self.last_output_dirs[0])

        def _open_last_fixed(self):
            if self.last_fixed_zip:
                _open_path_in_os(str(Path(self.last_fixed_zip).parent))

    root = tk.Tk()
    ItemsAdderToolApp(root)
    root.mainloop()


# ==============================================================================
# Graceful CLI Fallback Hub
# ==============================================================================

def run_cli_hub(initial_tab="create", initial_file=None):
    print(f"{bb.Colors.CYAN}====================================================")
    print("       ITEMSADDER TOOL STUDIO (CHE DO CLI)          ")
    print("                    by khang0811                    ")
    print(f"===================================================={bb.Colors.RESET}")

    while True:
        print("\nChọn chức năng:")
        print("  1. Tạo Pack từ .bbmodel")
        print("  2. Kiểm tra lỗi Pack (.zip / .yml / thư mục)")
        print("  3. Auto-Fix Pack ZIP (Bake Rotation + Resize PNG)")
        print("  0. Thoát")
        default_opt = {"create": "1", "checker": "2", "autofix": "3"}.get(initial_tab, "1")
        choice = input(f"Nhập lựa chọn [Mặc định: {default_opt}]: ").strip() or default_opt

        if choice == "0":
            break
        elif choice == "1":
            bb_path = initial_file if (initial_file and initial_file.lower().endswith(".bbmodel")) else input("Đường dẫn file .bbmodel: ").strip().strip('"').strip("'")
            initial_file = None
            ns = input("Namespace [custom_pack]: ").strip() or "custom_pack"
            default_id = bb.sanitize_identifier(Path(bb_path).stem, "custom_item") if bb_path else "custom_item"
            item_id = input(f"Item ID [{default_id}]: ").strip() or default_id
            sv = input("Phiên bản Server [1.20.4]: ").strip() or "1.20.4"
            ia = input("Phiên bản ItemsAdder (3/4) [4]: ").strip() or "4"
            cat = input("Tên Category (bỏ trống nếu không tạo): ").strip() or None
            run_create_pack_job([bb_path], ns, item_id, sv, ia, cat)
        elif choice == "2":
            target = initial_file or input("Đường dẫn .zip / .yml / thư mục: ").strip().strip('"').strip("'")
            initial_file = None
            want_html = input("Xuất báo cáo HTML nếu có lỗi? (y/N): ").strip().lower() == "y"
            run_checker_job(target, export_html=want_html)
        elif choice == "3":
            target = initial_file if (initial_file and initial_file.lower().endswith(".zip")) else input("Đường dẫn file .zip: ").strip().strip('"').strip("'")
            initial_file = None
            run_autofix_job(target)
        else:
            print("Lựa chọn không hợp lệ.")


def main(argv=None):
    args = parse_cli_args(argv)
    if args.cli:
        run_cli_hub(args.tab, args.file)
        return 0
    try:
        launch_gui(args.tab, args.file)
        return 0
    except Exception as exc:
        if _HAS_CONSOLE:
            print(f"{bb.Colors.YELLOW}[!] Không thể mở giao diện đồ họa ({exc}). Chuyển sang chế độ CLI...{bb.Colors.RESET}")
            run_cli_hub(args.tab, args.file)
            return 0
        try:
            import tkinter as tk
            from tkinter import messagebox
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror("ItemsAdder Tool", f"Không thể khởi chạy giao diện:\n{exc}")
            r.destroy()
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
