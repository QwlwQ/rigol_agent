"""Geometry for the read-only screen diagnostics."""
from pathlib import Path

import cv2
import numpy as np


REGISTRATION_XML = (Path(__file__).resolve().parents[3] /
                    "RIGOL/ws_siasun-1.3/ws_siasun-1.3/src/vision_test/configs/screen_registration.xml")


def read_screen_affine():
    storage = cv2.FileStorage(str(REGISTRATION_XML), cv2.FILE_STORAGE_READ)
    try:
        matrix = storage.getNode("INDUSTRIAL_TO_D435_RECT").mat() if storage.isOpened() else None
    finally:
        storage.release()
    if matrix is None or matrix.shape != (2, 3) or matrix.dtype != np.float64 or not np.isfinite(matrix).all():
        raise ValueError(f"屏幕配准矩阵缺失或无效：{REGISTRATION_XML}")
    return matrix


def quarter_turn(vector):
    return np.array([-vector[1], vector[0]])


def screen_geometry(raw, detect, warp, *, fallback=None):
    """Reproduce Screen::findScreenGradient and expandQuadrilateral on saved pixels."""
    blur = max(1, detect["grad_blur"] | 1)
    image = cv2.GaussianBlur(np.asarray(raw), (blur, blur), 0)
    k = detect["grad_kernel_size"]
    k = k if k in (1, 3, 5, 7) else 3
    gx = cv2.Sobel(image, cv2.CV_32F, 1, 0, ksize=k)
    gy = cv2.Sobel(image, cv2.CV_32F, 0, 1, ksize=k)
    grad = cv2.magnitude(gx, gy).max(axis=2)
    mask = np.uint8(grad > detect["grad_threshold"]) * 255
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    corners = None
    largest = 0
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < detect["grad_min_area"] or area <= largest:
            continue
        quad = cv2.approxPolyDP(contour, cv2.arcLength(contour, True) * 0.02, True)
        if len(quad) == 4 and cv2.isContourConvex(quad):
            corners, largest = quad.reshape(4, 2), area
    method = "gradient"
    if corners is None:
        if fallback is None:
            raise ValueError("原图未重现屏幕四边形")
        corners = np.asarray(fallback)
        method = "rgbd_fixed_fallback"
    ordered = sorted(corners, key=lambda p: p[1])
    tl, tr = sorted(ordered[:2], key=lambda p: p[0])
    bl, br = sorted(ordered[2:], key=lambda p: p[0])
    top = -warp["top_scale"] * quarter_turn(tr - tl)
    bottom = warp["bottom_scale"] * quarter_turn(br - bl)
    left = warp["left_scale"] * quarter_turn(bl - tl)
    right = -warp["right_scale"] * quarter_turn(br - tr)
    src = np.float32([tl + top + left, tr + top + right, br + bottom + right, bl + bottom + left])
    w, h = warp["width"] - 1, warp["height"] - 1
    if min(w, h) <= 0:
        raise ValueError("无效的矫正图尺寸")
    matrix = cv2.getPerspectiveTransform(src, np.float32([(0, 0), (w, 0), (w, h), (0, h)]))
    return np.float32([tl, tr, br, bl]), src, matrix, method
