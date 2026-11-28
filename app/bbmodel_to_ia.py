import argparse
import base64
import importlib.util
import json
import math
import os
import re
import shutil
import sys
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    import yaml
except ImportError:
    yaml = None

def ensure_std_streams():
    """Ensure sys.stdout/sys.stderr are writable even under Windows pythonw.exe."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


if os.name == "nt" and sys.stdout is not None and hasattr(sys.stdout, "isatty") and sys.stdout.isatty():
    os.system("")

ensure_std_streams()

try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


class Colors:
    GREEN = "\033[92m"
    RED = "\033[91m"
    YELLOW = "\033[93m"
    CYAN = "\033[96m"
    WHITE = "\033[97m"
    RESET = "\033[0m"


VALID_JAVA_ANGLES = (-45.0, -22.5, 0.0, 22.5, 45.0)
CARDINAL_AXES = ("x", "y", "z")
NON_CUBE_ELEMENT_TYPES = {"locator", "null_object", "camera", "spline"}
VALID_DISPLAY_KEYS_BASE = (
    "thirdperson_righthand",
    "thirdperson_lefthand",
    "firstperson_righthand",
    "firstperson_lefthand",
    "ground",
    "gui",
    "head",
    "fixed",
)

# Minecraft Java face local basis (Normal N, +U right, +V down)
FACE_BASIS = {
    "north": ((0, 0, -1), (-1, 0, 0), (0, -1, 0)),
    "south": ((0, 0, 1), (1, 0, 0), (0, -1, 0)),
    "east": ((1, 0, 0), (0, 0, -1), (0, -1, 0)),
    "west": ((-1, 0, 0), (0, 0, 1), (0, -1, 0)),
    "up": ((0, 1, 0), (1, 0, 0), (0, 0, 1)),
    "down": ((0, -1, 0), (1, 0, 0), (0, 0, -1)),
}
NORMAL_TO_FACE = {basis[0]: name for name, basis in FACE_BASIS.items()}


def clean_num(val, decimals=6):
    r = round(float(val), decimals)
    if abs(r) < 10 ** (-decimals):
        return 0
    if abs(r - round(r)) < 10 ** (-decimals):
        return int(round(r))
    return r


def clean_vec(vec, decimals=6):
    return [clean_num(v, decimals) for v in vec]


def closest_angle(a):
    return min(VALID_JAVA_ANGLES, key=lambda x: abs(x - a))


def clamp(val, min_val=-16.0, max_val=32.0):
    if val < min_val:
        return min_val
    if val > max_val:
        return max_val
    return val


def sanitize_identifier(text, default="custom_item"):
    s = str(text or "").strip().lower()
    s = re.sub(r"[\s\-]+", "_", s)
    s = re.sub(r"[^a-z0-9_]", "", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s if s else default


def parse_sv_allows_arbitrary_angles(sv_version):
    """MC Java >= 1.21.6 supports arbitrary element rotation angles in [-45, 45]."""
    nums = [int(x) for x in re.findall(r"\d+", str(sv_version or ""))]
    if len(nums) >= 3:
        return tuple(nums[:3]) >= (1, 21, 6)
    if len(nums) == 2:
        return tuple(nums[:2]) >= (1, 22)
    return False


def parse_sv_allows_on_shelf(sv_version):
    """MC Java >= 1.21.9 supports the 'on_shelf' item display context."""
    nums = [int(x) for x in re.findall(r"\d+", str(sv_version or ""))]
    if len(nums) >= 3:
        return tuple(nums[:3]) >= (1, 21, 9)
    if len(nums) == 2:
        return tuple(nums[:2]) >= (1, 22)
    return False


def sanitize_display(display_data, sv_version="1.21.4"):
    """Filter unsupported display keys (e.g. 'on_shelf' on <1.21.9) and clamp transforms."""
    if not isinstance(display_data, dict):
        return {}, []

    allowed = set(VALID_DISPLAY_KEYS_BASE)
    if parse_sv_allows_on_shelf(sv_version):
        allowed.add("on_shelf")

    clean_disp = {}
    stripped = []

    for ctx_key, ctx_val in display_data.items():
        if ctx_key not in allowed:
            stripped.append(ctx_key)
            continue
        if not isinstance(ctx_val, dict):
            continue

        clean_ctx = {}
        if isinstance(ctx_val.get("rotation"), (list, tuple)) and len(ctx_val["rotation"]) >= 3:
            clean_ctx["rotation"] = clean_vec([float(ctx_val["rotation"][i]) for i in range(3)])
        if isinstance(ctx_val.get("translation"), (list, tuple)) and len(ctx_val["translation"]) >= 3:
            clean_ctx["translation"] = clean_vec(
                [clamp(float(ctx_val["translation"][i]), -80.0, 80.0) for i in range(3)]
            )
        if isinstance(ctx_val.get("scale"), (list, tuple)) and len(ctx_val["scale"]) >= 3:
            clean_ctx["scale"] = clean_vec(
                [clamp(float(ctx_val["scale"][i]), -4.0, 4.0) for i in range(3)]
            )

        if clean_ctx:
            clean_disp[ctx_key] = clean_ctx

    return clean_disp, stripped


def get_pack_format(sv_version):
    nums = [int(x) for x in re.findall(r"\d+", str(sv_version or ""))]
    if len(nums) >= 2:
        major, minor = nums[0], nums[1]
        patch = nums[2] if len(nums) >= 3 else 0
        ver = (major, minor, patch)
        if ver >= (1, 21, 5):
            return 55
        if ver >= (1, 21, 4):
            return 46
        if ver >= (1, 21, 2):
            return 42
        if ver >= (1, 21, 0):
            return 34
        if ver >= (1, 20, 5):
            return 32
        if ver >= (1, 20, 3):
            return 22
        if ver >= (1, 20, 2):
            return 18
        if ver >= (1, 20, 0):
            return 15
        if ver >= (1, 19, 4):
            return 13
        if ver >= (1, 19, 3):
            return 12
    return 9


# ==============================================================================
# 3x3 Matrix & Exact 3D Rotation Math (No external dependencies)
# ==============================================================================

IDENTITY_MAT = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def mat_mul(A, B):
    return tuple(
        tuple(
            A[i][0] * B[0][j] + A[i][1] * B[1][j] + A[i][2] * B[2][j]
            for j in range(3)
        )
        for i in range(3)
    )


def mat_vec(A, v):
    return (
        A[0][0] * v[0] + A[0][1] * v[1] + A[0][2] * v[2],
        A[1][0] * v[0] + A[1][1] * v[1] + A[1][2] * v[2],
        A[2][0] * v[0] + A[2][1] * v[1] + A[2][2] * v[2],
    )


def mat_transpose(A):
    return tuple(tuple(A[j][i] for j in range(3)) for i in range(3))


def mat_trace(A):
    return A[0][0] + A[1][1] + A[2][2]


def mat_frobenius_diff_sq(A, B):
    total = 0.0
    for i in range(3):
        for j in range(3):
            d = A[i][j] - B[i][j]
            total += d * d
    return total


def rot_x(deg):
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return ((1.0, 0.0, 0.0), (0.0, c, -s), (0.0, s, c))


def rot_y(deg):
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return ((c, 0.0, s), (0.0, 1.0, 0.0), (-s, 0.0, c))


def rot_z(deg):
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return ((c, -s, 0.0), (s, c, 0.0), (0.0, 0.0, 1.0))


def rot_axis(axis, deg):
    if axis == "x":
        return rot_x(deg)
    if axis == "y":
        return rot_y(deg)
    return rot_z(deg)


def euler_zyx_to_mat(rx, ry, rz):
    """Blockbench / Three.js 'ZYX' Euler order: R = R_z(rz) @ R_y(ry) @ R_x(rx)."""
    return mat_mul(rot_z(rz), mat_mul(rot_y(ry), rot_x(rx)))


def _build_so3_90():
    """Generate all 24 proper 90-degree rotation matrices in SO(3)."""
    mats = []
    perms = [
        (0, 1, 2), (0, 2, 1),
        (1, 0, 2), (1, 2, 0),
        (2, 0, 1), (2, 1, 0),
    ]
    for p in perms:
        for sx in (-1, 1):
            for sy in (-1, 1):
                for sz in (-1, 1):
                    signs = (sx, sy, sz)
                    rows = [[0, 0, 0], [0, 0, 0], [0, 0, 0]]
                    for r_idx in range(3):
                        rows[r_idx][p[r_idx]] = signs[r_idx]
                    det = (
                        rows[0][0] * (rows[1][1] * rows[2][2] - rows[1][2] * rows[2][1])
                        - rows[0][1] * (rows[1][0] * rows[2][2] - rows[1][2] * rows[2][0])
                        + rows[0][2] * (rows[1][0] * rows[2][1] - rows[1][1] * rows[2][0])
                    )
                    if det == 1:
                        mats.append(tuple(tuple(r) for r in rows))
    return tuple(mats)


SO3_90 = _build_so3_90()


def _q_rotation_angle_deg(Q):
    tr = Q[0][0] + Q[1][1] + Q[2][2]
    cos_t = max(-1.0, min(1.0, (tr - 1.0) / 2.0))
    return math.degrees(math.acos(cos_t))


def _project_rotation_to_cardinal(R, axis):
    """Exact closest angle phi in [-180, 180] for R around cardinal axis."""
    if axis == "x":
        return math.degrees(math.atan2(R[2][1] - R[1][2], R[1][1] + R[2][2]))
    if axis == "y":
        return math.degrees(math.atan2(R[0][2] - R[2][0], R[0][0] + R[2][2]))
    return math.degrees(math.atan2(R[1][0] - R[0][1], R[0][0] + R[1][1]))


def _axis_angle_deg(R):
    tr = mat_trace(R)
    cos_t = max(-1.0, min(1.0, (tr - 1.0) / 2.0))
    return math.degrees(math.acos(cos_t))


def decompose_rotation_for_java(R_total, allow_arbitrary_angles=False):
    """
    Decompose arbitrary 3D rotation R_total into (Q, axis, angle, warning)
    such that R_total ~= R_axis(angle) @ Q, where Q is an exact 90-deg
    rotation in SO3_90 and angle is within [-45, 45].
    """
    theta_total = _axis_angle_deg(R_total)
    if theta_total < 1e-5:
        return IDENTITY_MAT, None, 0.0, None

    best_score = None
    best_choice = None

    for Q in SO3_90:
        R_rem = mat_mul(R_total, mat_transpose(Q))
        rem_theta = _axis_angle_deg(R_rem)
        q_theta = _q_rotation_angle_deg(Q)

        if rem_theta < 1e-5:
            return Q, None, 0.0, None

        for axis in CARDINAL_AXES:
            phi = _project_rotation_to_cardinal(R_rem, axis)
            phi_clamped = clamp(phi, -45.0, 45.0)
            R_cand = rot_axis(axis, phi_clamped)
            err_sq = mat_frobenius_diff_sq(R_rem, R_cand)
            is_not_identity_q = 0 if q_theta < 1e-4 else 1
            score = (
                round(err_sq, 8),
                round(abs(phi_clamped), 6),
                is_not_identity_q,
                round(q_theta, 3),
            )
            if best_score is None or score < best_score:
                best_score = score
                best_choice = (Q, axis, phi, phi_clamped, err_sq)

    Q, axis, phi_raw, phi_clamped, err_sq = best_choice
    warnings = []

    if err_sq > 1e-5:
        warnings.append(
            f"Xoay nhiều trục không phải bội 90° (sai số góc gần nhất quanh trục {axis}: {phi_clamped:.2f}°)"
        )

    final_angle = phi_clamped
    if not allow_arbitrary_angles:
        snapped = closest_angle(final_angle)
        if abs(snapped - final_angle) > 0.01:
            warnings.append(
                f"Góc xoay {final_angle:.2f}° được làm tròn thành {snapped}° theo giới hạn Minecraft Java < 1.21.6"
            )
        final_angle = snapped

    if abs(final_angle) < 1e-5:
        return Q, None, 0.0, ("; ".join(warnings) if warnings else None)

    return Q, axis, float(clean_num(final_angle)), ("; ".join(warnings) if warnings else None)


def _int_mat_vec(Q, v):
    return (
        int(round(Q[0][0] * v[0] + Q[0][1] * v[1] + Q[0][2] * v[2])),
        int(round(Q[1][0] * v[0] + Q[1][1] * v[1] + Q[1][2] * v[2])),
        int(round(Q[2][0] * v[0] + Q[2][1] * v[1] + Q[2][2] * v[2])),
    )


def bake_90_rotation_on_cube(from_pt, to_pt, faces, Q, center):
    """
    Bake an exact 90-degree rotation Q around `center` into cube bounds
    (from_pt, to_pt) and face directions + UV rotations.
    """
    rel_from = [from_pt[i] - center[i] for i in range(3)]
    rel_to = [to_pt[i] - center[i] for i in range(3)]
    rot_from = mat_vec(Q, rel_from)
    rot_to = mat_vec(Q, rel_to)

    new_from = [min(rot_from[i], rot_to[i]) + center[i] for i in range(3)]
    new_to = [max(rot_from[i], rot_to[i]) + center[i] for i in range(3)]

    new_faces = {}
    for face_name, face_data in faces.items():
        if face_name not in FACE_BASIS:
            new_faces[face_name] = dict(face_data)
            continue

        n_src, u_src, _ = FACE_BASIS[face_name]
        n_dst = _int_mat_vec(Q, n_src)
        dst_face_name = NORMAL_TO_FACE.get(n_dst, face_name)
        _, u_dst, v_dst = FACE_BASIS[dst_face_name]

        u_rot = _int_mat_vec(Q, u_src)
        if u_rot == u_dst:
            delta_rot = 0
        elif u_rot == v_dst:
            delta_rot = 90
        elif u_rot == (-u_dst[0], -u_dst[1], -u_dst[2]):
            delta_rot = 180
        else:
            delta_rot = 270

        new_face = dict(face_data)
        old_rot = int(round(float(new_face.get("rotation", 0))))
        total_rot = (old_rot + delta_rot) % 360
        if total_rot != 0:
            new_face["rotation"] = total_rot
        else:
            new_face.pop("rotation", None)
        new_faces[dst_face_name] = new_face

    return new_from, new_to, new_faces


# ==============================================================================
# Outliner / Groups & Affine Composition
# ==============================================================================

def _parse_vec3(val, default):
    if isinstance(val, (list, tuple)) and len(val) >= 3:
        return [float(val[0]), float(val[1]), float(val[2])]
    return [float(default[0]), float(default[1]), float(default[2])]


def build_outliner_map(data):
    """
    Map each element UUID to (ancestors, should_export), where ancestors is a
    list of (origin, rotation) tuples ordered from outermost to innermost.
    Supports both Blockbench <=4 inline outliner dicts and Blockbench 5+ groups.
    """
    groups_by_uuid = {}
    for g in data.get("groups", []):
        if isinstance(g, dict) and "uuid" in g:
            groups_by_uuid[g["uuid"]] = g

    element_map = {}

    def walk(nodes, ancestors, parent_export):
        if not isinstance(nodes, list):
            return
        for node in nodes:
            if isinstance(node, str):
                element_map[node] = (list(ancestors), parent_export)
            elif isinstance(node, dict):
                merged = {}
                g_uuid = node.get("uuid")
                if g_uuid and g_uuid in groups_by_uuid:
                    merged.update(groups_by_uuid[g_uuid])
                merged.update(node)

                node_export = merged.get("export", True)
                cur_export = parent_export and (node_export is not False)
                g_origin = _parse_vec3(merged.get("origin"), [0.0, 0.0, 0.0])
                g_rot = _parse_vec3(merged.get("rotation"), [0.0, 0.0, 0.0])
                walk(
                    node.get("children", []),
                    ancestors + [(g_origin, g_rot)],
                    cur_export,
                )

    walk(data.get("outliner", []), [], True)
    return element_map


def compose_affine_transform(el_origin, el_rot_mat, ancestors):
    """
    Compose element rotation around el_origin followed by ancestor groups
    from innermost to outermost. Returns (R_total, t_total) such that
    p_world = R_total @ p_local + t_total.
    """
    R_cur = el_rot_mat
    t_cur = tuple(
        el_origin[i] - mat_vec(el_rot_mat, el_origin)[i] for i in range(3)
    )

    for g_origin, g_rot in reversed(ancestors):
        if abs(g_rot[0]) < 1e-8 and abs(g_rot[1]) < 1e-8 and abs(g_rot[2]) < 1e-8:
            continue
        R_g = euler_zyx_to_mat(g_rot[0], g_rot[1], g_rot[2])
        rel = tuple(t_cur[i] - g_origin[i] for i in range(3))
        rot_rel = mat_vec(R_g, rel)
        R_cur = mat_mul(R_g, R_cur)
        t_cur = tuple(rot_rel[i] + g_origin[i] for i in range(3))

    return R_cur, t_cur


def _extract_element_rotation(el):
    """
    Return (rot_mat, single_axis_info, el_origin, rescale).
    single_axis_info is (axis, angle) if element's own rotation is already a
    single cardinal axis rotation, otherwise None.
    """
    rescale = False
    raw_rot = el.get("rotation")
    el_origin = _parse_vec3(el.get("origin"), [8.0, 8.0, 8.0])

    if isinstance(raw_rot, dict):
        if "origin" in raw_rot:
            el_origin = _parse_vec3(raw_rot["origin"], el_origin)
        rescale = bool(raw_rot.get("rescale", False))
        if "axis" in raw_rot and "angle" in raw_rot:
            axis = str(raw_rot["axis"]).lower()
            angle = float(raw_rot["angle"])
            if axis in CARDINAL_AXES:
                return rot_axis(axis, angle), (axis, angle), el_origin, rescale
        rx = float(raw_rot.get("x", 0.0))
        ry = float(raw_rot.get("y", 0.0))
        rz = float(raw_rot.get("z", 0.0))
    elif isinstance(raw_rot, (list, tuple)) and len(raw_rot) >= 3:
        rx, ry, rz = float(raw_rot[0]), float(raw_rot[1]), float(raw_rot[2])
    else:
        return IDENTITY_MAT, ("y", 0.0), el_origin, rescale

    if el.get("rescale") is True:
        rescale = True

    axes_vals = [("x", rx), ("y", ry), ("z", rz)]
    nonzero = [(ax, val) for ax, val in axes_vals if abs(val) > 1e-7]
    if len(nonzero) == 0:
        return IDENTITY_MAT, ("y", 0.0), el_origin, rescale
    if len(nonzero) == 1:
        ax, val = nonzero[0]
        return rot_axis(ax, val), (ax, val), el_origin, rescale

    return euler_zyx_to_mat(rx, ry, rz), None, el_origin, rescale


# ==============================================================================
# UV & Texture Helpers
# ==============================================================================

def _compute_box_uv(from_pt, to_pt, uv_offset, mirror_uv=False):
    u, v = float(uv_offset[0]), float(uv_offset[1])
    dx = abs(to_pt[0] - from_pt[0])
    dy = abs(to_pt[1] - from_pt[1])
    dz = abs(to_pt[2] - from_pt[2])

    faces_uv = {
        "east": [u, v + dz, u + dz, v + dz + dy],
        "north": [u + dz, v + dz, u + dz + dx, v + dz + dy],
        "west": [u + dz + dx, v + dz, u + 2 * dz + dx, v + dz + dy],
        "south": [u + 2 * dz + dx, v + dz, u + 2 * dz + 2 * dx, v + dz + dy],
        "up": [u + dz + dx, v + dz, u + dz, v],
        "down": [u + dz + dx, v, u + dz + 2 * dx, v + dz],
    }
    if mirror_uv:
        for f in faces_uv:
            uv = faces_uv[f]
            faces_uv[f] = [uv[2], uv[1], uv[0], uv[3]]
        faces_uv["east"], faces_uv["west"] = faces_uv["west"], faces_uv["east"]
    return faces_uv


def _resolve_tex_key(raw_tex_ref, tex_index_map, tex_id_map):
    if raw_tex_ref is None or raw_tex_ref is False:
        return None
    if isinstance(raw_tex_ref, int) and raw_tex_ref in tex_index_map:
        return tex_index_map[raw_tex_ref]
    if str(raw_tex_ref).lstrip("-").isdigit():
        idx_val = int(str(raw_tex_ref))
        if idx_val in tex_index_map:
            return tex_index_map[idx_val]
    return tex_id_map.get(str(raw_tex_ref), "#missing")


def _convert_faces(el, from_pt, to_pt, tex_index_map, tex_id_map, tex_uv_sizes, res_w, res_h, box_uv_global):
    raw_faces = el.get("faces", {})
    if not isinstance(raw_faces, dict):
        return {}

    use_box_uv = el.get("box_uv", box_uv_global) and "uv_offset" in el
    box_uv_rects = None
    if use_box_uv:
        box_uv_rects = _compute_box_uv(
            from_pt, to_pt, el["uv_offset"], bool(el.get("mirror_uv", False))
        )

    java_faces = {}
    for face_name, face_data in raw_faces.items():
        if not isinstance(face_data, dict):
            continue
        if "texture" not in face_data:
            continue

        tex_key = _resolve_tex_key(face_data["texture"], tex_index_map, tex_id_map)
        if tex_key is None:
            continue

        uv_w, uv_h = tex_uv_sizes.get(tex_key, (res_w, res_h))
        java_face = {"texture": tex_key}

        raw_uv = face_data.get("uv")
        if raw_uv is None and box_uv_rects and face_name in box_uv_rects:
            raw_uv = box_uv_rects[face_name]

        if isinstance(raw_uv, (list, tuple)) and len(raw_uv) >= 4:
            sx = 16.0 / float(uv_w if uv_w else 16)
            sy = 16.0 / float(uv_h if uv_h else 16)
            java_face["uv"] = clean_vec(
                [
                    clamp(float(raw_uv[0]) * sx, 0.0, 16.0),
                    clamp(float(raw_uv[1]) * sy, 0.0, 16.0),
                    clamp(float(raw_uv[2]) * sx, 0.0, 16.0),
                    clamp(float(raw_uv[3]) * sy, 0.0, 16.0),
                ]
            )

        if "rotation" in face_data and face_data["rotation"]:
            rot_val = int(round(float(face_data["rotation"]))) % 360
            if rot_val != 0:
                java_face["rotation"] = rot_val

        if "cullface" in face_data and face_data["cullface"]:
            java_face["cullface"] = face_data["cullface"]

        if "tintindex" in face_data and face_data["tintindex"] is not None:
            java_face["tintindex"] = int(face_data["tintindex"])

        java_faces[face_name] = java_face

    return java_faces


# ==============================================================================
# Non-Destructive Bounds Fitting [-16, 32]
# ==============================================================================

def fit_elements_to_java_bounds(java_elements):
    """
    If any element (from, to, rotation.origin) is outside [-16, 32], uniformly
    translate (if span <= 48) or uniformly scale + center (if span > 48) the
    entire model so proportions and rotations are preserved without clamping distortion.
    Returns status message or None if already in bounds.
    """
    if not java_elements:
        return None

    mins = [float("inf")] * 3
    maxs = [float("-inf")] * 3

    for el in java_elements:
        for key in ("from", "to"):
            if key in el:
                for i in range(3):
                    mins[i] = min(mins[i], float(el[key][i]))
                    maxs[i] = max(maxs[i], float(el[key][i]))
        if "rotation" in el and "origin" in el["rotation"]:
            for i in range(3):
                mins[i] = min(mins[i], float(el["rotation"]["origin"][i]))
                maxs[i] = max(maxs[i], float(el["rotation"]["origin"][i]))

    if all(mins[i] >= -16.0 - 1e-6 and maxs[i] <= 32.0 + 1e-6 for i in range(3)):
        # Snap tiny float noise near -16 / 32
        for el in java_elements:
            for key in ("from", "to"):
                if key in el:
                    el[key] = clean_vec([clamp(v) for v in el[key]])
            if "rotation" in el and "origin" in el["rotation"]:
                el["rotation"]["origin"] = clean_vec(
                    [clamp(v) for v in el["rotation"]["origin"]]
                )
        return None

    spans = [maxs[i] - mins[i] for i in range(3)]
    max_span = max(spans)

    if max_span <= 48.0 + 1e-6:
        shifts = [
            8.0 - 0.5 * (mins[i] + maxs[i])
            if (mins[i] < -16.0 or maxs[i] > 32.0)
            else 0.0
            for i in range(3)
        ]
        for el in java_elements:
            for key in ("from", "to"):
                if key in el:
                    el[key] = clean_vec(
                        [clamp(el[key][i] + shifts[i]) for i in range(3)]
                    )
            if "rotation" in el and "origin" in el["rotation"]:
                orig = el["rotation"]["origin"]
                el["rotation"]["origin"] = clean_vec(
                    [clamp(orig[i] + shifts[i]) for i in range(3)]
                )
        return (
            f"Đã tự động dời toàn bộ model ({clean_vec(shifts, 3)}) để vừa khung [-16, 32] "
            f"mà vẫn giữ nguyên tỉ lệ và góc xoay."
        )

    scale = 48.0 / max_span
    centers = [0.5 * (mins[i] + maxs[i]) for i in range(3)]
    for el in java_elements:
        for key in ("from", "to"):
            if key in el:
                el[key] = clean_vec(
                    [clamp(8.0 + (el[key][i] - centers[i]) * scale) for i in range(3)]
                )
        if "rotation" in el and "origin" in el["rotation"]:
            orig = el["rotation"]["origin"]
            el["rotation"]["origin"] = clean_vec(
                [clamp(8.0 + (orig[i] - centers[i]) * scale) for i in range(3)]
            )
    return (
        f"Model vượt kích thước tối đa 48 đơn vị (span={max_span:.2f}). Đã tự động thu nhỏ đều "
        f"(tỉ lệ {scale:.4f}) và căn giữa về [8, 8, 8] để vừa khung [-16, 32]."
    )


# ==============================================================================
# Texture Extraction, Image Fix & Validation
# ==============================================================================

def _fix_png_file(png_path):
    if Image is None:
        return False, "Pillow chưa được cài"
    try:
        with Image.open(png_path) as img:
            img.load()
            w, h = img.size
            resized = False
            if w > 256 or h > 256:
                if w >= h:
                    new_w = 256
                    new_h = max(1, int((h / w) * 256))
                else:
                    new_h = 256
                    new_w = max(1, int((w / h) * 256))
                img = img.resize((new_w, new_h), Image.NEAREST)
                resized = True
            img.save(png_path, format="PNG")
            if resized:
                return True, f"Đã resize texture {w}x{h} -> {new_w}x{new_h} (NEAREST)"
        return False, ""
    except Exception as e:
        return False, f"Lỗi xử lý ảnh {os.path.basename(png_path)}: {e}"


def _extract_textures(data, bbmodel_dir, tex_dir, namespace, item_name):
    tex_index_map = {}
    tex_id_map = {}
    tex_uv_sizes = {}
    tex_explicit_uv = {}
    java_textures = {}

    res = data.get("resolution", {})
    res_w = int(res.get("width", 16) or 16)
    res_h = int(res.get("height", 16) or 16)

    bb_textures = data.get("textures", [])
    used_names = set()
    particle_key = None

    for idx, tex in enumerate(bb_textures):
        if not isinstance(tex, dict):
            continue
        raw_name = str(tex.get("name", f"texture_{idx}")).rsplit(".", 1)[0]
        clean_tex_part = sanitize_identifier(raw_name, f"tex_{idx}")
        tex_name = f"{item_name}_{clean_tex_part}"
        if tex_name in used_names:
            tex_name = f"{tex_name}_{idx}"
        used_names.add(tex_name)

        java_key = str(idx)
        hash_key = f"#{java_key}"
        java_textures[java_key] = f"{namespace}:item/{tex_name}"
        tex_index_map[idx] = hash_key
        if "id" in tex:
            tex_id_map[str(tex["id"])] = hash_key
        if "uuid" in tex:
            tex_id_map[str(tex["uuid"])] = hash_key

        raw_uv_w = int(tex.get("uv_width") or 0)
        raw_uv_h = int(tex.get("uv_height") or 0)
        has_valid_tex_uv = raw_uv_w >= 2 and raw_uv_h >= 2
        uv_w = raw_uv_w if has_valid_tex_uv else res_w
        uv_h = raw_uv_h if has_valid_tex_uv else res_h
        tex_uv_sizes[hash_key] = (uv_w, uv_h)
        tex_explicit_uv[hash_key] = has_valid_tex_uv

        if tex.get("particle") is True and particle_key is None:
            particle_key = hash_key

        dest_path = tex_dir / f"{tex_name}.png"
        source = str(tex.get("source", "") or "")
        extracted = False

        if source.startswith("data:image/") and ";base64," in source:
            b64_data = source.split(",", 1)[1]
            try:
                img_bytes = base64.b64decode(b64_data)
                with open(dest_path, "wb") as f:
                    f.write(img_bytes)
                extracted = True
            except Exception as e:
                print(f"  {Colors.RED}- Lỗi giải mã Base64 cho '{tex_name}': {e}{Colors.RESET}")

        if not extracted:
            candidate_paths = []
            for p_field in ("path", "relative_path"):
                p_val = tex.get(p_field)
                if p_val:
                    candidate_paths.append(Path(p_val))
                    candidate_paths.append(bbmodel_dir / p_val)
            if tex.get("name"):
                candidate_paths.append(bbmodel_dir / str(tex["name"]))
                if not str(tex["name"]).lower().endswith(".png"):
                    candidate_paths.append(bbmodel_dir / f"{tex['name']}.png")

            for cand in candidate_paths:
                if cand.is_file():
                    shutil.copy2(cand, dest_path)
                    extracted = True
                    break

        if extracted:
            resized, msg = _fix_png_file(dest_path)
            if resized:
                print(f"  {Colors.YELLOW}* {tex_name}.png: {msg}{Colors.RESET}")
            elif msg:
                print(f"  {Colors.YELLOW}! {msg}{Colors.RESET}")
            print(f"  {Colors.GREEN}+ Đã trích xuất texture: {tex_name}.png{Colors.RESET}")
        else:
            print(f"  {Colors.YELLOW}- Cảnh báo: Texture '{tex_name}' không nhúng Base64 và không tìm thấy file PNG bên ngoài.{Colors.RESET}")

    if particle_key is not None:
        java_textures["particle"] = particle_key
    elif "0" in java_textures:
        java_textures["particle"] = "#0"

    return java_textures, tex_index_map, tex_id_map, tex_uv_sizes, tex_explicit_uv, res_w, res_h


def _validate_generated_pack(
    java_model,
    tex_dir,
    yml_file_path,
    namespace,
    allow_arbitrary_angles,
    allow_on_shelf=False,
):
    issues = []

    textures = java_model.get("textures", {})
    for idx, el in enumerate(java_model.get("elements", [])):
        for key in ("from", "to"):
            coords = el.get(key, [])
            for val in coords:
                if val < -16.0 - 1e-4 or val > 32.0 + 1e-4:
                    issues.append(f"Element [{idx}] '{key}' vượt giới hạn [-16, 32]: {val}")

        if "rotation" in el:
            rot = el["rotation"]
            for val in rot.get("origin", []):
                if val < -16.0 - 1e-4 or val > 32.0 + 1e-4:
                    issues.append(f"Element [{idx}] rotation.origin vượt giới hạn [-16, 32]: {val}")
            axis = rot.get("axis")
            angle = rot.get("angle")
            if axis not in CARDINAL_AXES:
                issues.append(f"Element [{idx}] trục xoay không hợp lệ: {axis}")
            if angle is None or angle < -45.0 - 1e-4 or angle > 45.0 + 1e-4:
                issues.append(f"Element [{idx}] góc xoay ngoài [-45, 45]: {angle}")
            elif not allow_arbitrary_angles and angle not in VALID_JAVA_ANGLES:
                issues.append(f"Element [{idx}] góc xoay {angle} không hợp lệ cho MC < 1.21.6")

        faces = el.get("faces", {})
        if not isinstance(faces, dict) or len(faces) == 0 or len(faces) > 6:
            issues.append(f"Element [{idx}] phải có từ 1 đến 6 mặt (hiện tại: {len(faces) if isinstance(faces, dict) else 0})")
            continue

        for face_name, face_data in faces.items():
            raw_uv = face_data.get("uv")
            if isinstance(raw_uv, (list, tuple)):
                for uv_val in raw_uv:
                    if uv_val < -1e-4 or uv_val > 16.0 + 1e-4:
                        issues.append(f"Element [{idx}] face '{face_name}' có UV ngoài [0, 16]: {uv_val}")
            tex_var = face_data.get("texture", "")
            visited = set()
            while isinstance(tex_var, str) and tex_var.startswith("#") and tex_var[1:] in textures:
                if tex_var in visited:
                    break
                visited.add(tex_var)
                tex_var = textures[tex_var[1:]]
            if isinstance(tex_var, str) and tex_var != "#missing":
                if tex_var.startswith("#"):
                    issues.append(f"Element [{idx}] face '{face_name}' thiếu texture '{tex_var}'")
                elif ":" in tex_var:
                    ns_part, rel_part = tex_var.split(":", 1)
                    if ns_part == namespace and rel_part.startswith("item/"):
                        png_name = rel_part.split("/", 1)[1] + ".png"
                        if not (tex_dir / png_name).is_file():
                            issues.append(f"Thiếu file ảnh: {png_name}")

    allowed_display = set(VALID_DISPLAY_KEYS_BASE)
    if allow_on_shelf:
        allowed_display.add("on_shelf")
    for ctx_key, ctx_val in (java_model.get("display") or {}).items():
        if ctx_key not in allowed_display:
            issues.append(f"Display key '{ctx_key}' không được Minecraft hỗ trợ ở phiên bản này")
        elif isinstance(ctx_val, dict):
            for t_val in ctx_val.get("translation", []):
                if t_val < -80.0 - 1e-4 or t_val > 80.0 + 1e-4:
                    issues.append(f"Display '{ctx_key}' translation ngoài [-80, 80]: {t_val}")
            for s_val in ctx_val.get("scale", []):
                if s_val < -4.0 - 1e-4 or s_val > 4.0 + 1e-4:
                    issues.append(f"Display '{ctx_key}' scale ngoài [-4, 4]: {s_val}")

    if yaml is not None:
        try:
            with open(yml_file_path, "r", encoding="utf-8") as f:
                yaml.safe_load(f)
        except Exception as e:
            issues.append(f"Lỗi cú pháp YAML: {e}")

    # Optional cross-check with checker.py only if its dependencies are already installed
    if importlib.util.find_spec("tqdm") is not None and importlib.util.find_spec("yaml") is not None:
        try:
            import checker
            yml_errs, _ = checker.check_yml_file(str(yml_file_path))
            for err in yml_errs:
                issues.append(err.get("desc", str(err)))
            json_errs, _ = checker.check_layer_2_json(
                java_model,
                allow_arbitrary_angles=allow_arbitrary_angles,
                allow_on_shelf=allow_on_shelf,
            )
            for err in json_errs:
                issues.append(err.get("msg", str(err)))
        except Exception:
            pass

    return issues


# ==============================================================================
# Main Converter
# ==============================================================================

def convert_bbmodel_to_ia(
    bbmodel_path,
    namespace,
    item_name,
    sv_version="1.20.4",
    ia_version="4",
    cat_name=None,
    output_dir=None,
):
    bb_path = Path(bbmodel_path)
    if not bb_path.is_file():
        print(f"{Colors.RED}[!] Không tìm thấy file {bbmodel_path}{Colors.RESET}")
        return False

    try:
        with open(bb_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print(f"{Colors.RED}[!] Lỗi đọc BBModel JSON: {e}{Colors.RESET}")
        return False

    if not isinstance(data, dict):
        print(f"{Colors.RED}[!] File BBModel không hợp lệ.{Colors.RESET}")
        return False

    # Reject Mesh models
    if data.get("meshes"):
        print(f"{Colors.RED}[!] LỖI TỪ CHỐI MODEL: File .bbmodel này đang sử dụng MESH (hình khối tự do).{Colors.RESET}")
        print(f"{Colors.RED}    Minecraft Java CHỈ hỗ trợ các khối lập phương (Cubes/Boxes).{Colors.RESET}")
        return False

    for el in data.get("elements", []):
        if isinstance(el, dict) and el.get("type") == "mesh":
            print(f"{Colors.RED}[!] LỖI TỪ CHỐI MODEL: Model có chứa Element dạng MESH. Minecraft Java không hỗ trợ MESH!{Colors.RESET}")
            return False

    namespace = sanitize_identifier(namespace, "custom_pack")
    item_name = sanitize_identifier(item_name, "custom_item")
    if cat_name is not None:
        cat_name = sanitize_identifier(cat_name, "custom_category")

    allow_arbitrary_angles = parse_sv_allows_arbitrary_angles(sv_version)
    allow_on_shelf = parse_sv_allows_on_shelf(sv_version)
    is_ia_v3 = str(ia_version).strip().startswith("3")

    out_path = Path(output_dir) if output_dir else (bb_path.parent / f"ItemsAdder_Output_{item_name}")
    if out_path.exists():
        shutil.rmtree(out_path)
    out_path.mkdir(parents=True, exist_ok=True)

    if is_ia_v3:
        res_pack_dir = out_path / "data" / "resource_pack"
        ns_dir = res_pack_dir / "assets" / namespace
        cfg_dir = out_path / "data" / "itemsadder" / "items"
    else:
        res_pack_dir = out_path / "contents" / namespace / "resourcepack"
        ns_dir = res_pack_dir / "assets" / namespace
        cfg_dir = out_path / "contents" / namespace / "configs"

    tex_dir = ns_dir / "textures" / "item"
    mod_dir = ns_dir / "models" / "item"
    tex_dir.mkdir(parents=True, exist_ok=True)
    mod_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir.mkdir(parents=True, exist_ok=True)

    print(f"\n{Colors.CYAN}[*] Đang phân tích BBModel: {bb_path.name}{Colors.RESET}")
    print(f"    Namespace: {namespace} | Item ID: {item_name} | Server: {sv_version} | IA: v{ia_version}")

    # 1. Extract textures
    java_textures, tex_index_map, tex_id_map, tex_uv_sizes, tex_explicit_uv, res_w, res_h = _extract_textures(
        data, bb_path.parent, tex_dir, namespace, item_name
    )

    # 2. Traverse outliner & convert cubes with exact 3D rotation preservation
    element_map = build_outliner_map(data)
    meta = data.get("meta", {}) if isinstance(data.get("meta"), dict) else {}
    box_uv_global = bool(meta.get("box_uv", False))
    model_format = str(meta.get("model_format", "") or "").lower()

    # In Blockbench java_block, exports always use global project resolution (res_w, res_h)
    # and ignore per-texture uv_width/uv_height (which can be 1x1 or 16x16 on pasted images).
    if model_format == "java_block":
        for tk in list(tex_uv_sizes.keys()):
            tex_uv_sizes[tk] = (res_w, res_h)

    java_elements = []
    rot_warnings = []
    skipped_empty_faces = 0

    for idx, el in enumerate(data.get("elements", [])):
        if not isinstance(el, dict):
            continue
        el_type = el.get("type", "cube")
        if el_type in NON_CUBE_ELEMENT_TYPES or el_type != "cube":
            continue
        if "from" not in el or "to" not in el:
            continue

        el_uuid = el.get("uuid")
        ancestors, parent_export = element_map.get(el_uuid, ([], True))
        if not parent_export or el.get("export", True) is False:
            continue

        raw_from = _parse_vec3(el["from"], [0.0, 0.0, 0.0])
        raw_to = _parse_vec3(el["to"], [0.0, 0.0, 0.0])
        from_pt = [min(raw_from[i], raw_to[i]) for i in range(3)]
        to_pt = [max(raw_from[i], raw_to[i]) for i in range(3)]

        inflate = float(el.get("inflate", 0.0) or 0.0)
        if abs(inflate) > 1e-8:
            from_pt = [v - inflate for v in from_pt]
            to_pt = [v + inflate for v in to_pt]

        java_faces = _convert_faces(
            el,
            from_pt,
            to_pt,
            tex_index_map,
            tex_id_map,
            tex_uv_sizes,
            res_w,
            res_h,
            box_uv_global,
        )
        if not java_faces:
            skipped_empty_faces += 1
            continue

        el_rot_mat, single_axis_info, el_origin, rescale = _extract_element_rotation(el)
        has_rotated_ancestor = any(
            abs(g_rot[0]) > 1e-7 or abs(g_rot[1]) > 1e-7 or abs(g_rot[2]) > 1e-7
            for _, g_rot in ancestors
        )

        java_el = {}

        if not has_rotated_ancestor and single_axis_info is not None and -45.0 <= single_axis_info[1] <= 45.0:
            axis, raw_angle = single_axis_info
            final_angle = raw_angle
            if not allow_arbitrary_angles:
                snapped = closest_angle(raw_angle)
                if abs(snapped - raw_angle) > 0.01:
                    rot_warnings.append(
                        f"Element [{idx}] '{el.get('name', idx)}': Góc {raw_angle:.2f}° -> {snapped}° (MC < 1.21.6)"
                    )
                final_angle = snapped

            if abs(final_angle) > 1e-5 and any(v < -16.0 or v > 32.0 for v in el_origin):
                R_fast = rot_axis(axis, final_angle)
                c_orig = [0.5 * (from_pt[i] + to_pt[i]) for i in range(3)]
                c_rot = mat_vec(R_fast, [c_orig[i] - el_origin[i] for i in range(3)])
                c_world = [c_rot[i] + el_origin[i] for i in range(3)]
                shift = [c_world[i] - c_orig[i] for i in range(3)]
                final_from = [from_pt[i] + shift[i] for i in range(3)]
                final_to = [to_pt[i] + shift[i] for i in range(3)]
                final_origin = c_world
            else:
                final_from = from_pt
                final_to = to_pt
                final_origin = el_origin

            java_el["from"] = clean_vec(final_from)
            java_el["to"] = clean_vec(final_to)
            if abs(final_angle) > 1e-5:
                rot_obj = {
                    "angle": clean_num(final_angle),
                    "axis": axis,
                    "origin": clean_vec(final_origin),
                }
                if rescale:
                    rot_obj["rescale"] = True
                java_el["rotation"] = rot_obj
            java_el["faces"] = java_faces
        else:
            R_total, t_total = compose_affine_transform(el_origin, el_rot_mat, ancestors)
            Q, axis, angle, warn_msg = decompose_rotation_for_java(
                R_total, allow_arbitrary_angles=allow_arbitrary_angles
            )
            if warn_msg:
                rot_warnings.append(f"Element [{idx}] '{el.get('name', idx)}': {warn_msg}")

            c_orig = [0.5 * (from_pt[i] + to_pt[i]) for i in range(3)]
            c_world_rot = mat_vec(R_total, c_orig)
            c_world = [c_world_rot[i] + t_total[i] for i in range(3)]

            baked_from, baked_to, baked_faces = bake_90_rotation_on_cube(
                from_pt, to_pt, java_faces, Q, c_orig
            )
            shift = [c_world[i] - c_orig[i] for i in range(3)]
            final_from = [baked_from[i] + shift[i] for i in range(3)]
            final_to = [baked_to[i] + shift[i] for i in range(3)]

            java_el["from"] = clean_vec(final_from)
            java_el["to"] = clean_vec(final_to)
            if axis is not None and abs(angle) > 1e-5:
                rot_obj = {
                    "angle": clean_num(angle),
                    "axis": axis,
                    "origin": clean_vec(c_world),
                }
                if rescale:
                    rot_obj["rescale"] = True
                java_el["rotation"] = rot_obj
            java_el["faces"] = baked_faces

        if el.get("shade") is False:
            java_el["shade"] = False
        if "light_emission" in el and el["light_emission"]:
            java_el["light_emission"] = int(el["light_emission"])

        java_elements.append(java_el)

    if skipped_empty_faces:
        print(
            f"  {Colors.YELLOW}[!] Đã bỏ qua {skipped_empty_faces} khối không có mặt gắn texture nào "
            f"(tránh lỗi Minecraft 'faces: {{}}').{Colors.RESET}"
        )

    if rot_warnings:
        print(f"  {Colors.YELLOW}[!] Lưu ý về góc xoay ({len(rot_warnings)}):{Colors.RESET}")
        for w in rot_warnings[:10]:
            print(f"      - {w}")
        if len(rot_warnings) > 10:
            print(f"      ... và {len(rot_warnings) - 10} cảnh báo khác.")

    # 3. Fit bounds non-destructively into [-16, 32]
    bounds_msg = fit_elements_to_java_bounds(java_elements)
    if bounds_msg:
        print(f"  {Colors.YELLOW}[*] {bounds_msg}{Colors.RESET}")

    # 4. Build Java JSON Model
    java_model = {
        "credit": "Auto-converted from BBModel to ItemsAdder",
        "textures": java_textures,
        "elements": java_elements,
    }
    if res_w != 16 or res_h != 16:
        java_model["texture_size"] = [res_w, res_h]
    if data.get("ambientocclusion") is False:
        java_model["ambientocclusion"] = False
    gui_light = data.get("gui_light") or meta.get("gui_light")
    if gui_light in ("front", "side"):
        java_model["gui_light"] = gui_light
    if isinstance(data.get("display"), dict) and data["display"]:
        clean_disp, stripped_disp = sanitize_display(data["display"], sv_version)
        if stripped_disp:
            print(
                f"  {Colors.YELLOW}[!] Đã loại bỏ display key không hỗ trợ trên MC {sv_version}: "
                f"{', '.join(stripped_disp)}{Colors.RESET}"
            )
        if clean_disp:
            java_model["display"] = clean_disp

    model_file_path = mod_dir / f"{item_name}.json"
    with open(model_file_path, "w", encoding="utf-8") as f:
        json.dump(java_model, f, indent=4)
    print(f"  {Colors.GREEN}+ Đã tạo model JSON: {model_file_path}{Colors.RESET}")

    # 5. Create ItemsAdder YML Config
    yml_content = (
        f"info:\n"
        f"  namespace: {namespace}\n"
        f"items:\n"
        f"  {item_name}:\n"
        f"    display_name: \"&f{item_name.replace('_', ' ').title()}\"\n"
        f"    permission: {namespace}.{item_name}\n"
        f"    resource:\n"
        f"      material: PAPER\n"
        f"      generate: false\n"
        f"      model_path: item/{item_name}\n"
    )
    if cat_name:
        yml_content += (
            f"categories:\n"
            f"  {cat_name}:\n"
            f"    enabled: true\n"
            f"    icon: {namespace}:{item_name}\n"
            f"    name: \"&f{cat_name.replace('_', ' ').title()}\"\n"
            f"    items:\n"
            f"      - {namespace}:{item_name}\n"
        )

    yml_file_path = cfg_dir / f"{item_name}.yml"
    with open(yml_file_path, "w", encoding="utf-8") as f:
        f.write(yml_content)
    print(f"  {Colors.GREEN}+ Đã tạo config YML: {yml_file_path}{Colors.RESET}")

    # 6. Create pack.mcmeta only for IA v3 (IA v4 manages pack.mcmeta during /iazip)
    if is_ia_v3:
        mcmeta_path = res_pack_dir / "pack.mcmeta"
        with open(mcmeta_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "pack": {
                        "pack_format": get_pack_format(sv_version),
                        "description": f"Auto Generated for {sv_version}",
                    }
                },
                f,
                indent=4,
            )

    # 7. Non-destructive validation
    print(f"\n{Colors.CYAN}===================================================={Colors.RESET}")
    print(f"{Colors.YELLOW}[*] ĐANG KIỂM TRA TÍNH HỢP LỆ PACK...{Colors.RESET}")
    issues = _validate_generated_pack(
        java_model,
        tex_dir,
        yml_file_path,
        namespace,
        allow_arbitrary_angles,
        allow_on_shelf=allow_on_shelf,
    )
    if issues:
        print(f"{Colors.YELLOW}[!] Phát hiện {len(issues)} cảnh báo/lỗi:{Colors.RESET}")
        for issue in issues:
            print(f"    - {issue}")
    else:
        print(f"{Colors.GREEN}[✓] Kiểm tra hoàn tất: Model, Texture và YML đều chuẩn ItemsAdder!{Colors.RESET}")

    print(f"\n{Colors.CYAN}===================================================={Colors.RESET}")
    print(f"{Colors.GREEN}HOÀN TẤT ĐÓNG GÓI ITEMSADDER!{Colors.RESET}")
    if str(ia_version).strip().startswith("3"):
        print(f"Phiên bản IA: {ia_version} (Cấu trúc data/...)")
    else:
        print(f"Phiên bản IA: {ia_version} (Cấu trúc contents/...)")
    print(f"Thư mục đầu ra: {out_path.resolve()}")
    print("Copy toàn bộ bên trong thư mục trên vào thư mục plugins/ItemsAdder/ trên server, rồi chạy /iazip.")
    return True


if __name__ == "__main__":
    print(f"{Colors.CYAN}====================================================")
    print("       TẠO PACK ITEMSADDER TỪ FILE BBMODEL          ")
    print("                    by khang0811                    ")
    print(f"===================================================={Colors.RESET}")

    parser = argparse.ArgumentParser(description="BBModel to ItemsAdder Converter")
    parser.add_argument("bbmodel", nargs="?", help="Đường dẫn đến file .bbmodel")
    parser.add_argument("--namespace", default=None, help="Namespace / tên thư mục pack")
    parser.add_argument("--name", default=None, help="Item ID trong ItemsAdder")
    parser.add_argument("--sv", default=None, help="Phiên bản Server (VD: 1.20.4, 1.21.6)")
    parser.add_argument("--ia", default=None, help="Phiên bản ItemsAdder (3 hoặc 4)")
    parser.add_argument("--category", default=None, help="Tên danh mục phân loại (tùy chọn)")
    parser.add_argument("--output", default=None, help="Thư mục đầu ra (tùy chọn)")
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Chạy không hỏi thêm tham số qua bàn phím",
    )
    parser.add_argument(
        "--no-pause",
        action="store_true",
        help="Không chờ nhấn Enter sau khi xong (hữu ích khi gọi từ .bat có sẵn pause)",
    )

    args = parser.parse_args()

    is_interactive = (not args.non_interactive) and (
        not args.bbmodel or (args.name is None and args.namespace is None)
    )

    if is_interactive:
        bb_path = args.bbmodel
        if not bb_path:
            bb_path = input("Kéo thả file .bbmodel vào đây: ").strip().strip('"').strip("'")
        else:
            bb_path = bb_path.strip().strip('"').strip("'")
            print(f"File BBModel: {bb_path}")

        if not bb_path or not bb_path.lower().endswith(".bbmodel"):
            print(f"{Colors.RED}[!] Vui lòng cung cấp file .bbmodel hợp lệ!{Colors.RESET}")
            sys.exit(1)

        default_item_id = sanitize_identifier(Path(bb_path).stem, "custom_item")

        ns = args.namespace
        if ns is None:
            ns = input("\nNhập tên thư mục pack (Namespace) [Mặc định: custom_pack]: ").strip()
            if not ns:
                ns = "custom_pack"

        name = args.name
        if name is None:
            name = input(f"Nhập Item ID [Mặc định: {default_item_id}]: ").strip()
            if not name:
                name = default_item_id

        sv_ver = args.sv
        if sv_ver is None:
            sv_ver = input("Phiên bản Server (VD: 1.20.4, 1.21.6) [Mặc định: 1.20.4]: ").strip()
            if not sv_ver:
                sv_ver = "1.20.4"

        ia_ver = args.ia
        if ia_ver is None:
            ia_ver = input("Phiên bản ItemsAdder (3 hoặc 4) [Mặc định: 4]: ").strip()
            if not ia_ver:
                ia_ver = "4"

        cat_name = args.category
        if cat_name is None:
            ask_cat = input("Tạo thư mục phân loại trong menu ItemsAdder không? (1: Có, 2: Không) [Mặc định: 2]: ").strip()
            if ask_cat == "1":
                cat_name = input("Nhập tên thư mục phân loại (VD: VuKhi, TrangBi...): ").strip()
                if not cat_name:
                    cat_name = "custom_category"

        ok = convert_bbmodel_to_ia(bb_path, ns, name, sv_ver, ia_ver, cat_name, args.output)
        if not args.no_pause:
            input("\nNhấn Enter để thoát...")
        sys.exit(0 if ok else 1)
    else:
        default_item_id = sanitize_identifier(Path(args.bbmodel).stem, "custom_item")
        ok = convert_bbmodel_to_ia(
            args.bbmodel,
            args.namespace or "custom_pack",
            args.name or default_item_id,
            args.sv or "1.20.4",
            args.ia or "4",
            args.category,
            args.output,
        )
        sys.exit(0 if ok else 1)
