"""Compare the protected product in a background edit at a bounded working size."""
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from .archive import file_hash, noticeably_changed
from .product_sources import catalog_module


def _read(path):
    with Image.open(path) as original:
        image = ImageOps.exif_transpose(original).convert("RGBA")
        image.thumbnail((640, 640), Image.Resampling.LANCZOS)
    rgba = np.asarray(image)
    rgb = np.array(image.convert("RGB"))
    alpha = rgba[:, :, 3]
    if (alpha < 32).mean() > .03:
        return rgb, (alpha > 160).astype("uint8"), "alpha"

    # Estimate a studio backdrop only when nearly all four edges agree.
    border = np.concatenate((rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1])).astype("float32")
    tone = np.median(border, axis=0)
    if np.quantile(np.abs(border - tone).max(axis=1), .93) < 18:
        difference = np.abs(rgb.astype("float32") - tone).max(axis=2)
        mask = (difference > 28).astype("uint8")
        # Enclose white text, printing and white patches inside the silhouette.
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        mask[:] = 0
        for contour in contours:
            if cv2.contourArea(contour) >= max(12, mask.size * .0002):
                cv2.drawContours(mask, [contour], -1, 1, cv2.FILLED)
        return rgb, mask, "studio"

    try:
        prior = catalog_module("sahne_maske_modeli").predict_mask(image)
    except (ValueError, OSError, cv2.error):
        prior = None
    mask = np.zeros(alpha.shape, "uint8") if prior is None else (prior > 160).astype("uint8")
    return rgb, mask, "model"


def _usable(mask):
    return int(mask.sum()) >= 150 and .012 < mask.mean() < .91


def _alignment(source, mask, candidate, other):
    # Fit only uniform scale, rotation and translation. Allowing shear would
    # conceal changes to the proportions of the product.
    sift = cv2.SIFT_create(nfeatures=700)
    a, da = sift.detectAndCompute(cv2.cvtColor(source, cv2.COLOR_RGB2GRAY), mask)
    b, db = sift.detectAndCompute(cv2.cvtColor(candidate, cv2.COLOR_RGB2GRAY), None)
    if da is not None and db is not None and len(db) >= 2:
        pairs = cv2.BFMatcher().knnMatch(da, db, k=2)
        good = [m for m, n in pairs if m.distance < .73 * n.distance]
        if len(good) >= 6:
            src = np.float32([a[m.queryIdx].pt for m in good])
            dst = np.float32([b[m.trainIdx].pt for m in good])
            transform, valid = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=2.5)
            if transform is not None and valid.sum() >= 6:
                hull = cv2.convexHull(src[valid.ravel() != 0])
                if cv2.contourArea(hull) > .04 * mask.sum():
                    return transform, True
    if not _usable(other):
        return None, False
    x, y, w, h = cv2.boundingRect(mask)
    X, Y, W, H = cv2.boundingRect(other)
    scale = min(W / w, H / h)
    return np.float32([[scale, 0, X + W/2 - scale*(x+w/2)],
                       [0, scale, Y + H/2 - scale*(y+h/2)]]), False


