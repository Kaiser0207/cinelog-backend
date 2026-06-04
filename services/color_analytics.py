"""
color_analytics.py
非同步、best-effort 的電影主色調萃取服務。
使用 scikit-learn KMeans，不使用 ColorThief。
"""

import io
import logging
import requests
import numpy as np
from PIL import Image
from sklearn.cluster import KMeans

logger = logging.getLogger(__name__)

# ── 品質過濾常數 ──────────────────────────────────────────
MIN_SATURATION = 50   # 過濾近灰色（0–255 scale）
MIN_VALUE      = 20   # 過濾過暗顏色
MAX_VALUE      = 235  # 過濾過亮顏色（近白）
N_COLORS       = 5    # 萃取顏色數量
IMAGE_RESIZE   = (200, 300)  # 縮圖加速，符合海報 2:3 比例

def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)

def _color_distance(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    return sum((a - b) ** 2 for a, b in zip(rgb1, rgb2)) ** 0.5

def _is_quality_color(rgb: tuple[int, int, int]) -> bool:
    """過濾低品質顏色（過暗、過亮、近灰）"""
    r, g, b = rgb
    # 簡易 HSV Value
    v = max(r, g, b)
    # 簡易 Saturation
    s = (max(r, g, b) - min(r, g, b)) if v > 0 else 0
    return MIN_VALUE < v < MAX_VALUE and s >= MIN_SATURATION

def extract_palette_from_url(image_url: str) -> list[str] | None:
    """
    從 URL 下載圖片，萃取 top-N 主色調。
    優先選擇高飽和度、中等亮度的「主視覺/特徵色」，而非大面積暗淡背景色。
    成功回傳 hex list。
    任何錯誤回傳 None，不 raise exception（best-effort）。
    """
    try:
        response = requests.get(image_url, timeout=8)
        response.raise_for_status()

        img = Image.open(io.BytesIO(response.content)).convert("RGB")
        img = img.resize(IMAGE_RESIZE, Image.LANCZOS)

        pixels = np.array(img).reshape(-1, 3).astype(float)

        # KMeans 聚類
        k = min(N_COLORS * 3, len(pixels))  # 多取幾個，以利篩選與排序
        kmeans = KMeans(n_clusters=k, n_init=5, random_state=42)
        kmeans.fit(pixels)

        labels      = kmeans.labels_
        centers     = kmeans.cluster_centers_.astype(int)
        counts      = np.bincount(labels)

        # 計分邏輯：兼顧「佔比」與「飽和度/明度（視覺顯眼度）」
        # score = 佔比 + 2.0 * 飽和度 * 明度偏好
        cluster_scores = []
        total_pixels = len(pixels)
        for idx in range(len(centers)):
            rgb = tuple(centers[idx])
            r, g, b = rgb
            v = max(r, g, b)
            s = (max(r, g, b) - min(r, g, b)) if v > 0 else 0

            size_norm = counts[idx] / total_pixels
            sat_norm = s / 255.0
            val_norm = v / 255.0

            # 讓亮度在 0.5 左右（中等亮度）的顏色獲得加權，避免極亮/極暗顏色搶戲
            brightness_factor = 1.0 - abs(val_norm - 0.5)

            # 綜合計分：加重飽和度與明度係數，使其更具視覺張力
            score = size_norm + 2.0 * sat_norm * brightness_factor
            cluster_scores.append((score, idx, rgb))

        # 依分數從高到低排序
        cluster_scores.sort(key=lambda x: x[0], reverse=True)
        sorted_idx = [x[1] for x in cluster_scores]

        palette = []
        palette_rgbs = []
        fallback = []
        for idx in sorted_idx:
            rgb = tuple(centers[idx])
            hex_color = _rgb_to_hex(rgb)
            fallback.append(hex_color)
            if _is_quality_color(rgb):
                if all(_color_distance(rgb, existing) > 60 for existing in palette_rgbs):
                    palette.append(hex_color)
                    palette_rgbs.append(rgb)
            if len(palette) == N_COLORS:
                break

        # Fallback: 確保在過濾過度時仍能補足 N_COLORS 個顏色
        if len(palette) < N_COLORS:
            for idx in sorted_idx:
                rgb = tuple(centers[idx])
                hex_color = _rgb_to_hex(rgb)
                if hex_color not in palette:
                    if all(_color_distance(rgb, existing) > 40 for existing in palette_rgbs):
                        palette.append(hex_color)
                        palette_rgbs.append(rgb)
                if len(palette) == N_COLORS:
                    break

        if not palette:
            logger.warning("color_analytics: no quality colors found for %s", image_url)
            return None

        return palette

    except Exception as exc:
        logger.error("color_analytics: extraction failed for %s — %s", image_url, exc)
        return None
