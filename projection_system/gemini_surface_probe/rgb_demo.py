"""RGB-only synthetic cup with a handle hole for interaction checks."""
import cv2
import numpy as np
from rgb_camera import RGBFrame


def make_rgb_demo():
    rng = np.random.default_rng(42)
    image = np.full((480, 640, 3), (62, 80, 95), np.uint8)
    image[350:] = (95, 115, 135)
    cv2.rectangle(image, (230, 175), (300, 295), (205, 211, 216), -1)
    cv2.rectangle(image, (249, 195), (285, 275), (62, 80, 95), -1)
    body = np.array([[280, 130], [400, 130], [386, 360], [295, 360]])
    cv2.fillPoly(image, [body], (205, 211, 216))
    cv2.ellipse(image, (340, 130), (60, 12), 0, 0, 360, (175, 182, 188), -1)
    cv2.rectangle(image, (45, 240), (145, 360), (130, 90, 45), -1)
    noise = rng.normal(0, 1.5, image.shape)
    image = np.clip(image.astype(float) + noise, 0, 255).astype(np.uint8)
    cv2.putText(image, 'SYNTHETIC RGB DEMO', (15, 28), cv2.FONT_HERSHEY_SIMPLEX,
                0.6, (240, 240, 240), 1, cv2.LINE_AA)
    return RGBFrame(image, {'source': 'synthetic_rgb_demo', 'enabled_streams': ['color'],
                            'depth_used': False}), (215, 105, 205, 275)