def compare_product(reference, candidate, *, prompt=""):
    src, mask, method = _read(reference)
    out, other, other_method = _read(candidate)
    uncertain = {"verdict": "uncertain", "reason": "Ürün sınırı veya eşleşmesi güvenilir biçimde belirlenemedi."}
    if not _usable(mask):
        return uncertain
    if np.ptp(out.reshape(-1, 3), axis=0).max() <= 8:
        return {"verdict": "reject", "reason": "Sonuç tek renkli. Kaynaktaki ürün görünmüyor."}
    transform, matched = _alignment(src, mask, out, other)
    if transform is None:
        return uncertain
    size = (out.shape[1], out.shape[0])
    projected = cv2.warpAffine(mask, transform, size, flags=cv2.INTER_NEAREST)
    expected_area = mask.sum() * float(np.linalg.det(transform[:, :2]))
    if projected.sum() < .93 * expected_area:
        if matched:
            return {"verdict": "reject", "reason": "Kaynak üründeki bir bölüm sonuçta kadraj dışında kalmış."}
        return uncertain
    interior = cv2.erode(projected, np.ones((5, 5), "uint8")).astype(bool)
    if interior.sum() < 120:
        return uncertain
    aligned = cv2.warpAffine(src, transform, size)
    def smooth(image):
        return cv2.GaussianBlur(image, (5, 5), 1.2).astype("int16")
    difference = np.abs(smooth(aligned) - smooth(out)).max(axis=2)
    # Detect both a widespread recolouring and a localized missing part/label.
    altered = ((difference > 48) & interior).astype("uint8")
    changed = float(altered.sum() / interior.sum())
    regions = cv2.connectedComponentsWithStats(cv2.morphologyEx(
        altered, cv2.MORPH_OPEN, np.ones((3, 3), "uint8")))[2][1:]
    largest = max((r[cv2.CC_STAT_AREA] for r in regions), default=0) / interior.sum()
    metrics = {"product_changed": round(changed, 3), "largest_change": round(float(largest), 3)}
    model_mask = "model" in (method, other_method)
    if model_mask and not matched:
        # The model box alone cannot distinguish a shifted object from a
        # deformed one. Leave uncertain placements to the side-by-side review.
        return dict(metrics, **uncertain)
    # Several short strokes of a missing label may never form one large region.
    # Check the density of missing edges within the same interior patch.
    protected = cv2.erode(interior.astype("uint8"), np.ones((5, 5), "uint8"))
    def edges(image):
        return (cv2.Canny(cv2.cvtColor(image, cv2.COLOR_RGB2GRAY), 55, 125) > 0).astype("uint8")
    before = edges(aligned) & protected
    after = cv2.dilate(edges(out), np.ones((5, 5), "uint8"))
    def count_in_patch(values):
        return cv2.boxFilter(values, cv2.CV_32F, (29, 29), normalize=False)
    strokes = count_in_patch(before)
    missing = count_in_patch(before * (1 - after))
    erased = (strokes >= 36) & (missing >= .78 * strokes) & (count_in_patch(altered) > 100)
    if _usable(other) and "model" not in (method, other_method):
        overlap = (projected & other).sum() / (projected | other).sum()
        if overlap < .83:
            return dict(metrics, verdict="reject", reason="Ürünün dış şekli, oranı veya parça sayısı değişmiş.")
    if erased.any():
        # Existing recipes can explicitly request erasing the brand. A small
        # lost inscription cannot reliably be identified as the logo by pixels.
        logo_instruction = "marka adlarını ve logolarını kendin tespit edip sil"
        if changed < .075 and logo_instruction in prompt.lower():
            return dict(metrics, verdict="uncertain", reason="Baskı değişikliğinin istenen logo silme işlemiyle sınırlı olduğu doğrulanamadı.")
        return dict(metrics, verdict="reject", reason="Ürünün içindeki baskı veya çizgi ayrıntıları kaybolmuş.")
    if changed > .20 or largest > (.045 if model_mask else .018):
        return dict(metrics, verdict="reject", reason="Ürünün rengi, baskısı veya bir parçası kaynakla eşleşmedi.")
    if changed > .055 or largest > .012:
        return dict(metrics, **uncertain)
    if method == other_method == "studio":
        original = cv2.resize(src, size)
        exterior = (cv2.resize(mask, size, interpolation=cv2.INTER_NEAREST) | other) == 0
        if exterior.mean() > .12:
            backdrop = np.abs(original.astype("int16") - out).max(axis=2)[exterior]
            if np.quantile(backdrop, .98) < 4:
                return dict(metrics, verdict="reject", reason="Ürün dışındaki arka plan kaynakla aynı kalmış.")
    return dict(metrics, verdict="pass", reason="Ürün karşılaştırmasında belirgin bozulma saptanmadı.")


def check_files(source_path, reference_id, output_path, *, prompt=""):
    source = Path(source_path)
    if file_hash(source) != reference_id:
        raise ValueError("Kaynak fotoğrafın içeriği değişti. Karşılaştırma durduruldu.")
    if not noticeably_changed(source, output_path):
        return {"verdict": "reject", "reason": "Görsel kaynakla aynı görünüyor. Arka plan değişmemiş."}
    try:
        return compare_product(source, output_path, prompt=prompt)
    except cv2.error:
        return {"verdict": "uncertain", "reason": "Ürün güvenilir biçimde karşılaştırılamadı."}

