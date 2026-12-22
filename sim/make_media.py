#!/usr/bin/env python3
"""Writes the synthetic test film: 5 minutes, 1080p25 H.264, two AAC tracks.

The English track is a steady 440 Hz tone and the French track a steady 1000 Hz
tone, so a segment's language can be read from its audio. The top-left strip of
every frame is a 16-cell black/white barcode of the frame number, so a segment's
first picture gives its exact position in the film, whatever its timestamps say.
"""
import subprocess
import sys

SECONDS, FPS, W, H = 300, 25, 16, 1

out = sys.argv[1]
cmd = [
    "ffmpeg", "-loglevel", "error", "-y",
    "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "pipe:0",
    "-f", "lavfi", "-i", f"testsrc2=size=1920x1080:rate={FPS}:duration={SECONDS}",
    "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={SECONDS}",
    "-f", "lavfi", "-i", f"sine=frequency=1000:sample_rate=48000:duration={SECONDS}",
    "-filter_complex",
    "[0:v]scale=960:60:flags=neighbor,format=yuv420p[code];[1:v]noise=alls=12:allf=t[pic];[pic][code]overlay=0:0,format=yuv420p[v];"
    "[2:a]aformat=channel_layouts=stereo[a0];[3:a]aformat=channel_layouts=stereo[a1]",
    "-map", "[v]", "-map", "[a0]", "-map", "[a1]",
    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-g", "75", "-keyint_min", "75", "-sc_threshold", "0",
    "-c:a", "aac", "-b:a", "128k",
    "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=fra",
    "-disposition:a:0", "default", "-disposition:a:1", "0",
    "-shortest", out,
]
p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
for n in range(SECONDS * FPS):
    p.stdin.write(bytes(235 if n >> (15 - bit) & 1 else 16 for bit in range(16)))
p.stdin.close()
sys.exit(p.wait())
