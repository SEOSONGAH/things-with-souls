"""Prepare the shipped blue-screen clips for the optional browser projector."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VIDEOS = ROOT / "videos"
CACHE = ROOT / ".web_media"


def cache_path(src):
    stat = src.stat()
    key = f"v1/{src.relative_to(VIDEOS).as_posix()}/{stat.st_size}/{stat.st_mtime_ns}"
    return CACHE / (hashlib.sha256(key.encode()).hexdigest() + src.suffix)


def web_path(path):
    """Called once per HTTP request. Keep the server standard-library only."""
    src = Path(path)
    if VIDEOS in src.parents and src.suffix.lower() in {".mp4", ".jpg"}:
        try:
            cached = cache_path(src)
            if cached.is_file():
                return str(cached)
        except OSError:
            pass
    return path


def alpha_table(cb, cr, span):
    import numpy as np
    u, v = np.ogrid[:256, :256]
    t = np.clip((np.hypot(u - cb, v - cr) / span - 0.10) / 0.12, 0, 1)
    return (255 * t * t * (3 - 2 * t)).round().astype(np.uint8)


def prepare_image(src, dst):
    import cv2
    import numpy as np
    rgb = cv2.imdecode(np.fromfile(src, np.uint8), cv2.IMREAD_COLOR)
    _, cr, cb = cv2.split(cv2.cvtColor(rgb, cv2.COLOR_BGR2YCrCb))
    a = alpha_table(203, 85, 255)[cb, cr]
    black = cv2.multiply(rgb, cv2.merge([a, a, a]), scale=1/255)
    cv2.imencode(".jpg", black, [cv2.IMWRITE_JPEG_QUALITY, 97])[1].tofile(dst)


def prepare_video(src, dst):
    import av
    import cv2
    import numpy as np

    # Shipped H.264 clips use limited-range BT.709 YUV420p. Process the chroma
    # planes at their native size, without an RGB round trip or a resolution cut.
    lut = alpha_table(191, 94, 224)
    with av.open(str(src)) as inp, av.open(str(dst), "w", format="mp4", options={"movflags": "+faststart"}) as out:
        video = inp.streams.video[0]
        audio = inp.streams.audio[0]
        enc = out.add_stream("libx264", rate=video.average_rate)
        enc.width, enc.height, enc.pix_fmt = video.width, video.height, "yuv420p"
        enc.options = {"preset": "veryfast", "crf": "17", "threads": "4",
                       "x264-params": "colorprim=bt709:transfer=bt709:colormatrix=bt709"}
        sound = out.add_stream(template=audio)
        for packet in inp.demux(video, audio):
            if packet.stream == audio:
                if packet.dts is not None:
                    packet.stream = sound
                    out.mux(packet)
                continue
            for frame in packet.decode():
                y, u, v = [np.ndarray((p.height, p.width), np.uint8, buffer=p, strides=(p.line_size, 1))
                           for p in frame.planes]
                a = lut[u, v]
                mask = cv2.resize(a, (frame.width, frame.height))
                result = av.VideoFrame(frame.width, frame.height, "yuv420p")
                result.pts, result.time_base = frame.pts, frame.time_base
                # Write fresh buffers so reference frames used by the decoder stay intact.
                neutral = cv2.multiply(255 - a, 128/255)
                result.planes[0].update(cv2.add(cv2.multiply(cv2.subtract(y, 16), mask, scale=1/255), 16))
                for plane, channel in zip(result.planes[1:], (u, v)):
                    plane.update(cv2.add(cv2.multiply(channel, a, scale=1/255), neutral))
                out.mux(enc.encode(result))
        out.mux(enc.encode())


def main():
    import cv2
    cv2.setNumThreads(2)
    manifest = json.loads(Path(__file__).with_name("blue_assets.json").read_text(encoding="utf-8"))
    CACHE.mkdir(exist_ok=True)
    for name, digest in manifest.items():
        src = VIDEOS / name
        if not src.is_file():
            continue
        dst = cache_path(src)
        if dst.exists() or hashlib.sha256(src.read_bytes()).hexdigest() != digest:
            continue
        print("Preparing", name, flush=True)
        temp = dst.with_suffix(".part")
        try:
            (prepare_image if src.suffix.lower() == ".jpg" else prepare_video)(src, temp)
            if cache_path(src) == dst:
                temp.replace(dst)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
