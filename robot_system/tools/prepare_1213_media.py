"""Build the 12/13 visuals with the earlier audio in a NEW staging folder.

From the repository root, using the projection environment (PyAV 12.3, Pillow):
    python robot_system/tools/prepare_1213_media.py ../ready-1213

Requires a local Git clone containing both revisions. No downloads or deployment.
The 34 MP4s and 4 basic JPGs preserve their paths relative to robot_system/videos.
The unchanged flame effect is not part of this update.
"""
import argparse
import hashlib
import io
import os
from pathlib import Path
import subprocess

import av
from PIL import Image


REPO = Path(__file__).resolve().parents[2]
VIDEOS = Path("robot_system/videos")
BEFORE = "a695bf238c7614dfce37a152aa6790e5f4f48002"
AFTER = "898f729c4ee82443f3a863f7be28b8a92ae60b8a"
CALENDAR = "[시나리오1]캘린더_1.mp4"
VOICE = ("projection_system/gemini_surface_probe/scenario_projects/starter/"
         "assets/supplied_intro_20261210/intro_04_calendar_voice.mp3")


def git(*args):
    return subprocess.check_output(
        ["git", "-C", str(REPO), *args],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
    )


def packets(stream):
    return (p for p in stream.container.demux(stream) if p.dts is not None)


def trace(stream):
    return [(p.pts * p.time_base if p.pts is not None else None,
             p.dts * p.time_base, hashlib.sha256(p).digest()) for p in packets(stream)]


def remux(video, audio, path):
    with av.open(io.BytesIO(video)) as new, av.open(io.BytesIO(audio)) as old:
        v, a = new.streams.video[0], old.streams.audio[0]
        if new.streams.audio or (v.width, v.height, v.average_rate) != (1080, 1080, 24):
            raise ValueError(f"Unexpected video format in {path.name}")
        if old.streams.video:
            ref = old.streams.video[0]
            if (ref.frames, ref.average_rate) != (v.frames, v.average_rate):
                raise ValueError(f"Original and replacement timing differ for {path.name}")
        with av.open(str(path), "w", format="mp4", options={"movflags": "+faststart"}) as out:
            streams = [(v, out.add_stream(template=v)), (a, out.add_stream(template=a))]
            ordered = [(p.dts * p.time_base, p, dst) for src, dst in streams for p in packets(src)]
            for _, packet, dst in sorted(ordered, key=lambda entry: entry[0]):
                packet.stream = dst
                out.mux(packet)

    # Compare packet payloads and timestamps in seconds across different time bases.
    for kind, data in (("video", video), ("audio", audio)):
        with av.open(io.BytesIO(data)) as source, av.open(str(path)) as result:
            src = getattr(source.streams, kind)[0]
            dst = getattr(result.streams, kind)[0]
            expected = trace(src)
            if not expected or trace(dst) != expected:
                raise ValueError(f"{kind} packet verification failed for {path.name}")
            if kind == "video" and src.duration * src.time_base != dst.duration * dst.time_base:
                raise ValueError(f"Video duration changed for {path.name}")


def stage(output):
    output = output.resolve()
    if output.exists() or output.is_relative_to((REPO / VIDEOS).resolve()):
        raise ValueError("Choose a new output folder outside robot_system/videos.")
    raw = git("diff", "--name-only", "-z", BEFORE, AFTER, "--", VIDEOS.as_posix())
    names = sorted(p for p in raw.decode("utf-8").split("\0") if p.endswith(".mp4"))
    if len(names) != 34 or (VIDEOS / CALENDAR).as_posix() not in names:
        raise ValueError("The expected 34 replacement videos are unavailable.")
    output.mkdir(parents=True, exist_ok=False)
    for name in names:
        relative = Path(name).relative_to(VIDEOS)
        path = output / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        sound = f"{AFTER}:{VOICE}" if relative.name == CALENDAR else f"{BEFORE}:{name}"
        remux(git("show", f"{AFTER}:{name}"), git("show", sound), path)

    for name in ("알람시계", "캘린더", "텀블러", "화분"):
        jpg = output / "face" / f"{name} basic.jpg"
        with av.open(str(jpg.with_name(f"{name}_blink.mp4"))) as video:
            video.streams.video[0].thread_count = 1
            first = next(video.decode(video=0))
            first.to_image().save(jpg, quality=98, subsampling=0)
        with Image.open(jpg) as image:
            image.load()
            if image.size != (1080, 1080) or image.format != "JPEG":
                raise ValueError(f"Invalid still image {jpg.name}")
    print(f"Verified 34 MP4s and 4 JPGs in {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        stage(args.output)
    except subprocess.CalledProcessError:
        parser.error("Cannot read local Git history. Use a clone containing a695bf2 and 898f729.")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
